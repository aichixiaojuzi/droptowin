@echo off
setlocal
chcp 936 >nul 2>&1
set "EXE=%~dp0DropToWin.exe"
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DropToWin.lnk"

if not exist "%EXE%" (
    echo.
    echo    DropToWin.exe not found next to this file.
    echo.
    pause
    exit /b 1
)

powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%LNK%'); $s.TargetPath='%EXE%'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"

if exist "%LNK%" (
    echo.
    echo    Auto-start enabled. DropToWin will start when you sign in.
    echo    To undo, double-click "取消开机自启.bat".
) else (
    echo.
    echo    Failed to create the shortcut.
)
echo.
pause
