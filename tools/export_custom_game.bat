@echo off
rem Export the latest LoL custom game (in-house match) to a JSON file.
rem Run this while the League client is open and logged in.
chcp 65001 >nul
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "%~dp0lcu_export.py" %*
) else (
    python "%~dp0lcu_export.py" %*
)
echo.
pause
