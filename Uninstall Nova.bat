@echo off
title Uninstall NOVA
echo This removes Nova (app, shortcuts, background listener). Your notes in Documents\Nova Notes are kept.
choice /C YN /M "Uninstall Nova"
if errorlevel 2 exit /b
powershell -NoProfile -Command "Unregister-ScheduledTask -TaskName 'Nova Listener' -Confirm:$false -ErrorAction SilentlyContinue; Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*Nova\app\*.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
del "%USERPROFILE%\Desktop\Nova.lnk" 2>nul
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Nova.lnk" 2>nul
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Nova.lnk" 2>nul
rmdir /s /q "%LOCALAPPDATA%\Nova"
choice /C YN /M "Also delete Nova's memory, settings and study library list"
if errorlevel 2 goto done
rmdir /s /q "%APPDATA%\Nova"
:done
echo Nova removed.
pause
