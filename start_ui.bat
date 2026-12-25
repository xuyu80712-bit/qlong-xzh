@echo off
setlocal
cd /d "%~dp0"
set "PORT=8002"
set "URL=http://127.0.0.1:%PORT%"

echo ============================================
echo   QLONG-XZH UI Panel
echo ============================================

set "PY=python"
%PY% -c "import pandas, uvicorn" >nul 2>&1
if errorlevel 1 goto TRY_PY312
goto PY_OK

:TRY_PY312
set "PY=py -3.12"
%PY% -c "import pandas, uvicorn" >nul 2>&1
if errorlevel 1 goto TRY_PY313
goto PY_OK

:TRY_PY313
set "PY=py -3.13"
%PY% -c "import pandas, uvicorn" >nul 2>&1
if errorlevel 1 goto NO_PY
goto PY_OK

:NO_PY
echo [ERROR] No Python interpreter with project dependencies found.
echo         Run: python -m pip install -r requirements.txt fastapi uvicorn
pause
exit /b 1

:PY_OK
echo [OK] Python: %PY%

netstat -ano | findstr /c:":%PORT% " | findstr /c:"LISTENING" >nul
if not errorlevel 1 (
    echo [INFO] Port %PORT% is already in use. Opening %URL%
    if not "%QLONG_NO_BROWSER%"=="1" start "" "%URL%"
    exit /b 0
)

if not exist "src\frontend\dist\index.html" (
    echo [INFO] Frontend not built, building with npm...
    pushd src\frontend
    call npm run build
    popd
    if not exist "src\frontend\dist\index.html" (
        echo [ERROR] Frontend build failed.
        pause
        exit /b 1
    )
)

echo [INFO] UI panel: %URL%
echo [INFO] Close this window to stop the service.
if not "%QLONG_NO_BROWSER%"=="1" powershell -NoProfile -Command "Start-Sleep -Seconds 2; Start-Process '%URL%'" >nul 2>&1
%PY% -m uvicorn src.services.api:app --host 127.0.0.1 --port %PORT%
echo.
echo [INFO] Service stopped.
pause
