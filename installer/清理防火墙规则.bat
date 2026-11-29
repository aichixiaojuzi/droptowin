@echo off
setlocal
title DropToWin - remove firewall rules
set "HERE=%~dp0"

rem ============================================================
rem  Optional clean-up tool. The uninstaller KEEPS the firewall
rem  rule on purpose (harmless without a listener, reused on
rem  reinstall). Run this when you want the rule gone.
rem
rem  It stays in the folder after uninstall, so it must not
rem  depend on app\DropToWin.exe - it calls netsh directly.
rem
rem  Keep this file pure ASCII + CRLF.
rem ============================================================

net session >nul 2>&1
if not "%errorlevel%"=="0" (
    echo.
    echo    Administrator rights are required.
    echo    Requesting elevation ...
    powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo.
echo    Removing firewall rules:
echo      DropToWin-8899
echo      iPhoneBridge-8899
echo.
netsh advfirewall firewall delete rule name="DropToWin-8899" >nul 2>&1
netsh advfirewall firewall delete rule name="iPhoneBridge-8899" >nul 2>&1

netsh advfirewall firewall show rule name="DropToWin-8899" >nul 2>&1
if errorlevel 1 (
    echo    Done - no DropToWin rule left.
) else (
    echo    The rule still exists. Right-click this file and choose
    echo    "Run as administrator", then try again.
)
echo.
pause
exit /b 0
