@echo off
setlocal enabledelayedexpansion
chcp 65001 > NUL
title Check Modello Embedding (regola e5)
rem Il file sta in strumenti/: la radice del progetto e' %~dp0..
rem Percorsi fissati PRIMA di shift: `shift` azzera %0, e da quel momento
rem %~dp0 diventa la cartella corrente.
set "STRUMENTI=%~dp0"
set "BASE=%~dp0.."
cd /d "%BASE%"

echo +============================================================+
echo.
echo    S Y N C   V I D E O
echo    Modello embedding . controllo e regola e5
echo.
echo +============================================================+
echo.

rem --- Scelta Python: helper condiviso (vedi _python.bat) ---
rem Se non c'e' nessun Python il helper prova a installarlo con winget ed
rem esce con 1 se non riesce: ha gia' spiegato cosa fare.
call "%STRUMENTI%_python.bat"
if errorlevel 1 (
    echo.
    echo Codice di uscita: 1
    echo 1 = nessun Python disponibile
    exit /b 1
)
echo Python scelto: !PY_CMD!
!PY_CMD! src\scripts\check_embedding_models.py
set "EXIT=%ERRORLEVEL%"
echo.
echo +--------------------------------------+
echo Codice di uscita: %EXIT%
echo  0 = nessuna azione necessaria
echo  2 = azione consigliata (fai il test A/B)
echo  3 = errore di rete (ripeti il controllo)
echo +--------------------------------------+
echo.
rem Il percorso del report lo stampa lo script: la cache puo' venire dal .env
rem (SYNC_VIDEO_CACHE_DIR), che cmd.exe non legge. Ricostruirlo qui indicava
rem all'utente un file diverso da quello realmente scritto.
echo.

exit /b %EXIT%
