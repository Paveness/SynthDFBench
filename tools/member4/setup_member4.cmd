@echo off
setlocal
rem Resolve everything from this file, including folders whose names contain spaces.
if defined SYNTHDF_PYTHON goto custom_python

"%~dp0.venv-member4\Scripts\python.exe" -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto local_python

py -3 -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto py_launcher

python -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto path_python

python3 -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto path_python3

echo ERROR: A working Python 3.10 or newer installation was not found.
echo Install Python from https://www.python.org/downloads/ and run this file again.
echo Or set SYNTHDF_PYTHON to the full path of your installed python.exe.
exit /b 1

:custom_python
"%SYNTHDF_PYTHON%" -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 goto invalid_custom
"%SYNTHDF_PYTHON%" "%~dp0bootstrap_member4.py" %*
exit /b %errorlevel%

:invalid_custom
echo ERROR: SYNTHDF_PYTHON must point to a working Python 3.10 or newer executable.
exit /b 1

:local_python
"%~dp0.venv-member4\Scripts\python.exe" "%~dp0bootstrap_member4.py" %*
exit /b %errorlevel%

:py_launcher
py -3 "%~dp0bootstrap_member4.py" %*
exit /b %errorlevel%

:path_python
python "%~dp0bootstrap_member4.py" %*
exit /b %errorlevel%

:path_python3
python3 "%~dp0bootstrap_member4.py" %*
exit /b %errorlevel%
