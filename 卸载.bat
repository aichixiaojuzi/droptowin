@echo off
setlocal
title DropToWin - Uninstall
chcp 936 >nul 2>&1
cd /d "%~dp0"

rem ============================================================
rem  Root-level entry. The real work is in _tools\uninstall.bat
rem  which asks for admin rights (firewall rule) and then calls
rem  droptowin.py --uninstall.
rem
rem  Keep this file pure ASCII: cmd.exe reads .bat in the OEM
rem  codepage, so UTF-8 Chinese here would come out as garbage.
rem ============================================================

if exist "%~dp0_tools\uninstall.bat" (
    call "%~dp0_tools\uninstall.bat"
    exit /b
)

echo.
echo    _tools\uninstall.bat was not found.
echo.
echo    If you are using the portable build, close this window and
echo    run the uninstall .bat file that sits next to DropToWin.exe.
echo.
pause
