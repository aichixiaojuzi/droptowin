@echo off
setlocal
title DropToWin Setup
set "HERE=%~dp0"
cd /d "%HERE%"

rem ============================================================
rem  Script-build installer (1.1.0 and later).
rem
rem  Everything is done by install.py:
rem    - no PowerShell at all (that was 3 Huorong alerts)
rem    - no .vbs in the Startup folder (that was the worst one)
rem    - only one UAC, for the firewall rule, and it launches
rem      netsh.exe directly instead of going through cmd.exe
rem
rem  Keep this file pure ASCII + CRLF (cmd reads it in the OEM codepage).
rem ============================================================

set "PY="
for %%V in (316 315 314 313 312 311 310 39) do (
    if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
)
if not defined PY if exist "C:\Python311\python.exe" set "PY=C:\Python311\python.exe"
if not defined PY (
    where python >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo.
    echo    Python was not found.
    echo    Install Python 3.10+ first, or use the Setup build.
    echo.
    pause
    exit /b 1
)

"%PY%" "%HERE%install.py" %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
