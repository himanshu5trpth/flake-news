@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
python "%SCRIPT_DIR%flake-news\scripts\flakehunt.py" %*
exit /b %ERRORLEVEL%
