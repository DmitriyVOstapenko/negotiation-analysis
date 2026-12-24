@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "NA_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "NA_ARCH=%PROCESSOR_ARCHITEW6432%"
set "NA_VARIANT="
if /i "%NA_ARCH%"=="AMD64" set "NA_VARIANT=x64"
if /i "%NA_ARCH%"=="ARM64" set "NA_VARIANT=arm64"
if not defined NA_VARIANT (
    echo This installer requires Windows x64 or ARM64.
    pause
    exit /b 1
)
set "NA_PAYLOAD=%~dp0%NA_VARIANT%\plugin"
if not exist "%~dp0install.py" goto extract
if not exist "%NA_PAYLOAD%\BUILD-MANIFEST.json" goto extract
if not exist "%NA_PAYLOAD%\runtime\python.exe" goto extract
if /i "%~1"=="--paste" goto paste
if "%~1"=="" goto picker
"%NA_PAYLOAD%\runtime\python.exe" -B -X utf8 "%~dp0install.py" --payload "%NA_PAYLOAD%" --folder "%~1"
goto finish

:paste
"%NA_PAYLOAD%\runtime\python.exe" -B -X utf8 "%~dp0install.py" --payload "%NA_PAYLOAD%" --paste
goto finish

:picker
"%NA_PAYLOAD%\runtime\python.exe" -B -X utf8 "%~dp0install.py" --payload "%NA_PAYLOAD%"

:finish
set "NA_RESULT=%ERRORLEVEL%"
pause
exit /b %NA_RESULT%

:extract
echo Extract the entire ZIP first, then open Install.cmd in the extracted folder.
pause
exit /b 1
