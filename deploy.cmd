@echo off
REM Deploy do superchoquebot no Fly.io (duplo clique)
cd /d "%~dp0"
where fly >nul 2>&1 && (fly deploy) || ("%USERPROFILE%\.fly\bin\flyctl.exe" deploy)
echo.
pause
