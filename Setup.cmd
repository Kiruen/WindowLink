@echo off
cd /d "%~dp0"
py -3.11 -m venv target\venv || exit /b 1
target\venv\Scripts\python.exe -m pip install -r requirements.txt || exit /b 1
call "Window Link.cmd"
