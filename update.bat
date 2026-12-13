@echo off
cd /d "%~dp0"
echo Updating your Shrine profile...
echo.
where python >nul 2>nul
if %errorlevel%==0 (python shrine.py update) else (py shrine.py update)
echo.
pause
