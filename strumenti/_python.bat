@echo off
rem Seleziona il Python da usare e lo espone in PY_CMD.
rem
rem 1. Se esiste la cartella .venv del progetto (creata con crea_venv.bat) si
rem    usa QUEL Python: e' l'ambiente dedicato del progetto, e nessun altro
rem    programma installato sul PC puo' cambiarne i pacchetti. Per tornare al
rem    Python di sistema basta impostare SYNC_VIDEO_NO_VENV=1.
rem 2. Altrimenti preferisce il 3.13 su x86-64 (ultima della finestra
rem    supportata, hardware.py 3.11-3.13) e il 3.11 su Windows ARM/Snapdragon
rem    (x64 emulato, la versione su cui il progetto e' collaudato li'), poi le
rem    altre della finestra, infine il launcher di default. Il 3.10 non e'
rem    piu' candidato: fine supporto 2026-10-01.
rem
rem 3. Su macchina ARM64 scarta gli interpreti ARM64 nativi e prende solo
rem    quelli x86-64 emulati (platform.machine == AMD64). I pacchetti del
rem    progetto non hanno wheel win_arm64 (py-rust-stemmers via fastembed per
rem    nessuna versione, pyyaml senza win_arm64 su 3.11): con il Python nativo
rem    pip compila dai sorgenti e muore senza toolchain C++/Rust. Con quello
rem    emulato ci sono le wheel win_amd64 e tutto si installa da solo,
rem    trascrizione su CPU inclusa.
rem
rem Prima passa cerca una versione che abbia GIA' le dipendenze del progetto
rem (fastembed): se un Python esiste ma e' "nudo" (es. appena installato senza
rem i pacchetti), viene saltato invece di essere scelto e far fallire
rem l'installazione automatica. Se nessuna versione ha i pacchetti (primo
rem avvio), ripiega su qualsiasi Python disponibile: il bootstrap di main.py
rem installera' tutto da solo.
rem
rem Se NON esiste alcun Python, prova a installarlo con winget: e' un
rem eseguibile di Windows, quindi funziona anche quando Python non c'e' (e
rem questa e' l'unica cosa che bootstrap() non puo' fare, perche' bootstrap
rem gira dentro Python). Con SYNC_VIDEO_NO_PYTHON_INSTALL=1 non installa
rem nulla e si limita ad avvisare.
rem
rem Uso:  call "%~dp0_python.bat"   poi   %PY_CMD% script.py
rem Esce con 0 se PY_CMD e' valido, con 1 se nessun Python e' disponibile.
rem
rem NON richiede 'setlocal enabledelayedexpansion' nel chiamante: usa solo
rem %VAR%, 'if errorlevel' e '&&', che il parser risolve senza espansione
rem ritardata. La versione precedente la richiedeva, e senza di essa la
rem ricerca falliva in silenzio con PY_CMD vuoto: con l'installazione
rem automatica questo avrebbe fatto partire winget su un PC che aveva gia'
rem Python. E' esattamente cio' che succede a chi digita 'call _python.bat'
rem da un prompt cmd, dove l'espansione ritardata non e' attiva.
rem Per lo stesso motivo la ricerca usa 'goto' e non 'call :subroutine':
rem dentro un blocco, l'errore di una subroutine non sempre torna al
rem chiamante e la selezione risultava sbagliata (sceglieva un Python che
rem non aveva i pacchetti invece del primo che li aveva).
rem
rem NOTA: mantenere questo file in SOLO ASCII. I caratteri accentati
rem (UTF-8 multibyte) confondono il parser di cmd.exe anche con chcp 65001
rem e fanno eseguire i commenti come comandi.

rem Il percorso del progetto passa alla sonda Python tramite variabile
rem d'ambiente: interpollarlo dentro una stringa Python (r'...') rompeva
rem la sonda se la cartella conteneva un apostrofo (O'Brien, D'Angelo).
rem Questo file sta in strumenti/, un livello sotto la radice del progetto:
rem %~dp0 e' strumenti\, quindi la radice del progetto e' %~dp0..
set "SYNC_VIDEO_SRC=%~dp0..\src"
set "_SONDA=import os,platform,sys;sys.path.insert(0,os.environ.get('SYNC_VIDEO_SRC',''));from hardware import PYTHON_MAX as _MAX,PYTHON_MIN as _MIN;sys.exit(0 if _MIN <= sys.version_info[:2] <= _MAX and not (os.environ.get('SYNC_VIDEO_ARCH')=='ARM64' and platform.machine()=='ARM64') else 1)"

rem L'architettura e' un contratto pubblico per i chiamanti (crea_venv.bat
rem la legge dopo `call`): va impostata PRIMA del ramo .venv, che esce con
rem goto senza passare dal blocco qui sotto.
set "_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "_ARCH=%PROCESSOR_ARCHITEW6432%"
set "SYNC_VIDEO_ARCH=%_ARCH%"

if "%SYNC_VIDEO_NO_VENV%"=="1" goto senza_venv

rem Le virgolette fanno parte del valore di PY_CMD: il percorso del progetto
rem puo' contenere spazi, e i chiamanti usano %PY_CMD% cosi' com'e'.
rem Anche la .venv va sondata: una venv creata con Python 3.14/3.15 o con
rem Python ARM64 nativo faceva saltare tutti i controlli della finestra.
if exist "%~dp0..\.venv\Scripts\python.exe" (
    "%~dp0..\.venv\Scripts\python.exe" -c "%_SONDA%" >NUL 2>&1 && (
        set "PY_CMD="%~dp0..\.venv\Scripts\python.exe""
        rem Uscire direttamente qui lasciava _SONDA/SYNC_VIDEO_SRC nel
        rem chiamante, violando il contratto di :pulisci_e_esci.
        goto pulisci_e_esci
    )
)

:senza_venv

rem ---------------------------------------------------------------------
rem Quale Python usare/installare dipende dall'ARCHITETTURA di questa
rem macchina, non dalla macchina su cui il progetto e' stato sviluppato:
rem  - ARM64 (Snapdragon e simili): 3.11, la versione su cui il progetto e'
rem    stata collaudata su Windows ARM, con Python x86-64 emulato. Restare
rem    sull'x86-64 emulato e' ancora necessario: py-rust-stemmers (dipendenza
rem    di fastembed) non pubblica wheel win_arm64, quindi l'installazione su
rem    un Python ARM64 nativo si fermerebbe sulla compilazione dai sorgenti.
rem  - x86-64 (tutti i PC Intel/AMD): 3.13, l'ultima della finestra
rem    supportata (hardware.py: 3.11 - 3.13) e verde in matrice CI. Resta
rem    piu' recente del 3.12 e non ha controindicazioni: il 3.11 e' solo il
rem    fallback per chi ce l'ha gia' o per ARM.
rem
rem %PROCESSOR_ARCHITEW6432% e' l'architettura REALE quando questo cmd.exe
rem gira emulato su Windows ARM: %PROCESSOR_ARCHITECTURE% direbbe AMD64,
rem cioe' l'architettura del processo, non della macchina. Senza questo
rem controllo un PC ARM si farebbe passare per x86-64 e riceverebbe il
rem pacchetto sbagliato.
rem
rem _PY_ORDINE e' anche l'ordine in cui vengono cercate le versioni gia'
rem installate, cosi' che su x86-64 venga usato il 3.13 e non un 3.11
rem lasciato sul PC per un motivo qualsiasi. Il 3.10 non c'e' piu': e' a
rem fine supporto dal 2026-10-01 ed e' fuori dalla finestra di hardware.py.
rem ---------------------------------------------------------------------
set "_PY_VERSION=3.13"
set "_PY_ORDINE=3.13 3.12 3.11"
if /i "%_ARCH%"=="ARM64" (
    set "_PY_VERSION=3.11"
    set "_PY_ORDINE=3.11 3.12 3.13"
)
set "_PY_PKG=Python.Python.%_PY_VERSION%"
rem Versione completa per l'URL python.org (la richiede con micro inclusa):
rem tenere aggiornata insieme a _PY_VERSION qui sopra.
set "_PY_FULL=3.13.17"
if /i "%_ARCH%"=="ARM64" set "_PY_FULL=3.11.9"
rem L'architettura va detta anche a Python: ogni candidato sotto si scarta da
rem solo se e' ARM64 nativo su macchina ARM64 (punto 3 qui sopra). Nome con
rem prefisso per non pestare variabili dell'utente.
rem Su ARM64 anche l'auto-installazione deve chiedere la versione x86-64:
rem il default di winget sarebbe di nuovo quella ARM64.
set "_WINGET_ARCH="
if /i "%_ARCH%"=="ARM64" set "_WINGET_ARCH=--architecture x64"

call :cerca_python
if not errorlevel 1 goto pulisci_e_esci

rem --- Nessun Python adatto su questa macchina ---
if "%SYNC_VIDEO_NO_PYTHON_INSTALL%"=="1" goto nessun_python

echo.
echo +--------------------------------------+
echo    Python non trovato o non adatto: lo installo
echo +--------------------------------------+
echo.
echo Architettura rilevata: %_ARCH%
echo Installo Python %_PY_VERSION% (%_PY_PKG%, circa 25 MB): provo winget,
echo se manca o fallisce scarico da python.org. Una volta sola, solo su
echo questo PC. Per farlo a mano, o per saltare questo passo, vedi README.
echo.
winget install --id %_PY_PKG% -e --scope user --silent --accept-package-agreements --accept-source-agreements --disable-interactivity %_WINGET_ARCH%
if errorlevel 1 goto install_diretta

goto dopo_install_python

rem ------------------------------------------------------------
rem install_diretta: winget manca o ha fallito. Si cerca l'installer esatto
rem nella cartella del programma (chiavetta USB, PC offline con file portato
rem a mano: niente download), altrimenti si scarica da python.org. In entrambi
rem i casi la firma Authenticode va verificata PRIMA di eseguire il file.
rem ------------------------------------------------------------
:install_diretta
set "_SETUP_EXE="
rem SOLO il nome esatto: il vecchio wildcard prendeva il primo installer
rem presente nella cartella, anche di un'altra versione (soprattutto su ARM,
rem dove serve quello x86-64 e non quello ARM64). La versione e' poi ricontrollata
rem sui risultati dopo l'installazione.
if exist "%~dp0..\python-%_PY_FULL%-amd64.exe" set "_SETUP_EXE=%~dp0..\python-%_PY_FULL%-amd64.exe"
if "%_SETUP_EXE%"=="" goto install_scarica
echo Trovato installer locale: python-%_PY_FULL%-amd64.exe (senza scaricare nulla).
goto install_esegui

:install_scarica
set "_SETUP_URL=https://www.python.org/ftp/python/%_PY_FULL%/python-%_PY_FULL%-amd64.exe"
set "_SETUP_EXE=%TEMP%\sync-video-python-setup.exe"
set "_SETUP_SCARICATO="
echo winget non disponibile o fallito: scarico Python %_PY_VERSION% da python.org...
rem --retry/--max-time: su una rete lenta il download non deve finire troncato
rem (un installer a meta' non si puo' verificare e non va eseguito).
where curl >NUL 2>&1 && curl -L --fail --retry 3 --max-time 300 -o "%_SETUP_EXE%" "%_SETUP_URL%" >NUL 2>&1 && set "_SETUP_SCARICATO=1"
if "%_SETUP_SCARICATO%"=="1" goto install_esegui
set "SYNC_SETUP_EXE=%_SETUP_EXE%"
where powershell >NUL 2>&1 && powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%_SETUP_URL%' -OutFile \"$env:SYNC_SETUP_EXE\" -TimeoutSec 300" >NUL 2>&1 && set "_SETUP_SCARICATO=1"
set "SYNC_SETUP_EXE="
if "%_SETUP_SCARICATO%"=="" goto install_fallito_scaricamento

:install_esegui
rem QUALSIASI installer (locale o scaricato) passa da qui: nessun eseguibile
rem viene lanciato prima della verifica della firma Authenticode.
where powershell >NUL 2>&1
if errorlevel 1 goto install_fallito_verifica
rem Il percorso passa da una variabile d'ambiente: apostrofi o spazi nel nome
rem utente non rompono il comando PowerShell.
set "SYNC_SETUP_EXE=%_SETUP_EXE%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$f = Get-AuthenticodeSignature -LiteralPath $env:SYNC_SETUP_EXE; if (($f.Status -ne 'Valid') -or (-not $f.SignerCertificate) -or ($f.SignerCertificate.Subject -notlike '*Python Software Foundation*')) { exit 1 }" >NUL 2>&1
if errorlevel 1 goto install_fallito_firma
set "SYNC_SETUP_EXE="
echo Firma Authenticode verificata (Python Software Foundation).
echo Installazione di Python %_PY_VERSION% in corso...
rem TargetDir esplicita nella cartella standard per-utente (e' dove guarda
rem anche il passo 5 qui sotto): niente sorprese sui percorsi.
"%_SETUP_EXE%" /quiet InstallAllUsers=0 TargetDir="%LOCALAPPDATA%\Programs\Python\Python%_PY_VERSION:.=%" PrependPath=1 >NUL 2>&1
if errorlevel 1 goto install_fallito
if not "%_SETUP_SCARICATO%"=="" del "%_SETUP_EXE%" >NUL 2>&1
goto dopo_install_python

:install_fallito_scaricamento
del "%_SETUP_EXE%" >NUL 2>&1
goto install_fallito

:dopo_install_python

rem L'installer aggiunge Python al PATH dell'utente, ma questa sessione
rem cmd.exe eredita gia' il PATH vecchio: va riletto dal registro.
call :ricarica_path
call :cerca_python
if errorlevel 1 goto install_fallito
rem Verifica sui risultati: l'interprete trovato deve essere la versione
rem richiesta. Un installer diverso (vecchio file nella cartella, sbagliato
rem su ARM) altrimenti passerebbe inosservato fino al primo pip install.
set "_PY_VER_INSTALL="
for /f "delims=" %%V in ('%PY_CMD% -c "import sys;print('%%d.%%d' %% sys.version_info[:2])" 2^>NUL') do set "_PY_VER_INSTALL=%%V"
if /i not "%_PY_VER_INSTALL%"=="%_PY_VERSION%" goto versione_python_sbagliata
echo.
echo Python %_PY_VERSION% installato e pronto.
goto pulisci_e_esci

:install_fallito_firma
echo.
echo [ERRORE] L'installer non ha una firma Authenticode valida
echo (Python Software Foundation): non lo eseguo, perche' puo' essere
echo corrotto o contraffatto. Riprova il download o scaricalo da python.org.
goto install_fallito

:install_fallito_verifica
echo.
echo [ERRORE] PowerShell non e' disponibile: non posso verificare la firma
echo dell'installer e quindi non lo eseguo. Installa PowerShell oppure
echo installa Python a mano da https://www.python.org/downloads/ (vedi README).
goto install_fallito

:versione_python_sbagliata
echo.
echo [ERRORE] Dopo l'installazione e' stato trovato Python %_PY_VER_INSTALL%,
echo ma serve Python %_PY_VERSION%. Controlla gli installer nella cartella
echo del programma (devono chiamarsi python-%_PY_FULL%-amd64.exe) e rilancia.
goto pulisci_e_esci_1

:install_fallito
echo.
echo [ERRORE] Installazione di Python non riuscita (ne' winget ne' download diretto).
echo Se il PC non ha rete: da un altro PC scarica
echo   https://www.python.org/ftp/python/%_PY_FULL%/python-%_PY_FULL%-amd64.exe
echo metti il file nella cartella del programma e rilancia: lo usa senza scaricare.
if /i not "%_ARCH%"=="ARM64" goto nessun_python
echo.
echo Su questo PC ARM serve l'installer Windows a 64 bit x86-64, NON quello ARM64:
echo da https://www.python.org/downloads/ scegli "Windows installer (64-bit)".
echo Poi rilancia questo programma.

:nessun_python
echo.
echo +--------------------------------------+
echo    Serve Python per continuare
echo +--------------------------------------+
echo.
call :mostra_interprete_trovato
rem Finestra garantita: tenere allineata a hardware.PYTHON_MIN/MAX.
echo Installa Python 3.13 (o 3.11/3.12) da https://python.org
echo e spunta "Add Python to PATH" durante l'installazione.
echo Poi rilancia questo programma.
if /i "%_ARCH%"=="ARM64" (
    echo.
    echo Su questo PC ARM installa la versione x86-64 a 64 bit,
    echo NON quella ARM64: i pacchetti non hanno versioni per ARM nativo.
)
echo.
echo Per decidere tu come installarlo: imposta
echo SYNC_VIDEO_NO_PYTHON_INSTALL=1 prima di rilanciare.
goto pulisci_e_esci_1

rem Uscita pulita: le variabili di lavoro non restano nel chiamante, che
rem potrebbe usarle per errore come se fossero sue.
:pulisci_e_esci
set "_ARCH="
set "_PY_VERSION="
set "_PY_ORDINE="
set "_PY_PKG="
set "_PY_FULL="
set "_SONDA="
set "SYNC_VIDEO_SRC="
rem SYNC_VIDEO_ARCH NON si cancella: e' un contratto pubblico per i chiamanti
rem (crea_venv.bat lo legge dopo `call` per decidere se saltare faster_whisper
rem su ARM64, dove il Python scelto e' quello x64 emulato che riporta AMD64).
set "_WINGET_ARCH="
set "_SETUP_URL="
set "_SETUP_EXE="
set "_SETUP_SCARICATO="
set "SYNC_SETUP_EXE="
set "_PY_VER_INSTALL="
exit /b 0

:pulisci_e_esci_1
set "_ARCH="
set "_PY_VERSION="
set "_PY_ORDINE="
set "_PY_PKG="
set "_PY_FULL="
set "_SONDA="
set "SYNC_VIDEO_SRC="
rem SYNC_VIDEO_ARCH NON si cancella: e' un contratto pubblico per i chiamanti
rem (crea_venv.bat lo legge dopo `call` per decidere se saltare faster_whisper
rem su ARM64, dove il Python scelto e' quello x64 emulato che riporta AMD64).
set "_WINGET_ARCH="
set "_SETUP_URL="
set "_SETUP_EXE="
set "_SETUP_SCARICATO="
set "SYNC_SETUP_EXE="
set "_PY_VER_INSTALL="
exit /b 1


rem ============================================================
rem cerca_python: imposta PY_CMD se trova un Python usabile
rem ============================================================
:cerca_python
set "PY_CMD="

rem La sonda decide se un interprete e' usabile: versione nella finestra
rem garantita E architettura giusta su ARM64. La finestra si legge da
rem hardware.py (unica fonte, stessa di bootstrap e verifica_pc): se src/
rem manca, la sonda fallisce e l'interprete si scarta.
rem Senza punti esclamativi (i chiamanti usano l'espansione ritardata) e
rem senza % (dentro un for andrebbero raddoppiati).
rem _SONDA e' gia' impostata all'inizio con il percorso via SYNC_VIDEO_SRC.

rem 1) Preferisce un Python che abbia gia' fastembed installato: risparmia
rem    di ricaricare qualche centinaio di MB solo perche' sul PC c'era
rem    gia' una versione pronta. L'ordine e' quello giusto per questa
rem    architettura (_PY_ORDINE). '&&' e 'goto' invece di 'if errorlevel'
rem    dentro il for: usabili anche senza espansione ritardata, e il goto
rem    esce dal ciclo al primo successo.
for %%V in (%_PY_ORDINE%) do (
    py -%%V -c "import fastembed;%_SONDA%" >NUL 2>&1 && (
        set "PY_CMD=py -%%V"
        goto scelto
    )
)

rem 2) Poi qualsiasi versione installata, nello stesso ordine: al primo
rem    avvio i pacchetti non ci sono ancora, li mettera' il bootstrap.
for %%V in (%_PY_ORDINE%) do (
    py -%%V -c "%_SONDA%" >NUL 2>&1 && (
        set "PY_CMD=py -%%V"
        goto scelto
    )
)

rem 3) Il launcher generico. Anche qui vale il filtro ARM64: un 'py' che
rem    punta al solo Python ARM64 nativo va saltato come sopra.
set "PY_CMD="
where py >NUL 2>&1 && set "PY_CMD=py"
if "%PY_CMD%"=="" goto passo_python_path
%PY_CMD% -c "%_SONDA%" >NUL 2>&1 && goto scelto
set "PY_CMD="
:passo_python_path

rem 4) python nel PATH.
where python >NUL 2>&1 && set "PY_CMD=python"
if "%PY_CMD%"=="" goto passo_percorsi_noti
%PY_CMD% -c "%_SONDA%" >NUL 2>&1 && goto scelto
set "PY_CMD="
:passo_percorsi_noti

rem 5) Percorso noto dell'installer. Serve SOPRATTUTTO appena dopo winget:
rem    la sessione cmd corrente ha ancora il PATH di prima dell'installazione,
rem    quindi 'where python' non vede ancora nulla. E' il modo piu' affidabile
rem    per arrivare all'interprete appena installato. Vince la versione piu'
rem    alta come prima, ma solo se passa la sonda (i 'goto scelto' diretti
rem    dopo ogni riga la scavalcavano). Piatto con goto, senza blocchi.
set "PY_CMD="
rem La 3.14 non si cerca: la sonda accetta solo 3.11 - 3.13 (hardware.py),
rem quindi verrebbe scartata comunque. Lo stesso per il 3.10, fuori finestra
rem (fine supporto 2026-10-01). Si comincia dalla 3.13.
:pp313
if not exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" goto pp312
"%LOCALAPPDATA%\Programs\Python\Python313\python.exe" -c "%_SONDA%" >NUL 2>&1 && set "PY_CMD="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"" && goto scelto
:pp312
if not exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto pp311
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -c "%_SONDA%" >NUL 2>&1 && set "PY_CMD="%LOCALAPPDATA%\Programs\Python\Python312\python.exe"" && goto scelto
:pp311
if not exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" goto nessun_interprete
"%LOCALAPPDATA%\Programs\Python\Python311\python.exe" -c "%_SONDA%" >NUL 2>&1 && set "PY_CMD="%LOCALAPPDATA%\Programs\Python\Python311\python.exe"" && goto scelto
:nessun_interprete
exit /b 1

:scelto
rem Verifica finale: PY_CMD deve davvero girare, non solo esistere.
%PY_CMD% -c "import sys" >NUL 2>&1
if errorlevel 1 (
    set "PY_CMD="
    exit /b 1
)
exit /b 0


rem ============================================================
rem ricarica_path: rilegge il PATH utente e macchina dal registro
rem ============================================================
rem Serve solo dopo l'installazione di Python: il cmd.exe corrente ha gia'
rem memorizzato il PATH di quando e' partito, quindi le variabili nuove
rem dell'installer non sono visibili fino alla sessione successiva.
rem Non si puo' usare setlocal perche' il PATH modificato deve tornare al
rem chiamante.
:ricarica_path
set "_PATH_UTENTE="
set "_PATH_MACCHINA="
for /f "tokens=2,*" %%A in ('reg query "HKCU\Environment" /v Path 2^>NUL ^| find /i "Path"') do set "_PATH_UTENTE=%%B"
for /f "tokens=2,*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>NUL ^| find /i "Path"') do set "_PATH_MACCHINA=%%B"
if not "%_PATH_UTENTE%%_PATH_MACCHINA%"=="" set "PATH=%_PATH_UTENTE%;%_PATH_MACCHINA%;%PATH%"
set "_PATH_UTENTE="
set "_PATH_MACCHINA="
exit /b 0


rem ============================================================
rem mostra_interprete_trovato: dice quale Python c'e' (se c'e')
rem ============================================================
rem A chi ha gia' il 3.14 "installa Python" senza questa riga suona come una
rem presa in giro. Chiamata fuori dai blocchi: 'call' qui e' sicuro.
rem La versione si chiede al launcher generico, che e' quello che resta
rem quando le versioni giuste non ci sono.
:mostra_interprete_trovato
set "_TROVATO="
where py >NUL 2>&1 || exit /b 0
rem Nel file batch ogni % letterale va raddoppiato (%%d): con %d singolo
rem cmd mangia il carattere e a Python arriva una sintassi rotta (silenziosa
rem per via del 2^>NUL, quindi cattura vuota e riga sparita).
for /f "delims=" %%T in ('py -c "import sys;print('%%d.%%d' %% sys.version_info[:2])" 2^>NUL') do set "_TROVATO=%%T"
if "%_TROVATO%"=="" exit /b 0
echo C'e' gia' Python %_TROVATO%, che non va bene: serve 3.11 - 3.13.
echo.
set "_TROVATO="
exit /b 0