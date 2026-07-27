@echo off
cd /d "%~dp0"
python main.py --desktop
if errorlevel 1 pause
