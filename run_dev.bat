@echo off
chcp 65001 >nul
title Ramma - MODO DESENVOLVIMENTO

:: Usa o .venv (Python 3.12) que já tem tudo instalado
set "PY_EXE=%~dp0.venv\Scripts\python.exe"

if not exist "%PY_EXE%" (
    echo [ERRO] .venv nao encontrado. Rode setup uma vez.
    pause
    exit /b 1
)

echo [INFO] Modo dev: monitora mudancas, reinicia so se necessario
echo.

"%PY_EXE%" modo_dev.py

echo.
echo ========================================================
echo  Modo Desenvolvimento finalizado.
echo ========================================================
pause