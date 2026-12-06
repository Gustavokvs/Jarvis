@echo off
chcp 65001 >nul
title JARVIS / Ramma - MODO DESENVOLVIMENTO

:: Detecta Python 3.12 (preferido por wheels), senão usa python do PATH
set "PY_EXE="
for %%v in (3.12 3.11 3.10) do (
    if not defined PY_EXE (
        py -%%v -c "import sys; print(sys.version)" >nul 2>&1 && set "PY_EXE=py -%%v"
    )
)
if not defined PY_EXE (
    where python >nul 2>nul && set "PY_EXE=python"
)

if not defined PY_EXE (
    echo [ERRO] Python nao encontrado. Instale 3.10+ em https://python.org
    pause
    exit /b 1
)

echo [INFO] Usando: %PY_EXE%
echo [INFO] Modo dev: monitora mudancas, so reinicia se IA ja estiver rodando
echo.

%PY_EXE% modo_dev.py

echo.
echo ========================================================
echo  Modo Desenvolvimento finalizado.
echo ========================================================
pause