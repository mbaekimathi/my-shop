@echo off
setlocal
cd /d "%~dp0"

REM Comms queue worker for MY-SHOP.
REM Drains queued communication campaigns (SMS/WhatsApp) in small batches —
REM the local stand-in for the cPanel cron that runs
REM `manage.py process_comms_queue` on the hosted install.
REM Scheduled via Task Scheduler (every minute); each pass is cheap when idle.

set "PY="
if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" set "PY=%VIRTUAL_ENV%\Scripts\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=%CD%\venv\Scripts\python.exe"
if not defined PY if exist "env\Scripts\python.exe" set "PY=%CD%\env\Scripts\python.exe"
if not defined PY set "PY=python"

"%PY%" manage.py process_comms_queue >> logs\comms-queue.log 2>&1
