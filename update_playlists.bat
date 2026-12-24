@echo off
rem Update every living playlist whose timer is due. Suitable for Windows Task Scheduler.
cd /d "%~dp0"
python -m youtube_university.cli update-all --due
