@echo off
setlocal
title DropToWin Uninstall
chcp 936 >nul 2>&1
set "HERE=%~dp0"
cd /d "%HERE%"

rem ============================================================
rem  No elevation needed any more: 1.1.0 stops deleting the
rem  firewall rule (it is harmless and gets reused on reinstall)
rem  and kills processes with TerminateProcess instead of taskkill.
rem  So this file must NOT ask for admin rights - that only added
rem  a UAC prompt and a Huorong popup to every uninstall.
rem
rem  NOTE: keep this file pure ASCII. cmd.exe reads .bat in the
rem  OEM codepage, so UTF-8 Chinese here would show up as garbage.
rem  All user-facing Chinese lives in droptowin.py (--uninstall).
rem ============================================================

:run
rem Autostart is removed by the app itself (HKCU\...\Run + legacy .lnk/.vbs).
rem Do NOT delete it here: the app used to report "no autostart, skipped"
rem because this script had already deleted the file behind its back.

set "ARGS="
:argloop
if "%~1"=="" goto argdone
set "ARGS=%ARGS% %~1"
shift
goto argloop
:argdone

rem Packaged build: the exe carries everything, no Python needed.
rem It shows its own result window, so don't leave a cmd window waiting here.
if exist "%HERE%DropToWin.exe" (
    "%HERE%DropToWin.exe" --uninstall%ARGS%
    exit /b
)

rem Script build: look for python.exe next to the usual install spots.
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
    echo    Python was not found, and there is no DropToWin.exe next to this file.
    echo    Nothing else to undo - you can simply delete this whole folder.
    echo.
    pause
    exit /b
)

rem Leave this folder before deleting it: Windows refuses to remove a directory
rem that is some process's current directory, so staying in _tools would leave
rem an empty _tools behind. HERE was captured before any shift.
cd /d "%TEMP%"
"%PY%" "%HERE%droptowin.py" --uninstall%ARGS%
exit /b
