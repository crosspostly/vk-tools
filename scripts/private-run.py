#!/usr/bin/env python3
"""Запустить workflow Actions на приватном репо, временно открыв его публично.

Зачем: на приватных репо у аккаунта кончились минуты Actions (джоба даже не
стартует: «payments have failed or your spending limit needs to be increased»),
а публичные репо катаются бесплатно. Схема: открыть -> запустить один прогон ->
забрать лог -> закрыть и ПРОВЕРИТЬ, что закрыто.

    private-run.py --repo crosspostly/seedplan --workflow vk-cleanup.yml \\
                   --input mode=list                      # прогон
    private-run.py --restore                              # закрыть то, что осталось открытым
    private-run.py ... --dry-run                          # показать план, ничего не менять

Гарантии безопасности:
  * состояние пишется в ~/.public-run.state ДО открытия репо: любой следующий
    запуск (в том числе --restore) сначала закроет недооткрытое;
  * закрытие стоит в finally — срабатывает на ошибке, Ctrl-C и SIGTERM;
  * закрытие проверяется двумя способами: аутентифицированное чтение репо
    (private=true) и анонимный GET (404 = приватный, 200 = всё ещё публичный),
    с повторами; если репо осталось публичным — код выхода 2 и громкое сообщение;
  * планировщик (`schedule`) на время прогона может отработать лишний раз — это
    бесплатно и безвредно, но лог такого прогона тоже станет публичным.

Токен берётся из $GITHUB_TOKEN или из строки GITHUB_TOKEN=... в /workspace/.env.
Нужны права admin (переключение видимости) и workflow (запуск).
"""

import argparse
import json
import os
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
STATE = os.path.expanduser("~/.public-run.state")
UA = "kuzya-private-run/1.0"


class ApiError(RuntimeError):
    pass


def token() -> str:
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    for path in ("/workspace/.env", os.path.expanduser("~/.env")):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("GITHUB_TOKEN="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            continue
    sys.exit("Нет GITHUB_TOKEN (env или /workspace/.env)")


TOKEN = token()


def api(path: str, method: str = "GET", body: dict | None = None, auth: bool = True,
        raw: bool = False):
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Accept": "application/vnd.github+json", "User-Agent": UA,
                 **({"Authorization": "token " + TOKEN} if auth else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
            if raw:
                return r.status, data
            return json.loads(data) if data else {}
    except urllib.error.HTTPError as e:
        payload = e.read().decode(errors="replace")
        if raw:
            return e.code, payload.encode()
        raise ApiError(f"{method} {path} -> HTTP {e.code}: {payload[:300]}") from None


def is_private(repo: str) -> bool:
    return bool(api(f"/repos/{repo}").get("private"))


def anonymous_public(repo: str) -> bool:
    """Анонимный GET: 200 -> репо видно снаружи, 404 -> приватный."""
    code, _ = api(f"/repos/{repo}", auth=False, raw=True)
    return code == 200


def set_visibility(repo: str, private: bool) -> None:
    api(f"/repos/{repo}", "PATCH", {"private": private})


def close_and_verify(repo: str, attempts: int = 5, pause: float = 3.0) -> bool:
    """Закрыть репо и убедиться. True — приватный и снаружи не видно."""
    for i in range(1, attempts + 1):
        try:
            set_visibility(repo, True)
        except ApiError as e:
            print(f"  закрытие, попытка {i}: {e}", file=sys.stderr)
            time.sleep(pause)
            continue
        time.sleep(1.5)
        try:
            priv = is_private(repo)
            public_outside = anonymous_public(repo)
            print(f"  проверка {i}: private={priv} видно снаружи={public_outside}")
            if priv and not public_outside:
                return True
        except ApiError as e:
            print(f"  проверка {i}: {e}", file=sys.stderr)
        time.sleep(pause)
    return False


def read_state() -> dict | None:
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_state(repo: str) -> None:
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"repo": repo, "opened_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f)


def clear_state() -> None:
    try:
        os.remove(STATE)
    except OSError:
        pass


def restore_leftovers() -> bool:
    """Закрыть репо, оставшийся публичным после упавшего/убитого прогона."""
    st = read_state()
    if not st:
        return True
    repo = st["repo"]
    print(f"Найден незакрытый репо {repo} (открыт {st['opened_at']}) — закрываю.")
    ok = close_and_verify(repo)
    if ok:
        clear_state()
        print(f"{repo}: закрыт и проверен.")
    else:
        print(f"!! {repo} ВСЁ ЕЩЁ ПУБЛИЧНЫЙ — закрой вручную: "
              f"Settings -> General -> Danger Zone -> Change visibility", file=sys.stderr)
    return ok


def resolve_workflow(repo: str, workflow: str) -> tuple[str, str]:
    """Вернуть (id, name) workflow по имени файла или числовому id."""
    wfs = api(f"/repos/{repo}/actions/workflows?per_page=100").get("workflows", [])
    for w in wfs:
        if workflow in (w["path"].split("/")[-1], w["path"], str(w["id"])):
            return str(w["id"]), w.get("name", workflow)
    raise SystemExit(f"Workflow {workflow} не найден. Есть: " +
                     ", ".join(w["path"].split("/")[-1] for w in wfs))


def latest_run_id(repo: str) -> int:
    runs = api(f"/repos/{repo}/actions/runs?per_page=1").get("workflow_runs", [])
    return runs[0]["id"] if runs else 0


def dispatch(repo: str, wf_id: str, ref: str, inputs: dict[str, str]) -> int:
    before = latest_run_id(repo)
    api(f"/repos/{repo}/actions/workflows/{wf_id}/dispatches", "POST",
        {"ref": ref, "inputs": inputs})
    print(f"  workflow_dispatch отправлен (ref={ref}, inputs={inputs or '{}'})")
    return before


def wait_run(repo: str, wf_id: str, after_id: int, timeout: float) -> dict:
    deadline = time.time() + timeout
    run = {}
    while time.time() < deadline:
        time.sleep(4)
        runs = api(f"/repos/{repo}/actions/runs?per_page=10").get("workflow_runs", [])
        run = next((r for r in runs if r["id"] > after_id
                    and str(r.get("workflow_id")) == str(wf_id)), {})
        if not run:
            print("  ждём, пока прогон появится…")
            continue
        print(f"  прогон {run['id']}: {run['status']} {run.get('conclusion') or ''}")
        if run["status"] == "completed":
            return run
    raise SystemExit(f"Прогон не завершился за {int(timeout)} с (последний статус: "
                     f"{run.get('status', 'не появился')})")


def fetch_logs(repo: str, run_id: int, keep: str | None) -> str:
    code, data = api(f"/repos/{repo}/actions/runs/{run_id}/logs", raw=True)
    if code != 200 or not data:
        return f"(лог недоступен: HTTP {code})"
    import io
    import zipfile
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return "(лог пустой: джоба не стартовала — скорее всего блокировка Actions)"
    parts = []
    for name in sorted(zf.namelist()):
        text = zf.read(name).decode("utf-8", "replace")
        text = re.sub(r"^\S+Z ", "", text, flags=re.M)
        parts.append(f"--- {name}\n{text}")
    full = "\n".join(parts)
    if keep:
        with open(keep, "w", encoding="utf-8") as f:
            f.write(full)
        print(f"  полный лог: {keep}")
    return full


def on_signal(signum, frame):
    raise SystemExit(f"Прервано сигналом {signum}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Прогон Actions на время публичном репо")
    ap.add_argument("--repo", help="owner/name")
    ap.add_argument("--workflow", help="файл (ci.yml) или id workflow")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--input", action="append", default=[], metavar="K=V",
                    help="вход workflow, можно несколько раз")
    ap.add_argument("--timeout", type=float, default=900, help="ждать прогон, с")
    ap.add_argument("--log-file", help="куда сохранить полный лог")
    ap.add_argument("--restore", action="store_true", help="закрыть оставшийся открытым репо")
    ap.add_argument("--dry-run", action="store_true", help="ничего не менять, показать план")
    ap.add_argument("--force", action="store_true",
                    help="не отказываться, если репо уже публичный")
    args = ap.parse_args()

    signal.signal(signal.SIGTERM, on_signal)

    if not restore_leftovers():
        return 2
    if args.restore:
        return 0
    if not (args.repo and args.workflow):
        ap.error("нужны --repo и --workflow (или --restore)")

    repo = args.repo
    inputs = dict(kv.split("=", 1) if "=" in kv else (kv, "") for kv in args.input)

    if not is_private(repo):
        if not args.force:
            print(f"{repo} уже публичный — не трогаю (--force, если так и надо)", file=sys.stderr)
            return 3
        print(f"{repo} уже публичный, продолжаю по --force")
        already_public = True
    else:
        already_public = False

    wf_id, wf_name = resolve_workflow(repo, args.workflow)
    print(f"{repo}: workflow «{wf_name}» (id {wf_id}), ref {args.ref}")
    if args.dry_run:
        print("dry-run: открыл бы репо, запустил прогон, закрыл и проверил")
        return 0

    ok_close = False
    try:
        if not already_public:
            write_state(repo)
            print("открываю репо публично…")
            set_visibility(repo, False)
            time.sleep(2)
            print(f"  private={is_private(repo)} видно снаружи={anonymous_public(repo)}")

        after = dispatch(repo, wf_id, args.ref, inputs)
        run = wait_run(repo, wf_id, after, args.timeout)
        print(f"  итог прогона: {run.get('conclusion')}  {run.get('html_url')}")
        log = fetch_logs(repo, run["id"], args.log_file)
        print("\n=== ЛОГ ===\n" + log.strip()[-12000:])
        verdict = 0 if run.get("conclusion") == "success" else 1
    finally:
        if not already_public:
            print("закрываю репо…")
            ok_close = close_and_verify(repo)
            if ok_close:
                clear_state()
                print(f"{repo}: приватный, снаружи не виден.")
            else:
                print(f"!! НЕ УДАЛОСЬ ЗАКРЫТЬ {repo} — состояние в {STATE}; "
                      f"повтори: {sys.argv[0]} --restore", file=sys.stderr)

    if not ok_close:
        return 2
    return verdict


if __name__ == "__main__":
    sys.exit(main())
