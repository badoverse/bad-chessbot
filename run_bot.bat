@echo off
cd /d "%~dp0"
title venice_bot
echo Starting venice_bot from C:\chessbot ...
".venv\Scripts\python.exe" venice_bot.py %*
echo.
echo Bot exited with code %ERRORLEVEL%
pause
