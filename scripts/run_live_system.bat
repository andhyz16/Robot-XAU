@echo off
cd /d "%~dp0.."
echo ====================================================================
echo  Gold AI Trading Agent Room (Localhost Dashboard + Telegram + MT5)
echo  Dashboard : http://127.0.0.1:8787/
echo  MT5 API   : http://127.0.0.1:8787/api/v1/signal/latest
echo ====================================================================
start "" http://127.0.0.1:8787/
.venv\Scripts\python.exe main.py run %*
pause
