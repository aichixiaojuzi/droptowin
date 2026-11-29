@echo off
setlocal
title DropToWin - disable auto-start
set "RUNKEY=HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk"

rem NOTE: keep this file pure ASCII (plus CRLF).

reg delete "%RUNKEY%" /v DropToWin /f >nul 2>&1
rem Also clean up the shortcut that older versions created.
if exist "%LNK%" del /q "%LNK%" >nul 2>&1

echo.
echo    Auto-start disabled.
echo.
pause
