@echo off
rem Wrapper started by Task Scheduler. Edit WRF_PYTHON to the full path of the Python that has
rem xarray + netCDF4 + matplotlib etc. installed (the account running the task may not have PATH set).
setlocal
set "WRF_PYTHON=C:\Python312\python.exe"
if not exist "%WRF_PYTHON%" set "WRF_PYTHON=python"
set "WRF_DIR=%~dp0.."
cd /d "%WRF_DIR%"
"%WRF_PYTHON%" "%WRF_DIR%\wrf_watcher.py" --config "%WRF_DIR%\config.json" %*
exit /b %ERRORLEVEL%
