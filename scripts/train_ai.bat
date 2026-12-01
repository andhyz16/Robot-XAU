@echo off
cd /d "%~dp0.."
echo === Gold AI Multi-Robot: Training PyTorch Neural Network (HybridGoldNet) ===
.venv\Scripts\python.exe main.py train %*
pause
