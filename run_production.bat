@echo off
setlocal
cd /d "%~dp0"

REM Production WSGI server for MY-SHOP.
REM gunicorn cannot run on Windows (it needs Unix fcntl), so this serves the
REM app with waitress — a production WSGI server with a real thread pool.
REM manage.py runserver is a single-process dev server and its autoreloader
REM scans the whole project tree every second — do not use it for real traffic.
REM
REM Optional settings (environment variables):
REM   WAITRESS_LISTEN=0.0.0.0:8000   bind address:port
REM   WAITRESS_THREADS=8             request threads (each can hold a MySQL conn)
REM   DEPLOY_PYTHON=C:\path          Python to use (otherwise auto-detected)

if not defined WAITRESS_LISTEN set "WAITRESS_LISTEN=0.0.0.0:8000"
if not defined WAITRESS_THREADS set "WAITRESS_THREADS=8"

set "PY="
if defined DEPLOY_PYTHON set "PY=%DEPLOY_PYTHON%"
if not defined PY if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" set "PY=%VIRTUAL_ENV%\Scripts\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=%CD%\venv\Scripts\python.exe"
if not defined PY if exist "env\Scripts\python.exe" set "PY=%CD%\env\Scripts\python.exe"
if not defined PY set "PY=python"
echo Using Python: %PY%

"%PY%" -c "import waitress" 2>nul
if errorlevel 1 (
  echo.
  echo waitress is not installed. Run: "%PY%" -m pip install waitress
  exit /b 1
)

REM WhiteNoise serves the collected staticfiles/ copy in production — refresh
REM it first so browsers never get stale JS/CSS.
"%PY%" manage.py collectstatic --noinput
if errorlevel 1 (
  echo.
  echo collectstatic failed — not starting the server.
  exit /b 1
)

echo Serving MY-SHOP via waitress on %WAITRESS_LISTEN% (%WAITRESS_THREADS% threads)...
"%PY%" -m waitress --listen=%WAITRESS_LISTEN% --threads=%WAITRESS_THREADS% myshop.wsgi:application
