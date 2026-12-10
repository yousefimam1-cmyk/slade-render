@echo off
chcp 65001 >nul
setlocal
rem Pulls the cloud voice files (voice.yml) into Videos\Voice. usage: PULL_VOICE.bat [name]
set PYTHONUTF8=1
cd /d "%~dp0"
uv run --python-preference only-system --python 3.12 --with cryptography pull_voice.py %* || (echo FAILED & if not defined SLADE_HUB pause & exit /b 1)
if not defined SLADE_HUB pause
exit /b 0
