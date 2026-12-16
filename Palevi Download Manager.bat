@echo off
REM Peluncur Palevi Download Manager (PDM) untuk Windows (tanpa jendela terminal hitam).
setlocal
set "PYWEXE=C:\Users\lenovo\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe"
set "PYEXE=C:\Users\lenovo\AppData\Local\Python\pythoncore-3.15-64\python.exe"
cd /d "%~dp0"
if exist "%PYWEXE%" (
    start "" "%PYWEXE%" "%~dp0turbodl\integrations\launch.py" %*
    exit /b 0
)
if not exist "%PYEXE%" set "PYEXE=python"
"%PYEXE%" -m turbodl %*
if errorlevel 1 pause
endlocal
