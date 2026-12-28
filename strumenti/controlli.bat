@echo off
rem ============================================================
rem  Sync Video: controlli del codice in un unico comando
rem
rem  Esegue, nello stesso ordine della CI piu' gli extra locali:
rem    ruff, mypy su win32/linux/darwin, la suite veloce (i test lenti
rem    girano solo nella CI notturna), _debug_hardware.py (encoder reali).
rem
rem  NON e' la verifica post-run del video (quella e' analysis_sync.py,
rem  vedi docs/verifica.md): qui si controlla il codice.
rem
rem  Uso:
rem    controlli.bat                 tutti i controlli
rem    controlli.bat --no-pause      non fermarsi (automazione)
rem    controlli.bat mypy            solo i controlli col nome che contiene "mypy"
rem  Esito: 0 se tutto passa, 1 se qualcosa fallisce, 2 se il filtro
rem         non trova nulla o mancano ruff/mypy (requirements-dev.txt).
rem
rem  NOTA: mantenere questo file in SOLO ASCII. I caratteri accentati
rem  (UTF-8 multibyte) confondono il parser di cmd.exe anche con chcp 65001
rem  e fanno eseguire i commenti come comandi.
rem ============================================================
setlocal enabledelayedexpansion
chcp 65001 > NUL
title Sync Video: Controlli del codice
rem Il file sta in strumenti/: la radice del progetto e' %~dp0..
rem Percorsi fissati PRIMA di shift: `shift` azzera %0, e da quel momento
rem %~dp0 diventa la cartella corrente.
set "STRUMENTI=%~dp0"
set "BASE=%~dp0.."
cd /d "%BASE%"

set "PAUSE_IT=1"
set "CONTROLLI_ARGS="
:parse
if "%~1"=="" goto run
if /i "%~1"=="--no-pause" (set "PAUSE_IT=0"& shift & goto parse)
set "CONTROLLI_ARGS=!CONTROLLI_ARGS! %1"
shift
goto parse

:run
echo +============================================================+
echo.
echo    S Y N C   V I D E O
echo    Controlli del codice . CI + mypy 3 piattaforme
echo.
echo +============================================================+

rem --- Scelta Python: helper condiviso (vedi _python.bat) ---
rem Se non c'e' nessun Python il helper prova a installarlo con winget ed
rem esce con 1 se non riesce: ha gia' spiegato cosa fare.
call "%STRUMENTI%_python.bat"
if errorlevel 1 (
    echo.
    if "%PAUSE_IT%"=="1" pause
    exit /b 1
)
echo Python scelto: !PY_CMD!
!PY_CMD! src\controlli.py!CONTROLLI_ARGS!
set "EXIT=%ERRORLEVEL%"

echo.
if "%EXIT%"=="0" (
    echo Controlli: TUTTO OK.
) else (
    echo Controlli: QUALCOSA E' FALLITO ^(codice %EXIT%^).
)
if "%PAUSE_IT%"=="1" pause
endlocal & exit /b %EXIT%
