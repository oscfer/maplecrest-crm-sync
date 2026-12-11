@echo off
rem Windows: double-click to start the Maplecrest review app. The first time, it installs the app.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 install.py 2>nul || python install.py || (pause & exit /b 1)
)
".venv\Scripts\python.exe" -m maplecrest app
pause
