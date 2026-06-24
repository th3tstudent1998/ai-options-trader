@echo off
echo.
echo  ============================================
echo   AI ALGO 1 — SETUP
echo  ============================================
echo.
python --version >nul 2>&1
if errorlevel 1 (echo Python not found. Get it at python.org & pause & exit /b 1)
echo [1/4] Python OK
if not exist venv (python -m venv venv)
echo [2/4] Virtual environment ready
call venv\Scripts\activate.bat
echo [3/4] Installing packages...
pip install --upgrade pip -q
pip install -r requirements.txt -q
if not exist logs mkdir logs
echo [4/4] Folders ready
echo.
echo  ============================================
echo   DONE. Next steps:
echo   1. Edit config\config.yaml (add API keys)
echo   2. python main.py --paper
echo   3. Open http://localhost:5000
echo  ============================================
pause
