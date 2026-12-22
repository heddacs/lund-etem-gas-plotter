@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    where python >nul 2>nul
    if errorlevel 1 (
        echo Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/
        echo and tick "Add python.exe to PATH" in the installer, then run this file again.
        pause
        exit /b 1
    )
    python -c "import sys; sys.exit(sys.version_info < (3, 11))"
    if errorlevel 1 (
        echo Python 3.11 or newer is required. Check which Python is on PATH.
        pause
        exit /b 1
    )
    echo Creating Python environment, first run only...
    python -m venv .venv
    if errorlevel 1 (
        echo Could not create the Python environment. See the error above.
        pause
        exit /b 1
    )
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 11))"
if errorlevel 1 (
    echo The existing Python environment could not be started or is older than Python 3.11.
    echo See the README for instructions to create a fresh environment.
    pause
    exit /b 1
)
echo Checking dependencies. An internet connection may be needed...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed. See the error above, then run this file again.
    pause
    exit /b 1
)
echo Starting ETEM plotter. Your browser will open in a few seconds; keep this window open.
echo.| ".venv\Scripts\python.exe" -m streamlit run app.py --server.headless false --server.port 8501
if errorlevel 1 (
    echo The app could not start. See the error above.
    pause
    exit /b 1
)
pause
