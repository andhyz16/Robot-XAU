@echo off
cd /d "%~dp0.."
echo === Gold AI Multi-Robot: Single Market Scan ===
.venv\Scripts\python.exe main.py scan %*
pause
