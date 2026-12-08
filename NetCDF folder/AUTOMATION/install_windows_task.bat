@echo off
rem Usage:  install_windows_task.bat [HOURS]      HOURS = 3, 4, 5 or 6 (default 3)
rem Run from a normal (non-elevated) Command Prompt as the account that should run the job.
rem schtasks asks for that account's Windows password (needed to run "whether user is logged on or not").
setlocal
set "HOURS=%~1"
if "%HOURS%"=="" set "HOURS=3"
if not "%HOURS%"=="3" if not "%HOURS%"=="4" if not "%HOURS%"=="5" if not "%HOURS%"=="6" (
  echo HOURS must be 3, 4, 5 or 6 & exit /b 2
)
set "WRAPPER=%~dp0run_wrf_watcher.bat"
rem /tr needs the path wrapped in escaped quotes so folders with spaces work.
schtasks /create /tn "WRF Watcher" /tr "\"%WRAPPER%\"" /sc HOURLY /mo %HOURS% /st 00:05 /ru "%USERDOMAIN%\%USERNAME%" /rp * /rl LIMITED /f
exit /b %ERRORLEVEL%
