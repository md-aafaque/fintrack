@echo off
rem Launcher: run "fin <command>" from this folder (cmd or PowerShell: .\fin <command>).
setlocal
set "VENV=%LOCALAPPDATA%\fintrack\venv"
if exist "%~dp0.venv\Scripts\python.exe" set "VENV=%~dp0.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo fintrack is not set up yet - run setup.bat first.
  exit /b 1
)
set "PYTHONUTF8=1"
"%VENV%\Scripts\python.exe" -m fintrack --project "%~dp0." %*
endlocal & exit /b %ERRORLEVEL%
