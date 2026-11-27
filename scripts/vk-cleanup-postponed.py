#!/usr/bin/env python3
"""Список / удаление отложенных постов в сообществе VK.

Нужен USER-токен (VK_USER_API): групповой токен получает error 27 на wall.delete.

    python3 scripts/vk-cleanup-postponed.py --mode list
    python3 scripts/vk-cleanup-postponed.py --mode delete
    python3 scripts/vk-cleanup-postponed.py --mode delete --ids 1252,1253

Env:
    VK_USER_API  — user token с правами wall,offline
    VK_GROUP_ID  — id сообщества (по умолчанию -88994374), знак приводится сам
"""

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

API = "https://api.vk.com/method/"
V = "5.199"
DEFAULT_GROUP = -88994374


def call(method: str, token: str, **params) -> dict:
    payload = {"access_token": token, "v": V, **params}
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(API + method, data=data)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def norm_group(raw: str | None) -> int:
    if not raw:
        return DEFAULT_GROUP
    gid = int(str(raw).strip())
    return -abs(gid) if gid else DEFAULT_GROUP


def postponed_ids(token: str, group: int, limit: int = 100) -> list[dict]:
    res = call("wall.get", token, owner_id=group, filter="postponed", count=limit)
    if "error" in res:
        raise SystemExit(f"wall.get error: {res['error']}")
    return res["response"]["items"]


def describe(post: dict) -> str:
    text = (post.get("text") or "").replace("\n", " ").strip()
    date = time.strftime("%Y-%m-%d %H:%M", time.gmtime(post.get("date", 0)))
    return (
        f"id={post['id']} post_type={post.get('post_type')} "
        f"date={date}UTC attachments={len(post.get('attachments') or [])} "
        f"text={text[:90]!r}"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["list", "delete"], default="list")
    ap.add_argument("--ids", default="", help="через запятую; пусто = все отложенные")
    args = ap.parse_args()

    token = os.environ.get("VK_USER_API", "").strip()
    if not token:
        print("VK_USER_API не задан — нечего делать", file=sys.stderr)
        return 2

    group = norm_group(os.environ.get("VK_GROUP_ID"))
    info = call("groups.getById", token, group_id=abs(group), fields="name,screen_name")
    print(f"token ok, group={group} {info.get('response')}")
    print(f"mode={args.mode}")

    if args.ids.strip():
        targets = []
        for chunk in args.ids.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            pid = int(chunk)
            one = call("wall.getById", token, posts=f"{group}_{pid}")
            item = (one.get("response") or [None])[0] if "response" in one else None
            if not item:
                print(f"id={pid}: не найдена ({one.get('error', {}).get('error_msg')})")
                continue
            targets.append(item)
    else:
        targets = postponed_ids(token, group)
        print(f"отложенных постов: {len(targets)}")

    for post in targets:
        print("  " + describe(post))

    if args.mode != "delete":
        print("dry-run: ничего не удалено")
        return 0

    bad = [p["id"] for p in targets if p.get("post_type") != "postpone"]
    if bad:
        print(f"ОТКАЗ: не отложенные посты в списке: {bad} — удаление отменено")
        return 3

    deleted, failed = [], []
    for post in targets:
        res = call("wall.delete", token, owner_id=group, post_id=post["id"])
        ok = res.get("response") == 1
        (deleted if ok else failed).append(post["id"])
        print(f"delete id={post['id']}: {'ok' if ok else res}")
        time.sleep(0.4)

    print(f"ИТОГО удалено {len(deleted)}: {deleted}")
    if failed:
        print(f"ОШИБКИ {len(failed)}: {failed}")
        return 1

    left = call("wall.get", token, owner_id=group, filter="postponed", count=100)
    rest = len((left.get("response") or {}).get("items", [])) if "response" in left else -1
    print(f"проверка: отложенных осталось {rest}")
    return 0 if rest == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
