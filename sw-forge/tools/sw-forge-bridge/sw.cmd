@echo off
rem sw_forge bridge entry: sw health / sw ops / sw <op> / sw job / sw jobs / sw reload
rem PowerShell 7 preferred; falls back to Windows PowerShell 5.1 (fresh Win10/11 has no pwsh).
setlocal
where pwsh >nul 2>nul
if %errorlevel%==0 (
  pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0sw.ps1" %*
  exit /b %errorlevel%
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sw.ps1" %*
exit /b %errorlevel%
