@echo off
setlocal
rem CAD Converter 1.0 installer - copies the tool into this user's Houdini 22.0 preferences.
rem Nothing is installed system-wide. Run it again to update (your edited default rules are kept as .previous).
set "SRC=%~dp0cad_converter"
if not exist "%SRC%\houdini\otls\cad_converter.hda" (
  echo Cannot find the cad_converter folder next to this installer.
  pause & exit /b 1
)
for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('MyDocuments')"`) do set "DOCS=%%D"
if "%DOCS%"=="" set "DOCS=%USERPROFILE%\Documents"
set "PREF=%DOCS%\houdini22.0"
if not "%HOUDINI_USER_PREF_DIR%"=="" set "PREF=%HOUDINI_USER_PREF_DIR%"
set "DST=%PREF%\cad_converter"
echo Installing CAD Converter 1.0 into:
echo   %DST%
echo.
if not exist "%PREF%\packages" mkdir "%PREF%\packages"
if exist "%DST%\classify_rules.json" copy /Y "%DST%\classify_rules.json" "%DST%\classify_rules.previous.json" >nul
robocopy "%SRC%" "%DST%" /E /XD venv __pycache__ /XF setup.log state.json _setup_job.py /NFL /NDL /NJH /NJS /NP
if errorlevel 8 (
  echo Copy failed - is Houdini open with the CAD Browser running? Close Houdini and try again.
  pause & exit /b 1
)
copy /Y "%SRC%\cad_converter.json" "%PREF%\packages\cad_converter.json" >nul
if exist "%DST%\wheels" (echo Offline libraries included: first setup will not need the internet.) else (echo First setup downloads the Open CASCADE libraries ^(about 60 MB^).)
echo.
echo Done. Start (or restart) Houdini 22.0:
echo   - Shelf: + ^> Shelves ^> CAD Converter  (CAD Import, CAD Browser, CAD UV, CAD Setup)
echo   - Tab menu: CAD Converter 1.0, CAD UV 1.0
echo   - First STEP/IGES import asks to set up the runtime (needs Python 3.11 - 3.14 from python.org).
echo.
pause
