@echo off
rem One-command operator entry point for Windows CMD. Examples:
rem   deployment\refresh-and-migrate.cmd -Mode Refresh
rem   deployment\refresh-and-migrate.cmd -Mode Resume
rem   deployment\refresh-and-migrate.cmd -DiagnoseBackupHeader
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0refresh-and-migrate.ps1" %*
exit /b %ERRORLEVEL%
