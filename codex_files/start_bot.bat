@echo off
setlocal

rem Switch from codex_files to the project folder.
cd /d "%~dp0.."
if errorlevel 1 (
    echo ERROR: Cannot open the project folder.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Python environment was not found.
    echo Follow the setup instructions in README.md.
    pause
    exit /b 1
)

if not exist "main.py" (
    echo ERROR: main.py was not found.
    pause
    exit /b 1
)

echo Starting the bot. Keep this window open.
echo Press Ctrl+C to stop the bot.
".venv\Scripts\python.exe" "main.py"

echo.
echo The bot has stopped. If an error occurred, it is shown above.
pause
endlocal
