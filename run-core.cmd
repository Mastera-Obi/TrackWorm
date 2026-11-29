@echo off
setlocal
pushd "%~dp0"
set "PYTHONUTF8=1"

if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv 2>nul
  if errorlevel 1 py -3 -m venv .venv
  if errorlevel 1 goto setup_failed
)
set "CORE_PY=.venv\Scripts\python.exe"
"%CORE_PY%" -c "import shapely; assert shapely.__version__ == '2.1.2'" >nul 2>&1
if errorlevel 1 (
  "%CORE_PY%" -m pip install -r requirements-core.txt
  if errorlevel 1 goto setup_failed
)

if "%~1"=="" goto demo
"%CORE_PY%" -m trackbench.backend %*
set "CORE_EXIT=%ERRORLEVEL%"
popd
exit /b %CORE_EXIT%

:demo
"%CORE_PY%" examples\offline_demo.py
set "CORE_EXIT=%ERRORLEVEL%"
echo.
pause
popd
exit /b %CORE_EXIT%

:setup_failed
echo.
echo Track Workbench setup failed. Install Python 3.12 or newer and run again.
if "%~1"=="" pause
popd
exit /b 1
