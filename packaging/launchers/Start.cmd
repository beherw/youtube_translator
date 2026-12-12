@echo off
setlocal
set "RUNTIME=%~dp0app\python"
set "PYTHONHOME="
set "PYTHONPATH="
if not exist "%RUNTIME%\python.exe" goto incomplete
if not exist "%RUNTIME%\python312._pth" goto incomplete
if not exist "%RUNTIME%\python312.zip" goto incomplete
if not exist "%RUNTIME%\Lib\site-packages\yt_dlp\__init__.py" goto incomplete
if not exist "%RUNTIME%\Lib\site-packages\edge_tts\__init__.py" goto incomplete
if not exist "%~dp0app\app.py" goto incomplete
pushd "%~dp0" || goto incomplete
if /I "%~1"=="--check" goto check
"%RUNTIME%\python.exe" -B -X utf8 "%~dp0app\app.py"
goto done

:check
"%RUNTIME%\python.exe" -B -X utf8 -c "import encodings, ssl, app, aiohttp, yt_dlp, edge_tts; print('Portable Python OK')"
goto done

:done
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" pause
exit /b %RESULT%

:incomplete
echo App files are missing or still online-only.
echo Extract the entire ZIP to a local folder and open Start.cmd from that folder.
pause
exit /b 2
