@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if %ERRORLEVEL% neq 0 (
    echo.
    echo [PC Control Bridge] Exited with error code %ERRORLEVEL%.
    pause
)
endlocal
