@echo off
setlocal
title DropToWin dev
set "HERE=%~dp0"
cd /d "%HERE%"

rem ============================================================
rem  Development launcher - runs the service straight from source.
rem  No install, no autostart, no registry, no firewall rule: it just
rem  starts python on _tools\droptowin.py so you can edit and re-run.
rem
rem  Keep this file pure ASCII (cmd.exe reads .bat in the OEM codepage).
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
if not defined PY goto nopy
if not exist "%HERE%_tools\droptowin.py" goto notools

:start
echo.
echo ==========================================================
echo   DropToWin dev   (running _tools\droptowin.py from source)
echo   phone page : http://127.0.0.1:8899/
echo   wizard     : http://127.0.0.1:8899/welcome
echo.
echo   R + Enter = save edits, then restart the service
echo   Q + Enter = quit
echo ==========================================================
start /b "" "%PY%" "%HERE%_tools\droptowin.py"
rem give it a moment to bind the port, so an immediate R really restarts it
ping -n 3 127.0.0.1 >nul

:wait
echo.
set "ans="
set /p ans=R/Q? 
if /i "%ans%"=="q" goto quit
if /i "%ans%"=="r" goto restart
goto wait

:restart
call :stop
goto start

:quit
call :stop
echo    bye.
exit /b 0

:stop
rem Kill whatever listens on the service port (same code the uninstaller uses).
"%PY%" -c "import sys;sys.path.insert(0,r'%HERE%_tools');import droptowin as d;[d._run(['taskkill','/PID',str(p),'/F','/T']) for p in d._pids_on_port(d.PORT)]" >nul 2>&1
exit /b 0

:nopy
echo.
echo    Python not found. Install 3.10+ and tick "Add Python to PATH".
echo    https://www.python.org/downloads/
echo.
pause
exit /b 1

:notools
echo.
echo    _tools\droptowin.py not found next to this file.
echo    Run this from the repository root (the folder that has _tools\).
echo.
pause
exit /b 1
