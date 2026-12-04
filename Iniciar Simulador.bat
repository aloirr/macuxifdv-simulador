@echo off
rem Abre o Simulador pelo Python, sem .exe (para PCs que bloqueiam .exe).
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw -3 iniciar.py & exit /b 0)
where pythonw >nul 2>nul && (start "" pythonw iniciar.py & exit /b 0)
echo Python 3 nao encontrado neste computador.
echo Instale o Python 3.12 (python.org, com a opcao "tcl/tk") ou peca ao TI.
pause
