@echo off
rem ASCII only: cmd.exe parses .cmd with the OEM code page, keep this file plain.
rem Real logic lives in build.ps1 (UTF-8 with BOM).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1" %*
exit /b %ERRORLEVEL%
