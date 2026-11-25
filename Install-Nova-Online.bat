@echo off
title Install NOVA
echo Downloading the latest NOVA from GitHub and installing it...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; $z=Join-Path $env:TEMP 'Nova-Setup.zip'; $d=Join-Path $env:TEMP 'Nova-Setup'; " ^
  "Invoke-WebRequest -UseBasicParsing 'https://github.com/procoder-manik/nova-for-windows/releases/latest/download/Nova-Setup.zip' -OutFile $z; " ^
  "if (Test-Path $d) { Remove-Item $d -Recurse -Force }; Expand-Archive $z -DestinationPath $d -Force; " ^
  "& (Join-Path $d 'Nova-Setup\install.ps1')"
echo.
pause
