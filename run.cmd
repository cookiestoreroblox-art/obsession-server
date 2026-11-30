@echo off
setlocal
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Create the venv first: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    exit /b 2
)
if not exist "%~dp0.env" (
    echo Create .env from .env.example and fill DISCORD_TOKEN and OPOSSUM_ADMIN_SECRET.
    exit /b 2
)
start "Opossum license API" /min "%PY%" "%~dp0api.py"
start "Opossum Discord bot" /min "%PY%" "%~dp0bot.py"
echo Started API and bot in separate windows. Close both windows to stop.
echo Public HTTPS is still provided by the local reverse proxy.
exit /b 0
