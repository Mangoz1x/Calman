@echo off
rem Double-click this file in File Explorer (or run setup.bat in a terminal).
rem It finds a new enough Python, then hands over to the guided setup.
setlocal EnableExtensions
cd /d "%~dp0"
title Calman setup

if exist "scripts\wizard.py" goto have_files
echo.
echo The rest of the Calman folder isn't next to this file.
echo If you opened it from inside the ZIP: close this, right-click the ZIP,
echo choose "Extract All", then double-click setup.bat in the extracted folder.
set CODE=1
goto finish

:have_files
call :find_python
if defined PY goto run
echo.
echo This needs Python 3.10 or newer from python.org, and this computer doesn't have one yet.
echo (The Microsoft Store's Python doesn't count: Windows keeps it in a sandbox, so it
echo can't change the Claude app's settings.)
where winget >nul 2>&1
if errorlevel 1 goto no_python
set "A="
set /p "A=Install Python 3.12 now, with Windows' own installer (winget)? [Y/n] "
if /i "%A:~0,1%"=="n" goto no_python
set TRY=1

:install
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
call :find_python
if defined PY goto run
if %TRY% geq 3 goto no_python
echo That didn't finish (attempt %TRY% of 3). Trying again in 5 seconds...
set /a TRY+=1
timeout /t 5 /nobreak >nul
goto install

:no_python
echo.
echo Install Python from https://www.python.org/downloads/ (the big yellow button;
echo tick "Add python.exe to PATH" on the installer's first screen),
echo then double-click setup.bat again. Nothing has been changed yet.
start "" "https://www.python.org/downloads/"
set CODE=1
goto finish

:run
%PY% "scripts\wizard.py" %*
set CODE=%ERRORLEVEL%

:finish
echo.
echo Press any key to close.
pause >nul
exit /b %CODE%

rem --- PY = a command that starts Python 3.10 or newer, or nothing ------------
rem Not the Microsoft Store's Python (it lives under WindowsApps): Windows redirects
rem what it writes under AppData to a private copy, so Claude never sees its changes.
:find_python
set "PY="
for %%C in ("py -3" "python" "python3") do if not defined PY call :try %%~C
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do if not defined PY if exist "%%~D\python.exe" call :try "%%~D\python.exe"
exit /b 0

:try
%* -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) and 'WindowsApps' not in sys.executable + sys.base_prefix else 1)" >nul 2>&1
if not errorlevel 1 set PY=%*
exit /b 0
