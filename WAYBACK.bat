@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem The Microsoft Store placeholder can shadow python.exe.
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY goto nopython

%PY% wayback.py %*
set "RC=%errorlevel%"
if "%~1"=="" if not "%RC%"=="0" pause
exit /b %RC%

:nopython
echo Python 3.9 or newer is required.
echo   https://www.python.org/downloads/
if "%~1"=="" pause
exit /b 1
