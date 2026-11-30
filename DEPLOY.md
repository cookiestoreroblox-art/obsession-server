# Хостинг бота и лицензий (не на ПК)

Один контейнер делает две вещи: отвечает `Obsession.exe` (`/v1/login`, `/v1/verify`) и держит
Discord-бота. TLS даёт платформа, поэтому наружу нужен только HTTPS-домен.

## Railway (рекомендую)

1. Создать проект → **Deploy from repo** (или `railway up` из этой папки, там `Dockerfile`).
2. Variables:
   - `DISCORD_TOKEN` — токен бота (Discord Developer Portal → Bot → Reset Token);
   - `OPOSSUM_ADMIN_SECRET` — 32+ случайных ASCII символа;
   - `OPOSSUM_API_URL` — публичный HTTPS-адрес этого же сервиса (Railway выдаёт домен);
   - `RESET_COOLDOWN_H=168` — сброс HWID раз в неделю.
3. Volume на `/data` (там `opossum.db`), чтобы база ключей не терялась при рестарте.
4. `Obsession-Setup.exe` положить рядом с `bot.py` (в образ попадает как `/app/Obsession-Setup.exe`).
5. Settings → Networking → **Generate Domain** — этот домен и есть `OPOSSUM_API_URL`.

## Render / Fly.io

- Render: New → Web Service → Docker → тот же `Dockerfile`, Health Check Path `/health`.
- Fly: `fly launch --dockerfile Dockerfile`, `fly secrets set DISCORD_TOKEN=... OPOSSUM_ADMIN_SECRET=...`,
  `fly volumes create data`, `fly deploy`.

## Проверка после деплоя

```
curl https://<домен>/health          # {"ok": true, ...}
```
В Discord: `/info`, `/help` — должны ответить. Затем покупателю:
`/key OBSENS-...` → `/getlauncher` (файл `Obsession-Setup.exe`) → `/register логин пароль` →
запуск `Obsession.exe` → вход тем же логином и паролем.

## Ключи

- Автогенерация: `POST /admin/generate_key` с заголовком `X-Admin-Secret` (FunPay/Cardinal зовут его
  при оплате) → ключ вида `OBSENS-XXXXX-XXXXX-XXXXX-XXXXX`.
- После `/key` ключ из базы исчезает (остаётся только SHA-256), второй раз его никто не активирует.
- HWID: при первом входе в `Obsession.exe` ПК привязывается; `/resethwid` раз в неделю
  (`RESET_COOLDOWN_H=168`), после сброса можно войти с другого ПК.
