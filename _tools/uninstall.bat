@echo off
setlocal
title DropToWin Uninstall
chcp 936 >nul 2>&1
cd /d "%~dp0"

rem ============================================================
rem  Removing the firewall rule needs administrator rights.
rem  fltmc fails for normal users, succeeds for admins.
rem  The "elevated" marker prevents an endless re-launch loop.
rem
rem  NOTE: keep this file pure ASCII. cmd.exe reads .bat in the
rem  OEM codepage, so UTF-8 Chinese here would show up as garbage.
rem  All user-facing Chinese lives in droptowin.py (--uninstall).
rem ============================================================

if /i "%~1"=="elevated" goto run

fltmc >nul 2>&1
if not errorlevel 1 goto run

echo.
echo    Administrator rights are needed to remove the firewall rule.
echo    Requesting elevation ...
echo.

powershell -NoProfile -Command "try { Start-Process -FilePath '%~f0' -ArgumentList 'elevated' -Verb RunAs -ErrorAction Stop } catch { exit 1 }"

if errorlevel 1 (
    echo.
    echo    Elevation was cancelled.
    echo    Run this file again and click "Yes" on the UAC prompt.
    echo.
    timeout /t 6 >nul
)
exit /b

rem ============================================================

:run
rem Remove the opt-in autostart shortcut if the user created one.
if exist "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk" del /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk"

rem Packaged build: the exe carries everything, no Python needed.
if exist "%~dp0DropToWin.exe" (
    "%~dp0DropToWin.exe" --uninstall
    goto done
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
    goto done
)

"%PY%" "%~dp0droptowin.py" --uninstall

:done
echo.
pause
