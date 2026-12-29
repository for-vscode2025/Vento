@echo off
title Vento ^& VentoGhost ^& VentoAPI Launcher
color 0A
echo ========================================
echo    Vento ^& VentoGhost ^& VentoAPI Launcher
echo ========================================
echo.

REM Auto-detect Python interpreter (skip eski_versiya / Python 3.13)
set PYTHON_CMD=

REM Check venv first
if exist "%~dp0Vento\.venv\Scripts\python.exe" (
    set PYTHON_CMD=%~dp0Vento\.venv\Scripts\python.exe
    goto :found_python
)
if exist "%~dp0.venv\Scripts\python.exe" (
    set PYTHON_CMD=%~dp0.venv\Scripts\python.exe
    goto :found_python
)

REM Check for Python 3.10/3.11/3.12 via py launcher
for %%v in (3.12 3.11 3.10) do (
    py -%%v --version >nul 2>&1
    if not errorlevel 1 (
        set PYTHON_CMD=py -%%v
        goto :found_python
    )
)

REM Check system python (filter out eski_versiya)
for /f "delims=" %%i in ('where python 2^>nul') do (
    echo %%i | findstr /i "eski_versiya" >nul
    if errorlevel 1 (
        set PYTHON_CMD=%%i
        goto :found_python
    )
)

if "%PYTHON_CMD%"=="" (
    echo [ERROR] No suitable Python 3.10/3.11/3.12 found!
    echo [INFO] Please install Python 3.10, 3.11, or 3.12
    pause
    exit /b 1
)

:found_python
echo [INFO] Using Python: %PYTHON_CMD%

REM Ensure VentoAPI .env exists
if not exist "%~dp0VentoAPI\.env" (
    echo [INFO] VentoAPI/.env not found, copying from .env.example...
    copy "%~dp0VentoAPI\.env.example" "%~dp0VentoAPI\.env" >nul
    echo [INFO] Please edit VentoAPI/.env with your credentials
)

echo [INFO] Starting all services in single window...
echo.

%PYTHON_CMD% "%~dp0run_all.py"

echo.
echo ========================================
echo All services stopped!
echo ========================================
echo.
pause
