@echo off
rem Watch a crash on a PC with a GPU: watch.cmd <release folder> [v005^|v050]
rem First copy CrashReplay.dll into <release>\Modules\Plugin and enable the D3D9Client module.
rem The v0.1.6a release also needs: Visual Studio (debug C++ runtime), libcurl-d.dll, VC++ 2010 x64 runtime.
set CASE=%2
if "%CASE%"=="" set CASE=v050
copy /y "%~dp0crash.scn" "%~1\Scenarios\crash-%CASE%.scn" >nul
set CR_DATA=%~dp0replay\%CASE%.bin
set CR_LOG=%TEMP%\crash-%CASE%
set CR_APPROACH=6
set CR_FRAME=0.05
cd /d "%~1"
Modules\Server\SpaceXpanse.exe -s crash-%CASE% -p D3D9Client -p CrashReplay
