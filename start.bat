@echo off
cd /d "%~dp0"
echo Setting up. The first run may take a few minutes...
if not exist .venv py -m venv .venv || goto :fail
call .venv\Scripts\activate.bat || goto :fail
python -m pip install -q -U -r requirements.txt || echo Update failed, continuing with the installed version.
python app.py
:fail
pause
