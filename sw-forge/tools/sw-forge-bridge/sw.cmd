@echo off
rem sw_forge 本地桥入口：sw health / sw ops / sw census / sw reload
pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0sw.ps1" %*
