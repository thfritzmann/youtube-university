@echo off
rem Launch YouTube University (Windows). Double-click this file.
cd /d "%~dp0"
python app.py
if errorlevel 1 pause
