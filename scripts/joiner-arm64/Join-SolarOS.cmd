@echo off
setlocal
if not exist "%~dp0Join-SolarOS.ps1" (
  echo ERROR: Join-SolarOS.ps1 is missing from "%~dp0".
  echo Extract ALL files from the joiner ZIP into a normal folder first.
  echo Do not run this command from inside the ZIP window.
  pause
  exit /b 1
)
if not exist "%~dp0SolarOS-Plus-0.2.0-preview-arm64.manifest.txt" (
  echo ERROR: The ISO manifest is missing from "%~dp0".
  echo Extract ALL files from the joiner ZIP into a normal folder first.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Join-SolarOS.ps1" %*
set "JOIN_EXIT=%ERRORLEVEL%"
if not "%JOIN_EXIT%"=="0" echo Joining failed. Read the error and file path above.
pause
exit /b %JOIN_EXIT%
