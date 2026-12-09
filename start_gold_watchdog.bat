@echo off
title GOLD AI MULTI-ROBOT 24/7 WATCHDOG (XAUUSD)
cd /d "%~dp0"

set "OMP_NUM_THREADS=2"
set "MKL_NUM_THREADS=2"
set "OPENBLAS_NUM_THREADS=2"
set "PYTHONUTF8=1"

if not exist "artifacts" mkdir "artifacts"

:LOOP
echo ======================================================================
echo [%date% %time%] Menjalankan Gold AI Multi-Robot (main.py run)...
echo ======================================================================
echo [%date% %time%] START main.py run >> "artifacts\watchdog.log"

".venv\Scripts\python.exe" main.py run
set "EXIT_CODE=%ERRORLEVEL%"

echo.
echo [%date% %time%] PERINGATAN: Robot berhenti (exit code %EXIT_CODE%).
echo [%date% %time%] EXIT code=%EXIT_CODE% >> "artifacts\watchdog.log"
echo [%date% %time%] Menyalakan ulang otomatis dalam 10 detik... (Tekan Ctrl+C untuk berhenti permanen)
timeout /t 10 /nobreak >nul
goto LOOP
