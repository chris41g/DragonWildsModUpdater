@echo off
setlocal
rem Dragonwilds Mod Updater launcher. Double-click for the menu, or run: dwmu <command>
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
where py >nul 2>nul || goto trypython
py -3 -m dwmu %*
exit /b %errorlevel%
:trypython
where python >nul 2>nul || goto nopython
python -m dwmu %*
exit /b %errorlevel%
:nopython
echo Python 3.10 or newer is required: https://www.python.org/downloads/
echo During install, tick "Add python.exe to PATH".
pause
exit /b 1
