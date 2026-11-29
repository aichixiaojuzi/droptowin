@echo off
setlocal
title DropToWin build
set "HERE=%~dp0"
cd /d "%HERE%"

rem ============================================================
rem  One-click build (v1.1.0 and later).
rem
rem    (no args)        build with Nuitka (standalone), then
rem                      make the setup (if iscc exists) + the py zip
rem    pack              skip Nuitka, only re-make setup + zip
rem
rem  There is no portable/onefile zip any more: we ship
rem     1) DropToWin-Setup-<ver>.exe   (main)
rem     2) DropToWin-v<ver>.zip        (script version, needs Python)
rem
rem  The build folder keeps the Nuitka/Zig cache. Leave it alone:
rem  pointing it somewhere else makes the next build a cold one.
rem
rem  Keep this file pure ASCII (cmd.exe reads .bat in the OEM codepage).
rem ============================================================

if not defined DTW_BUILD set "DTW_BUILD=E:\iPhone\_build"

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
    echo    Python not found.
    pause
    exit /b 1
)

rem ---- version from _tools\droptowin.py (single source of truth)
for /f "tokens=2 delims==" %%a in ('findstr /b /c:"VERSION = " "%HERE%_tools\droptowin.py"') do set "VRAW=%%a"
set "VRAW=%VRAW: =%"
set "VER=%VRAW:"=%"
if not defined VER (
    echo    Could not read VERSION from _tools\droptowin.py
    pause
    exit /b 1
)

echo.
echo ==========================================================
echo   DropToWin build    version %VER%
echo   build dir        : %DTW_BUILD%
echo ==========================================================

if /i "%~1"=="pack" goto pack

echo.
echo [1/3] Nuitka standalone ... this takes 8-12 minutes, go get a coffee.
if not exist "%DTW_BUILD%" mkdir "%DTW_BUILD%"
set "ZIG_GLOBAL_CACHE_DIR=%DTW_BUILD%\zig-cache"
set "ZIG_LOCAL_CACHE_DIR=%DTW_BUILD%\zig-local"
"%PY%" -m nuitka --standalone --windows-console-mode=attach --assume-yes-for-downloads ^
  --windows-icon-from-ico="%HERE%installer\droptowin.ico" ^
  --include-package=PIL --include-package=pillow_heif ^
  --include-module=tray --include-module=winreg ^
  --output-filename=DropToWin.exe --output-dir="%DTW_BUILD%" --remove-output ^
  "%HERE%_tools\droptowin.py"
if errorlevel 1 goto fail

:pack
if not exist "%DTW_BUILD%\droptowin.dist\DropToWin.exe" (
    echo.
    echo    %DTW_BUILD%\droptowin.dist\DropToWin.exe not found - build it first.
    goto fail
)

echo.
echo [2/3] Inno Setup ...
rem %ProgramFiles(x86)% must be expanded OUTSIDE a for-block: the ")" inside
rem the variable name would close the block early.
set "PF86=%ProgramFiles(x86)%"
set "PF64=%ProgramFiles%"
set "ISCC="
for %%P in ("%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" "%PF86%\Inno Setup 6\ISCC.exe" "%PF64%\Inno Setup 6\ISCC.exe") do (
    if not defined ISCC if exist %%P set "ISCC=%%~P"
)
if not defined ISCC (
    where iscc >nul 2>&1
    if not errorlevel 1 set "ISCC=iscc"
)
if not defined ISCC (
    echo    iscc not found - skipping the installer, zips still get built.
) else (
    "%ISCC%" /DMyAppVersion=%VER% /DSourceDir="%DTW_BUILD%\droptowin.dist" "%HERE%installer\DropToWin.iss"
    if errorlevel 1 goto fail
)

echo.
echo [3/3] Packaging the py zip ...
"%PY%" "%HERE%_tools\pack.py"
if errorlevel 1 goto fail

echo.
echo   Done. Run this before publishing:
echo     "%DTW_BUILD%\droptowin.dist\DropToWin.exe" --selftest
echo.
pause
exit /b 0

:fail
echo.
echo   BUILD FAILED - see the messages above.
pause
exit /b 1
