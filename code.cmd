@echo off
where python >nul 2>&1 || (echo Python 3.10 or newer is required. 1>&2 & exit /b 1)
python "%~dp0dev.py" %*
exit /b %errorlevel%
