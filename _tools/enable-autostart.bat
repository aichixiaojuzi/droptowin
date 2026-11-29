@echo off
setlocal
title DropToWin - enable auto-start
set "EXE=%~dp0DropToWin.exe"
set "RUNKEY=HKCU\Software\Microsoft\Windows\CurrentVersion\Run"

rem NOTE: keep this file pure ASCII. cmd.exe reads .bat in the OEM codepage,
rem so UTF-8 Chinese here would show up as garbage. All Chinese lives in the exe.
rem
rem Autostart lives in the registry (HKCU\...\Run) - the same place the app
rem itself writes. The old version created a .lnk in the Startup folder through
rem PowerShell, which silently failed wherever PowerShell was blocked.

if not exist "%EXE%" (
    echo.
    echo    DropToWin.exe not found next to this file.
    echo.
    pause
    exit /b 1
)

reg add "%RUNKEY%" /v DropToWin /t REG_SZ /d "\"%EXE%\" --quiet" /f >nul
if errorlevel 1 (
    echo.
    echo    Failed to write the registry value.
    echo.
    pause
    exit /b 1
)

echo.
echo    Auto-start enabled.
echo    DropToWin starts quietly at sign-in and will not open the browser.
echo    To undo, double-click the "disable auto-start" file in this folder.
echo.
pause
