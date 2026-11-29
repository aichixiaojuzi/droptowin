@echo off
setlocal
title DropToWin Setup
cd /d "%~dp0"

rem ============================================================
rem  User-facing entry. Double-click this one.
rem  The real work lives in _tools\install.bat (it asks for
rem  admin rights and then runs install.ps1). The entry used to
rem  be buried in _tools\, which confused everyone.
rem
rem  Keep this file pure ASCII: cmd.exe reads .bat in the OEM
rem  codepage, so UTF-8 Chinese here would come out as garbage.
rem ============================================================

if not exist "%~dp0_tools\install.bat" (
    echo.
    echo    _tools\install.bat is missing.
    echo    Unzip the whole package again and keep the folder structure.
    echo.
    pause
    exit /b 1
)

call "%~dp0_tools\install.bat" %*
