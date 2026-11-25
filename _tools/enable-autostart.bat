@echo off
setlocal
title DropToWin - enable auto-start
set "EXE=%~dp0DropToWin.exe"
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk"

rem NOTE: keep this file pure ASCII. cmd.exe reads .bat in the OEM codepage,
rem so UTF-8 Chinese here would show up as garbage. All Chinese lives in the exe.

if not exist "%EXE%" (
    echo.
    echo    DropToWin.exe not found next to this file.
    echo.
    pause
    exit /b 1
)

powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%LNK%'); $s.TargetPath='%EXE%'; $s.Arguments='--quiet'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"

if exist "%LNK%" (
    echo.
    echo    Auto-start enabled.
    echo    DropToWin starts quietly at sign-in and will not open the browser.
    echo    To undo, double-click the "disable auto-start" file in this folder.
) else (
    echo.
    echo    Failed to create the shortcut. Try running this file as administrator.
)
echo.
pause
