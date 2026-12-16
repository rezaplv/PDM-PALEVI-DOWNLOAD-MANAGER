@echo off
REM Bangun paket aplikasi .EXE mandiri di folder dist\PaleviDownloadManager\
setlocal
set "PYEXE=C:\Users\lenovo\AppData\Local\Python\pythoncore-3.15-64\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"
cd /d "%~dp0"
"%PYEXE%" build_exe.py --install-pyinstaller
if errorlevel 1 pause
endlocal
