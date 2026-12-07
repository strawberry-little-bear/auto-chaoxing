@echo off
setlocal EnableExtensions
cd /d "%~dp0"

call :detect_python
if defined PYTHON_EXE goto python_ready

echo.
echo Python 3.10+ was not found. Installing Python 3.12...
where winget >nul 2>nul
if not errorlevel 1 (
  winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity
  call :detect_python
  if defined PYTHON_EXE goto python_ready
)

echo Winget is unavailable or the installation did not complete. Downloading from python.org...
set "PYTHON_INSTALLER=%TEMP%\python-3.12.10-amd64.exe"
set "PYTHON_INSTALLER_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Invoke-WebRequest -Uri '%PYTHON_INSTALLER_URL%' -OutFile '%PYTHON_INSTALLER%'"
if errorlevel 1 goto python_install_failed
"%PYTHON_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0 Shortcuts=1
if errorlevel 1 goto python_install_failed
call :detect_python
if not defined PYTHON_EXE goto python_install_failed

:python_ready
echo Using Python:
"%PYTHON_EXE%" %PYTHON_ARGS% --version

set "NEED_ENV="
set "NEED_DEPS="
if not exist ".venv\Scripts\python.exe" set "NEED_ENV=1"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if errorlevel 1 (
    echo Existing environment is incompatible. Recreating it...
    "%PYTHON_EXE%" %PYTHON_ARGS% -m venv --clear .venv
    if errorlevel 1 goto venv_failed
    set "NEED_ENV=1"
  )
)

if defined NEED_ENV (
  echo Creating Python environment...
  "%PYTHON_EXE%" %PYTHON_ARGS% -m venv .venv
  if errorlevel 1 goto venv_failed
)

".venv\Scripts\python.exe" -c "import fastapi,uvicorn,httpx,Crypto,apscheduler,bs4,anthropic,websockets,cryptography" >nul 2>nul
if errorlevel 1 set "NEED_DEPS=1"

if defined NEED_DEPS (
  echo Installing project dependencies...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  if errorlevel 1 goto dependency_failed
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto dependency_failed
)

start "" http://127.0.0.1:8765
".venv\Scripts\python.exe" run.py
pause
exit /b 0

:detect_python
set "PYTHON_EXE="
set "PYTHON_ARGS="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 goto detect_py_launcher
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 goto detect_python_path
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" goto detect_python313
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto detect_python312
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" goto detect_python311
if exist "%LOCALAPPDATA%\Programs\Python\Python310\python.exe" goto detect_python310
exit /b 0

:detect_py_launcher
set "PYTHON_EXE=py"
set "PYTHON_ARGS=-3"
exit /b 0

:detect_python_path
set "PYTHON_EXE=python"
exit /b 0

:detect_python313
set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
exit /b 0

:detect_python312
set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
exit /b 0

:detect_python311
set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
exit /b 0

:detect_python310
set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
exit /b 0

:python_install_failed
echo.
echo Python installation failed.
echo Install Python 3.12 manually from https://www.python.org/downloads/windows/
echo Select "Add python.exe to PATH" during installation, then run start.bat again.
pause
exit /b 1

:venv_failed
echo.
echo Failed to create the Python virtual environment.
pause
exit /b 1

:dependency_failed
echo.
echo Failed to install project dependencies. Check the network and try again.
pause
exit /b 1
