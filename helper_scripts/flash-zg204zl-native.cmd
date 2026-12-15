@echo off
setlocal
py -3.12 "%~dp0flash_zg204zl.py" --native %*
exit /b %errorlevel%
