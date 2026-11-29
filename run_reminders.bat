@echo off
cd /d "%~dp0"
call venv\Scripts\activate.bat
python manage.py send_rent_reminders >> reminders.log 2>&1
