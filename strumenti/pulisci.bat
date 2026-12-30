@echo off
rem ============================================================
rem  Sync Video: pulizia degli artefatti rigenerabili
rem
rem  Cancella solo cose che il programma ricrea da solo:
rem    - cache: il contenuto di .cache TRANNE i modelli ML (embedding_model,
rem      huggingface, whisper_openvino_*), piu' .mypy_cache, .ruff_cache,
rem      __pycache__, *.pyc
rem    - temp_slides (i PNG delle slide estratti durante la run), anche nelle
rem      cartelle di lezioni/*\temp_slides, i frame di verifica delle lezioni
rem      (lezioni/*\.cache\verify_frames) e i file .tmp rimasti nella cache del
rem      progetto (anche spostata da .env) e nelle cache delle lezioni
rem      (lezioni/*\.cache e lezioni/*\.cache\ppt_pdf)
rem    - prodotti della run: video_finale.* (anche anteprime.png), riepilogo.html,
rem      riepilogo_condiviso.html, riepilogo.json, *.log, diagnostica-*.zip,
rem      .analysis_frames, .analysis_refs, video *.tmp.mp4 rimasti da un'encoding
rem      interrotto (radice e lezioni\*)
rem
rem  NON tocca, per scelta esplicita:
rem    - i modelli ML in .cache (2,6 GB da riscaricare): si tolgono SOLO con
rem      --modelli. Prima un doppio clic li cancellava insieme al resto, e la
rem      run dopo ci metteva decine di minuti a riscaricarli
rem    - .venv     ambiente Python del progetto (si ricrea con crea_venv.bat)
rem    - tessdata  dati OCR di Tesseract (andrebbero riscaricati)
rem    - gli input podcast.m4a, presentazione.pdf e ogni altro audio/PDF
rem    - il codice e la documentazione
rem
rem  La conferma c'e' perche' cancellare i prodotti non costa zero: rifare
rem  il video richiede la trascrizione completa, che e' la fase piu' lenta.
rem  Con --forza si salta la domanda, per l'automazione.
rem
rem  Uso:
rem    pulisci.bat              mostra cosa cancella e chiede conferma
rem    pulisci.bat --forza      cancella senza chiedere
rem    pulisci.bat --modelli    rimuove anche i modelli ML (GB di re-download);
rem                            chiede una conferma dedicata [s/N]
rem    pulisci.bat --no-pause   non fermarsi alla fine (automazione)
rem
rem  NOTA: mantenere questo file in SOLO ASCII. I caratteri accentati
rem  (UTF-8 multibyte) confondono il parser di cmd.exe anche con chcp 65001
rem  e fanno eseguire i commenti come comandi.
rem ============================================================
setlocal enabledelayedexpansion
chcp 65001 > NUL
title Sync Video: Pulizia
rem Il file sta in strumenti/: la radice del progetto e' %~dp0..
rem Percorsi fissati PRIMA di shift: `shift` azzera %0, e da quel momento
rem %~dp0 diventa la cartella corrente.
set "STRUMENTI=%~dp0"
set "BASE=%~dp0.."
cd /d "%BASE%"

rem Le opzioni si leggono PRIMA di call _python.bat: il ramo di errore del
rem helper usa PAUSE_IT, e inizializzarlo dopo lasciava la finestra chiudersi
rem subito con doppio clic da Explorer.
set "FORZA=0"
set "PAUSE_IT=1"
set "MODELLI=0"
if not "%~1"=="" for %%A in (%*) do (
    if /i "%%A"=="--forza" set "FORZA=1"
    if /i "%%A"=="--modelli" set "MODELLI=1"
    if /i "%%A"=="--no-pause" set "PAUSE_IT=0"
)
rem Con --modelli si passa tieni_modelli=0 a svuota_cache.
set "TIENI_MODELLI=1"
if "%MODELLI%"=="1" set "TIENI_MODELLI=0"

rem --- Scelta Python: helper condiviso (preferisce .venv, vedi _python.bat) ---
rem Serve anche per risolvere la cache dal .env: usare il `python` del PATH
rem faceva fallire la sonda su chi ha SOLO .venv, e la pulizia finiva
rem sulla .cache sbagliata mentre diceva "Pulizia finita".
call "%STRUMENTI%_python.bat"
if errorlevel 1 (
    if "%PAUSE_IT%"=="1" pause
    exit /b 1
)

echo +============================================================+
echo.
echo    S Y N C   V I D E O
echo    Pulizia . cache, slide temporanee, output
echo.
echo +============================================================+
echo.
echo Verranno cancellati, se presenti:
echo   contenuto di .cache TRANNE i modelli ML (embedding_model, huggingface,
echo   whisper_openvino_*), piu' .mypy_cache, .ruff_cache, __pycache__, *.pyc
echo   PNG delle slide in temp_slides (anche lezioni\*\temp_slides) e
echo   frame di verifica delle lezioni (lezioni\*\.cache\verify_frames),
echo   file .tmp rimasti nella cache del progetto (anche spostata da .env)
echo   e in lezioni\*\.cache
echo   video_finale.mp4, video_finale.srt, video_finale.vtt,
echo   video_finale.capitoli.txt, video_finale.anteprime.png,
echo   riepilogo.html, riepilogo_condiviso.html, riepilogo.json, *.log
echo   (anche le copie ruotate .log.1-.log.3),
echo   diagnostica-* (zip e cartelle rimaste), .analysis_frames, .analysis_refs,
echo   video *.tmp.mp4 rimasti da un'encoding interrotto (radice e lezioni\*)
echo.
if "%MODELLI%"=="1" echo ATTENZIONE: con --modelli si rimuovono anche i modelli ML.
if "%MODELLI%"=="0" echo I modelli ML NON verranno toccati (per rimuoverli: --modelli).
echo NON verranno toccati: .venv, tessdata, gli input.
echo.

rem Sonda unica: stampa "cache|spazio liberabile" su una riga sola (ne' il
rem percorso ne' le cifre possono contenere `|`). La risposta va su un file
rem temporaneo e si rilegge con for /f: niente call dinamici.
set "CACHE_REALE="
set "SPAZIO_LIBERO="
set "SONDA=%TEMP%\sync_video_sonda.txt"
rem Con --forza lo spazio non serve (nessuna domanda): la sonda salta il calcolo.
!PY_CMD! -c "import sys; sys.path.insert(0,'src'); from config import CACHE_DIR, BASE_DIR; from cache_maintenance import spazio_pulibile, format_bytes; print(str(CACHE_DIR) + '|' + ('' if sys.argv[2]=='1' else format_bytes(spazio_pulibile(BASE_DIR, CACHE_DIR, tieni_modelli=sys.argv[1]=='1'))))" "!TIENI_MODELLI!" "!FORZA!" > "!SONDA!" 2>NUL
if exist "!SONDA!" for /f "usebackq tokens=1,2 delims=|" %%A in ("!SONDA!") do (
    set "CACHE_REALE=%%A"
    set "SPAZIO_LIBERO=%%B"
)
if exist "!SONDA!" del /q /f "!SONDA!" >NUL 2>&1

if "%FORZA%"=="1" goto cancella
if defined SPAZIO_LIBERO if not "!SPAZIO_LIBERO!"=="" if not "!SPAZIO_LIBERO!"=="0 B" echo Spazio che verra' liberato: !SPAZIO_LIBERO!
if defined SPAZIO_LIBERO if not "!SPAZIO_LIBERO!"=="" if not "!SPAZIO_LIBERO!"=="0 B" echo.

rem Con --modelli si rimuovono GB di modelli: la domanda e' dedicata e
rem serve un si' esplicito (default: no, niente cancellazione).
if "%MODELLI%"=="1" goto chiedi_modelli
set "RISPOSTA="
set /p "RISPOSTA=Procedi? [S/n] "
if /i "%RISPOSTA%"=="n" goto annulla
goto cancella

:chiedi_modelli
set "RISPOSTA="
set /p "RISPOSTA=Confermi la rimozione dei modelli ML? (GB da riscaricare) [s/N] "
if /i "%RISPOSTA%"=="s" goto cancella
if /i "%RISPOSTA%"=="si" goto cancella
goto annulla

:cancella
set "ERRORI=0"
echo.
echo --- cache ---
rem La cache puo' essere spostata da SYNC_VIDEO_CACHE_DIR nel .env: cancellare
rem sempre ".cache" faceva dire "Pulizia finita" mentre quella vera restava.
rem CACHE_REALE l'ha gia' riempita la sonda qui sopra (anche con --forza).
if not defined CACHE_REALE (
    echo   ERRORE: impossibile risolvere la cache dal .env: interrompo.
    set "ERRORI=1"
    goto fine
)
rem --- contenuto della cache: lo svuota Python, tenendo i modelli ML ---
rem `svuota_cache` (cache_maintenance.py) rimuove tutto il primo livello di
rem .cache tranne embedding_model, huggingface e whisper_openvino_*. Prima
rem qui c'era `rd /s /q` su tutta la cartella: un doppio clic cancellava
rem anche i 2,6 GB di modelli e la run dopo li riscaricava da zero.
rem Con --modelli si passa tieni_modelli=0 (comportamento di prima).
rem Cache e flag viaggiano come argomenti (sys.argv[1], sys.argv[2]) e non
rem dentro la stringa Python: il percorso puo' avere spazi o apostrofi.
!PY_CMD! -c "import sys; sys.path.insert(0,'src'); from pathlib import Path; from cache_maintenance import svuota_cache, riepilogo_svuotamento; print('   ' + riepilogo_svuotamento(svuota_cache(Path(sys.argv[1]), tieni_modelli=sys.argv[2]=='1')))" "!CACHE_REALE!" "!TIENI_MODELLI!"
if errorlevel 1 (
    echo   ERRORE: pulizia della cache non riuscita
    set "ERRORI=1"
)
rem Temporanei di copia atomica anche nella cache del progetto, che puo'
rem essere spostata da .env: se la pulizia Python non li ha tolti, si
rem cancellano qui.
for %%C in ("!CACHE_REALE!" "!CACHE_REALE!\ppt_pdf") do (
    if exist "%%~C\*.tmp" (
        del /q /f "%%~C\*.tmp" 2>NUL
        if errorlevel 1 (
            echo   NON rimossi %%~C\*.tmp
            set "ERRORI=1"
        ) else (
            echo   rimossi %%~C\*.tmp
        )
    )
)
rem rd /s /q non chiede conferma: la domanda e' gia' stata fatta sopra.
rem Controllare ERRORLEVEL: un file bloccato lasciava la cartella li'
rem mentre il messaggio diceva "rimossa", e l'uscita era 0.
for %%D in (".mypy_cache" ".ruff_cache" "src\.mypy_cache" "strumenti\.ruff_cache" "__pycache__" "temp_slides" ".analysis_frames" ".analysis_refs") do (
    if exist "%%~D" (
        rd /s /q "%%~D" 2>NUL
        if errorlevel 1 (
            echo   NON rimossa %%~D
            set "ERRORI=1"
        ) else (
            echo   rimossa %%~D
        )
    )
)
rem Stesse cartelle dentro ogni lezione: le temp_slides e i frame di verifica
rem della lezione vivono sotto lezioni\NOME e la pulizia della cache qui sopra
rem (sulla sola cache del progetto) non li vedeva.
if exist "lezioni" for /d %%L in ("lezioni\*") do (
    for %%D in ("%%~L\temp_slides" "%%~L\.cache\verify_frames") do (
        if exist "%%~D" (
            rd /s /q "%%~D" 2>NUL
            if errorlevel 1 (
                echo   NON rimossa %%~D
                set "ERRORI=1"
            ) else (
                echo   rimossa %%~D
            )
        )
    )
    if exist "%%~L\*.tmp.mp4" (
        del /q /f "%%~L\*.tmp.mp4" 2>NUL
        if errorlevel 1 (
            echo   NON rimossi %%~L\*.tmp.mp4
            set "ERRORI=1"
        ) else (
            echo   rimossi %%~L\*.tmp.mp4
        )
    )
    rem Temporanei di copia atomica rimasti dopo un'interruzione.
    for %%C in ("%%~L\.cache" "%%~L\.cache\ppt_pdf") do (
        if exist "%%~C\*.tmp" (
            del /q /f "%%~C\*.tmp" 2>NUL
            if errorlevel 1 (
                echo   NON rimossi %%~C\*.tmp
                set "ERRORI=1"
            ) else (
                echo   rimossi %%~C\*.tmp
            )
        )
    )
)
rem Il bytecode puo' stare in piu' punti (radice, src, src\scripts): si
rem cercano ovunque sotto src, senza mai entrare in .venv.
if exist "src" for /d /r "src" %%D in (__pycache__) do @if exist "%%D" (
    rd /s /q "%%D" 2>NUL
    if errorlevel 1 (
        echo   NON rimossa %%~fD
        set "ERRORI=1"
    ) else (
        echo   rimossa %%~fD
    )
)
if exist "src\*.pyc" (
    del /s /q "src\*.pyc" >NUL 2>NUL
    if errorlevel 1 (
        echo   NON rimossi src\*.pyc
        set "ERRORI=1"
    )
)

echo --- prodotti della run ---
rem Elenco chiuso, niente wildcard sui nomi: un file dell'utente che per
rem caso si chiama video_finale* e' comunque un prodotto nostro, ma gli
rem input (podcast.m4a, presentazione.pdf) non rientrano mai in questi
rem pattern e restano al loro posto.
rem I nomi vecchi (transcript_raw.txt nella radice, temp_vosk_audio.wav
rem dell'ex motore Vosk, riepilogo.md del vecchio foglio) non li scrive
rem piu' nessuno, ma una cartella aggiornata puo' averne ancora uno: si
rem cancellano come prima, senza pubblicizzarli fra i prodotti della run.
rem Sottotitoli e capitoli del video predefinito sono prodotti della run:
rem con --output il nome segue il video scelto e resta accanto a lui.
for %%F in ("video_finale.mp4" "video_finale.srt" "video_finale.vtt" "video_finale.capitoli.txt" "video_finale.anteprime.png" "riepilogo.html" "riepilogo_condiviso.html" "riepilogo.json" "riepilogo.md" "transcript_raw.txt" "temp_vosk_audio.wav") do (
    if exist "%%~F" (
        del /q /f "%%~F" 2>NUL
        if errorlevel 1 (
            echo   NON rimosso %%~F
            set "ERRORI=1"
        ) else (
            echo   rimosso %%~F
        )
    )
)
rem Un'encoding interrotto (crash, spegnimento) lascia video_finale.<id>.tmp.mp4
rem accanto al video: il nome e' unico, quindi non viene mai riusato. video.py
rem lo toglie solo dopo 24 ore al prossimo encoding; qui si fa subito.
if exist "*.tmp.mp4" (
    del /q /f "*.tmp.mp4" 2>NUL
    if errorlevel 1 (
        echo   NON rimossi *.tmp.mp4
        set "ERRORI=1"
    ) else (
        echo   rimossi *.tmp.mp4
    )
)
if exist "*.log" (
    del /q /f "*.log" 2>NUL
    if errorlevel 1 (
        echo   NON rimossi *.log
        set "ERRORI=1"
    )
)
rem Log ruotati da --log-file (config.LOG_FILE_BACKUP_COUNT = 3).
for %%L in ("*.log.1" "*.log.2" "*.log.3") do (
    if exist "%%~L" (
        del /q /f "%%~L" 2>NUL
        if errorlevel 1 (
            echo   NON rimossi %%~L
            set "ERRORI=1"
        ) else (
            echo   rimossi %%~L
        )
    )
)
if exist "diagnostica-*.zip" (
    del /q /f "diagnostica-*.zip" 2>NUL
    if errorlevel 1 (
        echo   NON rimossi diagnostica-*.zip
        set "ERRORI=1"
    )
)
rem Un'interruzione durante la diagnostica (Ctrl+C, crash) lascia la cartella
rem diagnostica-<data>-<suffisso> accanto al progetto: scrivi_bundle la cancella
rem nel proprio finally, ma se il processo muore prima resta li'. Cancellare
rem solo lo zip lasciava quella cartella a ogni interruzione.
if exist "diagnostica-*" for /d %%D in ("diagnostica-*") do (
    rd /s /q "%%D" 2>NUL
    if errorlevel 1 (
        echo   NON rimossa %%~D
        set "ERRORI=1"
    ) else (
        echo   rimossa %%~D
    )
)

:fine
echo.
if "!ERRORI!"=="1" (
    echo Pulizia INCOMPLETA: alcuni elementi non sono stati cancellati.
    echo Controlla permessi e file aperti, poi rilancia.
) else (
    echo Pulizia finita.
)
if "%MODELLI%"=="1" echo Non toccati: .venv, tessdata, podcast.m4a, presentazione.pdf
if "%MODELLI%"=="1" echo    I modelli ML sono stati rimossi con --modelli.
if "%MODELLI%"=="0" echo Non toccati: .venv, tessdata, podcast.m4a, presentazione.pdf, i modelli ML
if "%MODELLI%"=="0" echo    I modelli ML si rimuovono solo con --modelli.
if "%PAUSE_IT%"=="1" pause
endlocal & exit /b %ERRORI%

:annulla
echo.
echo Pulizia annullata: niente e' stato cancellato.
if "%PAUSE_IT%"=="1" pause
endlocal & exit /b 0
