@echo off
chcp 65001 >nul
title cppgraph setup wizard
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\wizard.ps1" %*
exit /b %ERRORLEVEL%
