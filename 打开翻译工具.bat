@echo off
rem Double-click to open the magic-translator UI.
rem Starts the server if it is not running, then opens the browser.
setlocal
cd /d "%~dp0"

set "PY="
rem 1) a normal Python on PATH
for %%P in (python.exe) do if not defined PY set "PY=%%~$PATH:P"
rem 2) common install locations
if not defined PY if exist "D:\PYTHON\python.exe" set "PY=D:\PYTHON\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
rem 3) the DSH bundled runtime (newest first)
if not defined PY for /d %%D in ("%USERPROFILE%\.dsh\dsh-runtimes\*") do (
  if exist "%%D\dependencies\python\python.exe" set "PY=%%D\dependencies\python\python.exe"
)

if not defined PY (
  echo Could not find python.exe. Install Python 3 or set PY manually in this file.
  pause
  exit /b 1
)

echo Using %PY%
"%PY%" open_ui.py
if errorlevel 1 pause
endlocal