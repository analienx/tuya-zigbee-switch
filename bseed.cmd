@echo off
python "%~dp0helper_scripts\bseed_cli.py" %*
exit /b %errorlevel%
