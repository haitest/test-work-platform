@echo off
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python ms_coverage_web.py
) else (
  "C:\Users\Administrator\.workbuddy\binaries\python\versions\3.13.12\python.exe" ms_coverage_web.py
)
pause
