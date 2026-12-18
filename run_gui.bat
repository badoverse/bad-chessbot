@echo off
cd /d "%~dp0"
title Chess Bot
".venv\Scripts\python.exe" chessbot_gui.py
echo.
echo Bot GUI exited with code %ERRORLEVEL%
pause
