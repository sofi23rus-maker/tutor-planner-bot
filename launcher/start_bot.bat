@echo off
setlocal

rem Switch from launcher to the project folder.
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

if not exist "bot\main.py" (
    echo ERROR: bot\main.py was not found.
    pause
    exit /b 1
)

echo Starting the bot. Keep this window open.
echo Press Ctrl+C to stop the bot.
".venv\Scripts\python.exe" -m bot.main

echo.
echo The bot has stopped. If an error occurred, it is shown above.
pause
endlocal
