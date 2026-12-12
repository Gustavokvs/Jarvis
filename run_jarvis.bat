@echo off
chcp 65001 >nul
title Ramma - Assistente de Voz

:: Usa o .venv (Python 3.12) que já tem tudo instalado
set "PY_EXE=%~dp0.venv\Scripts\python.exe"

if not exist "%PY_EXE%" (
    echo [ERRO] .venv nao encontrado. Rode setup uma vez.
    pause
    exit /b 1
)

echo [INFO] Iniciando Ramma...
echo.

"%PY_EXE%" main.py

echo.
echo ========================================================
echo  Ramma finalizado.
echo ========================================================
pause