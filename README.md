# vk-tools

Сервисные скрипты для сообщества [vk.com/shekhovpavel](https://vk.com/shekhovpavel) и обвязка вокруг GitHub Actions.

## `scripts/private-run.py` — запустить Actions на приватном репо

На приватных репо у аккаунта может кончиться лимит минут Actions: джоба даже не стартует
(«The job was not started because recent account payments have failed or your
spending limit needs to be increased»). Публичные репо катаются бесплатно.
Скрипт открывает репо на время одного прогона и обязательно закрывает обратно.

```bash
export GITHUB_TOKEN=...   # admin: переключение видимости + workflow: запуск

python3 scripts/private-run.py --repo owner/private-repo \
        --workflow vk-cleanup.yml --input mode=list

python3 scripts/private-run.py --repo owner/private-repo \
        --workflow vk-cleanup.yml --input mode=delete --log-file /tmp/run.log

python3 scripts/private-run.py --restore    # закрыть репо, оставшийся открытым
python3 scripts/private-run.py --repo ... --workflow ... --dry-run
```

Что гарантирует:

- состояние пишется в `~/.public-run.state` **до** открытия: если скрипт убили,
  следующий запуск (`--restore` или любой другой) сначала закроет репо;
- закрытие в `finally` — срабатывает на ошибке, Ctrl-C, SIGTERM;
- закрытие проверяется дважды: аутентифицированно (`private=true`) и анонимным
  GET (должен быть 404), с повторами; если репо осталось публичным — код выхода 2
  и явное сообщение;
- отказывается работать, если репо уже публичный (кроме `--force`).

Коды выхода: `0` успех, `1` прогон упал, `2` репо не удалось закрыть, `3` репо уже публичный.

Побочные эффекты: пока репо открыт, любой `schedule` может отработать лишний раз
(бесплатно), а логи прогонов в это окно видны снаружи — не гоняй так секретные данные.

## `scripts/vk-cleanup-postponed.py` — отложенные посты сообщества

Нужен **user**-токен `VK_USER_API` (права `wall`, `offline`): групповой токен
получает error 27 на любом `wall.*`.

```bash
VK_USER_API=... python3 scripts/vk-cleanup-postponed.py --mode list
VK_USER_API=... python3 scripts/vk-cleanup-postponed.py --mode delete
```

Скрипт печатает каждый пост до удаления, отказывается удалять не-отложенные
(`post_type != postpone`) и после удаления перепроверяет, что отложенных не осталось.

В облаке то же самое делает workflow `.github/workflows/vk-cleanup.yml`
(Actions → «VK cleanup postponed» → Run workflow), секрет `VK_USER_API`.
