@echo off
setlocal
title Detector Logger

pushd "%~dp0" || (
    echo Could not open the detector logger folder.
    pause
    exit /b 1
)

if not exist "detector_logger.py" (
    echo Put detector_logger.py in the same folder as this launcher.
    popd
    pause
    exit /b 1
)

where py.exe >nul 2>&1
if errorlevel 1 (
    echo The Windows Python launcher was not found.
    echo Set up Python.
    popd
    pause
    exit /b 1
)

echo Starting the detector logger. Leave this window open while it runs.
echo Press Ctrl+C to stop logging.
echo.
py.exe ".\detector_logger.py" --url "http://192.168.0.98/events.cxg" --interval 30
set "logger_exit_code=%errorlevel%"
popd

if not "%logger_exit_code%"=="0" (
    echo.
    echo The detector logger stopped with an error. See the message above.
    pause
)
exit /b %logger_exit_code%
