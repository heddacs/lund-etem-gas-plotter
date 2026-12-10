@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Creating Python environment, first run only...
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
echo Starting ETEM plotter. Your browser will open in a few seconds; keep this window open.
start "" /b cmd /c "timeout /t 6 /nobreak >nul & start http://localhost:8501"
echo.| ".venv\Scripts\python.exe" -m streamlit run app.py --server.headless true --server.port 8501
pause
