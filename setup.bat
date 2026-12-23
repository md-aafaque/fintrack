@echo off
rem One-time setup: creates a Python environment OUTSIDE OneDrive (so thousands of
rem library files are not synced to the cloud) and installs fintrack into it.
setlocal
set "VENV=%LOCALAPPDATA%\fintrack\venv"

where py >nul 2>nul
if errorlevel 1 (
  echo The Python launcher "py" was not found. Install Python 3.11+ from https://www.python.org/downloads/
  exit /b 1
)

if not exist "%VENV%\Scripts\python.exe" (
  echo Creating Python environment in %VENV% ...
  py -3 -m venv "%VENV%"
  if errorlevel 1 exit /b 1
)

echo Installing fintrack and its libraries ...
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip --quiet
"%VENV%\Scripts\python.exe" -m pip install -e "%~dp0.[dev]" --quiet
if errorlevel 1 exit /b 1

"%VENV%\Scripts\python.exe" -m fintrack --project "%~dp0." init
echo.
echo Setup complete. Next: drop your bank and card statements into the "inbox" folder and run:  fin import
endlocal
