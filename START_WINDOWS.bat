@echo off
title Spotwise
cd /d "%~dp0"
set PY=py -3
%PY% --version >nul 2>&1
if errorlevel 1 set PY=python
%PY% --version >nul 2>&1
if errorlevel 1 goto nopython
if exist ".venv\ready.txt" goto key
echo First start: installing. This takes a few minutes and needs internet.
%PY% -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
echo ok> ".venv\ready.txt"
:key
if exist ".env" goto run
echo.
echo Paste your AI key (Groq or OpenAI) and press Enter. No key yet? Just press Enter.
set "KEY="
set /p "KEY=Key: "
if not defined KEY goto run
echo LLM_API_KEY=%KEY%> ".env"
:run
echo.
echo Spotwise is opening in your browser. Keep this window open.
".venv\Scripts\python.exe" -m streamlit run app.py
pause
exit /b
:nopython
echo Python is not installed. Get it from python.org and tick "Add Python to PATH", then open this file again.
pause
exit /b
:failed
echo Something went wrong while installing. Send a photo of this window for help.
pause
