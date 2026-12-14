@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%~dp0py_nuitka_gui.py"
    goto finished
)
where python >nul 2>nul
if not errorlevel 1 (
    python "%~dp0py_nuitka_gui.py"
    goto finished
)
echo Python was not found. Install Python 3.10 or newer with Tcl/Tk support.
pause
exit /b 1
:finished
if errorlevel 1 (
    echo.
    echo The application could not start or exited with an error.
    echo Check Python, Tcl/Tk, and the dependencies described in README.md.
    pause
    exit /b 1
)
exit /b 0
