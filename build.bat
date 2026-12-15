@echo off
setlocal
cd /d "%~dp0"

rem ===== Single-file EXE build (PySide6 GUI, bundled HTML template + sample questions) =====

set "PY=C:\Users\Admin\AppData\Local\Python\pythoncore-3.14-64\python.exe"
if not exist "%PY%" set "PY=python"

if exist "build" rmdir /s /q "build"
if exist "dist\QuestionDistributionServer.exe" del /f /q "dist\QuestionDistributionServer.exe"

"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --name QuestionDistributionServer ^
  --add-data "app\client_template.html;app" ^
  --add-data "questions;questions" ^
  --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets ^
  --exclude-module PySide6.QtWebEngineQuick --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick ^
  --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtSql ^
  --exclude-module PySide6.QtOpenGL --exclude-module PySide6.QtOpenGLWidgets --exclude-module PySide6.QtPrintSupport ^
  --exclude-module PySide6.QtSvg --exclude-module PySide6.QtTest --exclude-module PySide6.QtDBus ^
  --exclude-module PySide6.QtDesigner --exclude-module PySide6.QtHelp --exclude-module PySide6.QtUiTools ^
  --exclude-module tkinter --exclude-module unittest --exclude-module pydoc --exclude-module email ^
  --exclude-module http --exclude-module xml --exclude-module asyncio --exclude-module websockets ^
  app.py

if errorlevel 1 (
  echo [FAILED] Build failed, see output above.
  exit /b 1
)

echo [DONE] dist\QuestionDistributionServer.exe
for %%F in ("dist\QuestionDistributionServer.exe") do echo Size: %%~zF bytes
endlocal
