@echo off
setlocal
title DropToWin - disable auto-start
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk"

rem NOTE: keep this file pure ASCII (plus CRLF).

if exist "%LNK%" (
    del /q "%LNK%"
    echo.
    echo    Auto-start disabled.
) else (
    echo.
    echo    Auto-start was not enabled.
)
echo.
pause
