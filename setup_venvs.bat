@echo off
title Setup Python Virtual Environments
color 0B
echo ========================================
echo    Setup Vento Virtual Environments
echo ========================================
echo.

REM Find Python 3.10/3.11/3.12
set PYTHON_CMD=
for %%v in (3.12 3.11 3.10) do (
    py -%%v --version >nul 2>&1
    if not errorlevel 1 (
        set PYTHON_CMD=py -%%v
        goto :found_python
    )
)

if "%PYTHON_CMD%"=="" (
    echo [ERROR] No Python 3.10/3.11/3.12 found via py launcher
    pause
    exit /b 1
)

:found_python
echo [INFO] Using Python: %PYTHON_CMD%
echo.

REM Create Vento venv (delete if exists to ensure clean install)
if exist "%~dp0Vento\.venv" (
    echo [INFO] Removing existing Vento venv...
    rmdir /s /q "%~dp0Vento\.venv"
)
echo [INFO] Creating Vento venv...
%PYTHON_CMD% -m venv "%~dp0Vento\.venv"
echo [INFO] Installing Vento requirements...
"%~dp0Vento\.venv\Scripts\python.exe" -m pip install --upgrade pip
"%~dp0Vento\.venv\Scripts\python.exe" -m pip install -r "%~dp0Vento\requirements.txt"

REM Create VentoGhost venv (delete if exists)
if exist "%~dp0VentoGhost\.venv" (
    echo [INFO] Removing existing VentoGhost venv...
    rmdir /s /q "%~dp0VentoGhost\.venv"
)
echo [INFO] Creating VentoGhost venv...
%PYTHON_CMD% -m venv "%~dp0VentoGhost\.venv"
echo [INFO] Installing VentoGhost requirements...
"%~dp0VentoGhost\.venv\Scripts\python.exe" -m pip install --upgrade pip
"%~dp0VentoGhost\.venv\Scripts\python.exe" -m pip install -r "%~dp0VentoGhost\requirements.txt"

REM Create VentoAPI venv (delete if exists)
if exist "%~dp0VentoAPI\.venv" (
    echo [INFO] Removing existing VentoAPI venv...
    rmdir /s /q "%~dp0VentoAPI\.venv"
)
echo [INFO] Creating VentoAPI venv...
%PYTHON_CMD% -m venv "%~dp0VentoAPI\.venv"
echo [INFO] Installing VentoAPI requirements...
"%~dp0VentoAPI\.venv\Scripts\python.exe" -m pip install --upgrade pip
"%~dp0VentoAPI\.venv\Scripts\python.exe" -m pip install -r "%~dp0VentoAPI\requirements.txt"

echo.
echo ========================================
echo Virtual environments setup complete!
echo ========================================
echo.
pause
