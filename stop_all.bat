@echo off
title Stop All Services
color 0C
echo ========================================
echo    Stop All Services
echo ========================================
echo.

echo [INFO] Stopping Vento Main...
taskkill /FI "WINDOWTITLE eq Vento Main*" /T >nul 2>&1

echo [INFO] Stopping VentoGhost...
taskkill /FI "WINDOWTITLE eq VentoGhost*" /T >nul 2>&1

echo [INFO] Stopping VentoAPI...
taskkill /FI "WINDOWTITLE eq VentoAPI*" /T >nul 2>&1

echo [INFO] Stopping Cloudflare Tunnel...
taskkill /FI "WINDOWTITLE eq Cloudflare Tunnel*" /T >nul 2>&1

timeout /t 2 /nobreak >nul

echo.
echo ========================================
echo All services stopped!
echo ========================================
echo.
pause
