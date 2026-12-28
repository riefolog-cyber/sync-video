@echo off
rem ============================================================
rem  Sync Video: raccoglie la diagnostica da inviare a chi assiste
rem
rem  Sostituisce gli screenshot tagliati: versioni, referto verifica_pc,
rem  numeri dell'ultima run. NON contiene audio, slide, video, trascrizioni
rem  o .env: solo nomi di file e numeri.
rem
rem  Non installa e non modifica il progetto (scrive solo il proprio zip):
rem  disattiva l'installazione automatica di Python prima di chiamare
rem  l'helper condiviso. Si puo' lanciare anche su un PC rotto.
rem
rem  Uso:
rem    diagnostica.bat                 crea diagnostica-<data>.zip qui
rem    diagnostica.bat --no-pause      non fermarsi (automazione)
rem  Esito: 0 se lo zip e' pronto, 1 se non si riesce a scriverlo.
rem
rem  NOTA: mantenere questo file in SOLO ASCII. I caratteri accentati
rem  (UTF-8 multibyte) confondono il parser di cmd.exe anche con chcp 65001
rem  e fanno eseguire i commenti come comandi.
rem ============================================================
setlocal enabledelayedexpansion
chcp 65001 > NUL
title Sync Video: Diagnostica
rem Il file sta in strumenti/: la radice del progetto e' %~dp0..
rem Percorsi fissati PRIMA di shift: `shift` azzera %0, e da quel momento
rem %~dp0 diventa la cartella corrente.
set "STRUMENTI=%~dp0"
set "BASE=%~dp0.."
cd /d "%BASE%"

set "PAUSE_IT=1"
:parse
if "%~1"=="" goto run
if /i "%~1"=="--no-pause" (set "PAUSE_IT=0"& shift & goto parse)
goto run

:run
echo +============================================================+
echo.
echo    S Y N C   V I D E O
echo    Diagnostica . informazioni per l'assistenza
echo.
echo +============================================================+

rem --- Scelta Python: helper condiviso (vedi _python.bat) ---
rem Qui non si installa nulla: l'opt-out dice all'helper di limitarsi ad
rem avvisare se Python manca (vedi _python.bat), poi si esce con 1.
set "SYNC_VIDEO_NO_PYTHON_INSTALL=1"
call "%STRUMENTI%_python.bat"
if errorlevel 1 (
    echo.
    echo [ERRORE] Serve Python per la diagnostica. Vedi il messaggio qui sopra.
    if "%PAUSE_IT%"=="1" pause
    exit /b 1
)
echo Python scelto: !PY_CMD!

rem --- Solo raccolta: nessuna installazione, nessuna pipeline ---
!PY_CMD! src\diagnostica.py
set "EXIT=%ERRORLEVEL%"

echo.
if "%EXIT%"=="0" (
    echo Diagnostica pronta: invia lo zip indicato qui sopra.
) else (
    echo Diagnostica: non riesco a scrivere lo zip. Leggi la riga qui sopra.
)
if "%PAUSE_IT%"=="1" pause
endlocal & exit /b %EXIT%
