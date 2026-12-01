# Opossum-sell — серверная часть продажи лицензий

Это **не** игровое ядро и **не** executor. Здесь только выдача ключей,
аккаунты, привязка к ПК и защита запуска Opossum.exe.
Roblox по-прежнему исполняется оригинальным Potassium MCP-мостом.

Компоненты:

| Файл | Назначение |
| --- | --- |
| `api.py` | HTTP API лицензий, слушает только loopback за HTTPS-прокси |
| `bot.py` | Discord-бот: `/key`, `/getlauncher`, `/register`, `/resethwid`, `/stats`, `/info`, `/help` |
| `db.py` | SQLite-хранилище: ключи, аккаунты, HWID, сессии |
| `manage.py` | локальная выдача/отзыв ключей без Discord |
| `opossum_keys.py` | плагин FunPayCardinal: автовыдача ключа после оплаты |
| `package.py` | сборка `Opossum.zip` из seller-сборки |
| `sign_release.py` | ключи ECDSA P-256 и подпись манифеста обновления |
| `tests/test_licenses.py` | офлайн-проверки хранилища и HTTP без сети |
| `tests/test_versions.py` | офлайн-проверки подписанного манифеста версий |
| `tests/e2e_license.py` | локальный HTTPS end-to-end с реальным GUI (см. §7) |

## Что проверено на этой машине

- `python -m unittest discover -s tests` — **12/12 OK**, без Discord/FunPay/Roblox.
- `native/build-seller.cmd` — seller-сборка (`-DOPOSSUM_REQUIRE_LICENSE=ON`)
  собирается MSVC 19.44; в `Opossum.exe` есть маркер `OPOSSUM_LICENSE_REQUIRED_V1`.
- `package.py` собирает ZIP с `license.json`, `manifest.json`, хешами файлов.
- `tests/e2e_license.py`, оба режима — **E2E PASSED**: клиент поднял DPAPI-сессию,
  отправил `/v1/verify` с Bearer по проверенному TLS и открыл UI без диалога;
  без кэша показал диалог входа и не сделал ни одного запроса.
- CTest нативной части — **7/7**, включая новый `license`.
- **Не проверено:** реальный Discord-сервер и slash-команды, реальный домен
  через Caddy, ввод пароля руками в CredUI (диалог только открывается),
  FunPay-заказ и FunPayAPI. Для этого нужны ваши токены и домен.

## 1. Установка

Python 3.11+ x64, затем в этой папке:

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Заполнить `.env`:

```bat
python -c "import secrets;print(secrets.token_urlsafe(48))"
```

- `OPOSSUM_ADMIN_SECRET` — минимум 32 случайных ASCII-символа из команды выше.
- `DISCORD_TOKEN` — токен бота (Developer Portal → Bot → Reset Token).
- `OPOSSUM_DISCORD_INVITE` — ваша ссылка `https://discord.gg/...`.
- `LAUNCHER_URL` — пусто, если ZIP лежит здесь; иначе HTTPS-ссылка.
- `OPOSSUM_SIGNING_KEY` / `OPOSSUM_SIGNING_PUB` — файлы ключей ECDSA P-256
  в PEM (см. §9), по умолчанию `signing.key` и `signing.pub` рядом с `api.py`.
  Без приватного ключа API не стартует.

`.env`, `*.db` и `Opossum.zip` **не** входят в серверный архив и не должны
попадать в клиентский ZIP (в `package.py` они не добавляются).

## 2. HTTPS и порт

API слушает `127.0.0.1:8840`; наружу отдаёт Caddy по `Caddyfile.example`
(домен → `reverse_proxy`, лимит тела 4 KB). Caddy сам получает сертификат.
Клиент проверяет сертификат WinHTTP и **не** принимает HTTP для удалённого хоста.
`X-Forwarded-For` не используется: лимиты считаются по адресу сокета,
поэтому прокси обязан быть локальным.

## 3. Запуск

Два долгоживущих процесса:

```bat
run.cmd
```

или по отдельности / под pm2 (`pm2 start .venv\Scripts\python.exe --name ops-api -- api.py`
и то же для `bot.py`). Перед первым запуском:

```bat
.venv\Scripts\python api.py
.venv\Scripts\python bot.py
```

Первый запуск создаёт `opossum.db` (WAL). Бот синхронизирует slash-команды
при старте; если команды не появились — проверить, что бот приглашён
со scope `bot` + `applications.commands`.

## 4. Выдача ключей

Ручной режим:

```bat
.venv\Scripts\python manage.py generate --order-id FUNPAY-12345
.venv\Scripts\python manage.py revoke OBSENS-XXXXX-XXXXX-XXXXX-XXXXX
```

`--order-id` идемпотентен: повторный вызов с тем же номером заказа вернёт
тот же ключ (защита от ретраев Cardinal).

FunPay-режим: положить `opossum_keys.py` в `plugins/` Cardinal, в окружении
процесса Cardinal задать `OPOSSUM_API_URL`, `OPOSSUM_ADMIN_SECRET`,
`OPOSSUM_DISCORD_INVITE`. Плагин срабатывает только на статус `PAID`
и только на лоты со словом `opossum` в названии (`LOT_FILTER`).

## 5. Поток покупателя

1. Получает ключ и ссылку на Discord.
2. `/key OBSENS-...` — ключ привязывается к его Discord-ID (повтор тем же
   владельцем разрешён), бот присылает ZIP и инструкцию.
3. `/register логин пароль` — создаёт аккаунт Opossum (свой пароль,
   не Roblox/Discord/Windows).
4. Запускает `Opossum.exe`, вводит логин/пароль в диалоге Windows.
   Токен сессии хранится в `%LOCALAPPDATA%\Opossum\license-session.bin`
   под DPAPI, привязка к ПК — к `MachineGuid`.
5. Сменил ПК — `/resethwid` (кулдаун `RESET_COOLDOWN_H`, по умолчанию 168 ч — раз в неделю).
6. `Run`/F5 в Opossum перед каждой отправкой заново вызывает `/v1/verify`,
   поэтому отзыв ключа и сброс HWID действуют без перезапуска клиента.

### Команды бота

Все семь команд работают и в канале сервера, и в личных сообщениях бота
(команды user-installable: `integration_types [0,1]`, `contexts [0,1,2]`).
**Ни один ответ не ephemeral** — под ответом нет пометки «only you can see this»,
так что шаги установки видит весь канал.

| Команда | Что делает |
| --- | --- |
| `/key <key>` | Привязывает ключ к Discord-ID и присылает `Obsession-Setup.exe` (3.2 МБ, API `https://obsession-9hxy.onrender.com` уже внутри) |
| `/getlauncher` | Повторно присылает установщик; без ключа объясняет, что сначала `/key` |
| `/register <login> <password>` | Создаёт аккаунт Obsession; понятные ошибки для занятого логина и слабого пароля |
| `/resethwid` | Сбрасывает привязку к ПК раз в `RESET_COOLDOWN_H` и пишет, когда будет следующий сброс |
| `/stats` | Состояние сервиса, отклик API и БД, счётчики ключей/аккаунтов/сессий, ваша привязка |
| `/info` | Что такое Obsession |
| `/help` | Пошаговая установка |

Если база (Turso) или API не отвечают, бот отвечает «service is waking up…»
вместо молчания; `/getlauncher` при сбое загрузки файла даёт прямую ссылку на
установщик в этом репозитории. Задача `_keep_alive` пингует `/health` каждые
240 с, чтобы бесплатный инстанс Render не засыпал (в логах — `keep-alive ping ok`).

## 6. Сборка клиента и ZIP

```bat
native\build-seller.cmd
python package.py --api https://licenses.example.com
```

`--api` обязателен (или `OPOSSUM_API_URL`), значение должно быть HTTPS-origin
без пути и учётных данных. `--force` перезаписывает существующий ZIP.
Файл `Opossum.zip` в этой папке собран с **фиктивным** доменом
`licenses.example.com` — пересоберите с реальным, иначе клиент не пройдёт
TLS-проверку.

## 7. Сквозная проверка клиента

Локально, без Roblox и Attach, с временным сертификатом `CN=localhost`
в `CurrentUser` (сертификат, `license.json` и кэш сессии удаляются скриптом):

```bat
python tests\e2e_license.py --binary ../native/build-040/Opossum.exe
python tests\e2e_license.py --binary ../native/build-040/Opossum.exe --mode dialog
```

Ожидаемо: `E2E PASSED`. В режиме `resume` заранее подложенная DPAPI-сессия
должна дать `POST /v1/verify` с Bearer и окно Opossum без диалога; в режиме
`dialog` — только диалог входа и ни одного запроса. Перед запуском рядом
с бинарником не должно быть `license.json`, а в `%LOCALAPPDATA%\Opossum` —
`license-session.bin`.

## 8. Бэкап и ограничения

- Резервная копия — `opossum.db` (+`-wal`/`-shm`) при остановленных процессах.
- Один аккаунт на Discord-ID, ключ засчитывается один раз.
- Пароли — `scrypt` (N=2^14) с солью; токены в БД только в SHA-256.
- Лимиты: 120 запросов/мин на адрес, 10 попыток входа/мин на адрес,
  дополнительно 10/мин на логин; тело запроса ≤ 4 KB, строго JSON,
  без дублирующихся полей.
- Прокси и редиректы клиент не использует; API отвечает `Connection: close`.
- Сервис не пишет в лог тела запросов и токены.
- Активация лицензии **не** даёт и не подтверждает исполнение скриптов
  в Roblox — это отдельный MCP-мост через оригинальный пакет.

## 9. Подписанные манифесты обновлений

Клиент получает манифест последней версии и проверяет подпись **до**
скачивания и запуска, поэтому подменить ZIP на CDN недостаточно.

Ключи — **ECDSA P-256 (SECP256R1)** в PEM: приватный (`PKCS#8`) лежит на
сервере, публичный (`SubjectPublicKeyInfo`) вшивается в клиентскую сборку.
Подпись — **ECDSA/SHA-256 в DER** (как её отдаёт `cryptography` и как её
проверяет Windows CNG/BCrypt), в JSON она передаётся в base64. Ed25519 ушёл:
в CNG его нет, а P-256 есть на всех поддерживаемых Windows.

```bat
.venv\Scripts\python sign_release.py --generate keys
```

Скрипт создаёт `keys\signing.key` и `keys\signing.pub` и печатает пути вместе
с готовыми строками `OPOSSUM_SIGNING_KEY=` / `OPOSSUM_SIGNING_PUB=` для `.env`.
Публичный ключ при необходимости выводится прямо из приватного, но если файл
`OPOSSUM_SIGNING_PUB` задан, при старте он сверяется с приватным
(`signing_public_mismatch` — отказ запуска). Ключ другой кривой или не PEM —
`invalid_signing_key`.

Подпись полезной нагрузки (SHA-256 по файлу считается скриптом, вручную
его считать не нужно):

```bat
.venv\Scripts\python sign_release.py --sign Opossum.zip ^
  --client-version 0.6.1 --roblox-version v645 ^
  --url https://licenses.example.com/Opossum.zip
```

`stdout` — только base64-подпись (DER, ~70 байт), `stderr` — `sha256=`/`size=`
для тела запроса. Подпись проверяется публичным ключом как
`verify(signature, line, ec.ECDSA(SHA256()))` — без хеширования строки
снаружи. Публикация:

```bat
curl -sS -X POST https://licenses.example.com/v1/client-versions ^
  -H "X-Admin-Secret: %OPOSSUM_ADMIN_SECRET%" -H "Content-Type: application/json" ^
  -d "{\"client_version\":\"0.6.1\",\"roblox_version\":\"v645\",\"payload_sha256\":\"<sha256>\",\"payload_size\":<size>,\"payload_url\":\"https://licenses.example.com/Opossum.zip\"}"
```

Сервер сам скачивает файл по `payload_url` и записывает версию только при
совпадении размера и SHA-256 (иначе `409 payload_mismatch`, недоступный
URL — `502 payload_unavailable`). `GET /v1/client-versions` отдаёт
`{client_version, roblox_version, payload{sha256,size,url}, signature}`;
подпись считается по UTF-8 строке
`client_version|roblox_version|sha256|size|url` без пробелов.

Требуется `cryptography` из `requirements.txt`. История версий —
`db.list_client_versions()`, последняя — `db.latest_client_version()`.
