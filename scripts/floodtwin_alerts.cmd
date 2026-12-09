@echo off
rem Daily FloodTwin check of saved places (run by Windows Task Scheduler "FloodTwinAlerts").
rem Shows a Windows notification when a place has >= 30% chance of a 10-year flood; output goes to cache\alerts.log.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
if not exist cache mkdir cache
python -m floodtwin.alerts --threshold 0.3 --notify >> cache\alerts.log 2>&1
