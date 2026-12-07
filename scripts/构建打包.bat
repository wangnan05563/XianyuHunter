@echo off
REM Python 走系统环境变量 PYTHON_HOME（公共工具链只装一份，多工程共用），缺失时回退 PATH 中的 python
set "MGPy=%PYTHON_HOME%"
if exist "%MGPy%\python.exe" set "PATH=%MGPy%;%MGPy%\Scripts;%PATH%"
cd /d "%~dp0.."

echo ============================================
echo   XianyuHunter EXE Build
echo ============================================
echo.
echo Build steps:
echo   1. Create clean build venv
echo   2. Install deps + PyInstaller + tray (optional)
echo   3. Lock deps to requirements-lock.txt
echo   4. Build SPA (if changed)
echo   5. PyInstaller package (dir mode)
echo   6. Copy resources (SPA + Chromium + model)
echo   7. Build installer (Inno Setup, optional)
echo.
echo Output: release\xianyu-hunter\xianyu-hunter.exe
echo.

echo.
echo [Pre-build] Generating unique patch version...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update-build-version.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Version generation failed, see output above
    pause
    exit /b 1
)
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-exe.ps1" %*

if errorlevel 1 (
    echo.
    echo [ERROR] Build failed, see output above
    echo.
    pause
    exit /b 1
)

echo.
echo ============================================
echo   Build complete!
echo ============================================
echo   Dist dir:  release\xianyu-hunter\
echo   EXE path:  release\xianyu-hunter\xianyu-hunter.exe
echo.
echo   Next:
echo   - Run: release\xianyu-hunter\xianyu-hunter.exe
echo   - Installer: release\XianyuHunter-Setup-v*.exe (needs Inno Setup)
echo ============================================
echo.
pause
exit
