@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Run start.bat once first, then run this file again.
  pause
  exit /b 1
)
set "YTD_DIR=%CD%"
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $d=$env:YTD_DIR; $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Downloader.lnk')); $s.TargetPath=Join-Path $d '.venv\Scripts\pythonw.exe'; $s.Arguments='launcher.pyw'; $s.WorkingDirectory=$d; $s.IconLocation=Join-Path $d 'app.ico'; $s.Save()"
if errorlevel 1 (echo Could not create the shortcut. See the error above.) else (echo The "Downloader" shortcut was created on the Desktop.)
pause
