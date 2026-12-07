@echo off
setlocal
title PC Control Bridge - Optional Virtual Display Driver Setup

:menu
cls
echo ============================================================
echo   PC Control Bridge - Virtual Display Driver (Optional)
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\vdd.ps1" -Action status
echo.
echo   [1] Install Virtual Display Driver (via winget - Admin)
echo   [2] Enable Virtual Display (Admin)
echo   [3] Disable Virtual Display (Admin)
echo   [4] Refresh Status
echo   [Q] Quit
echo.
set /p choice=Select an option [1-4, Q]: 

if /I "%choice%"=="1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\vdd.ps1" -Action install
    pause
    goto menu
)
if /I "%choice%"=="2" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\vdd.ps1" -Action enable
    pause
    goto menu
)
if /I "%choice%"=="3" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\vdd.ps1" -Action disable
    pause
    goto menu
)
if /I "%choice%"=="4" goto menu
if /I "%choice%"=="Q" goto end
goto menu

:end
endlocal
