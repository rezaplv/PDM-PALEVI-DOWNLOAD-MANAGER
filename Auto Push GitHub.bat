@echo off
REM Otomatis commit & push semua perubahan terbaru ke GitHub (origin/main).
REM Mode:
REM   Klik 2x "Auto Push GitHub.bat"          -> langsung commit & push sekali
REM   "Auto Push GitHub.bat" --watch          -> pantau perubahan otomatis setiap 30 detik & auto-push
setlocal
cd /d "%~dp0"

if /i "%~1"=="--watch" goto :watch

git add -A
git diff --cached --quiet
if %errorlevel%==0 (
    echo Tidak ada perubahan baru untuk di-push.
    git push -u origin main
    goto :done
)
for /f "tokens=1-4 delims=/ " %%a in ('date /t') do set "D=%%a-%%b-%%c"
for /f "tokens=1-2 delims=: " %%a in ('time /t') do set "T=%%a:%%b"
git commit -m "Update PDM (%D% %T%)"
git push -u origin main
goto :done

:watch
echo [Auto-Push Watch Aktif] Memantau perubahan di "%cd%" setiap 30 detik...
echo Tekan Ctrl+C untuk berhenti.
:loop
git add -A >nul 2>&1
git diff --cached --quiet >nul 2>&1
if not %errorlevel%==0 (
    for /f "tokens=1-4 delims=/ " %%a in ('date /t') do set "D=%%a-%%b-%%c"
    for /f "tokens=1-2 delims=: " %%a in ('time /t') do set "T=%%a:%%b"
    echo [%T%] Perubahan terdeteksi, melakukan commit & push...
    git commit -m "Auto-update PDM (%D% %T%)"
    git push origin main
)
timeout /t 30 /nobreak >nul
goto :loop

:done
if errorlevel 1 pause
endlocal
