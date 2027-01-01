@echo off
setlocal
cd /d "%~dp0"

rem Desktop client stub: WinForms + WebView2, small single-file stub.
rem The server copies this stub and appends embedded HTML to generate a client exe.

set "CSC=C:\Program Files\Microsoft Visual Studio\2022\Community\MSBuild\Current\Bin\Roslyn\csc.exe"
if not exist "%CSC%" set "CSC=C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo [FAILED] csc.exe not found
  exit /b 1
)

set "FW=C:\Program Files (x86)\Reference Assemblies\Microsoft\Framework\.NETFramework\v4.8"
if not exist "%FW%\mscorlib.dll" set "FW=C:\Windows\Microsoft.NET\Framework64\v4.0.30319"

if not exist "native_client\bin" mkdir "native_client\bin"
if exist "native_client\bin\QuestionDistributionClient.exe" del /f /q "native_client\bin\QuestionDistributionClient.exe"

"%CSC%" -nologo -target:winexe -platform:x64 -optimize+ -out:"native_client\bin\QuestionDistributionClient.exe" ^
  -r:"%FW%\mscorlib.dll" -r:"%FW%\System.dll" -r:"%FW%\System.Core.dll" ^
  -r:"%FW%\System.Windows.Forms.dll" -r:"%FW%\System.Drawing.dll" ^
  -r:"native_client\lib\Microsoft.Web.WebView2.Core.dll" ^
  -r:"native_client\lib\Microsoft.Web.WebView2.WinForms.dll" ^
  -resource:native_client\lib\Microsoft.Web.WebView2.Core.dll,QDClient.WebView2.Core.dll ^
  -resource:native_client\lib\Microsoft.Web.WebView2.WinForms.dll,QDClient.WebView2.WinForms.dll ^
  -resource:native_client\lib\WebView2Loader.dll,QDClient.WebView2Loader.dll ^
  "native_client\ClientApp.cs"

if errorlevel 1 (
  echo [FAILED] Build failed, see output above.
  exit /b 1
)

echo [DONE] native_client\bin\QuestionDistributionClient.exe
for %%F in ("native_client\bin\QuestionDistributionClient.exe") do echo Size: %%~zF bytes
endlocal
