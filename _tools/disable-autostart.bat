@echo off
setlocal
chcp 936 >nul 2>&1
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk"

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
