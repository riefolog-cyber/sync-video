## 🖥️ Setup su un altro PC

**Su Windows, se hai scaricato lo ZIP: non devi installare niente a mano.**
Prendi lo ZIP dalla pagina Releases (ogni pacchetto ha data e versione:
niente piu' "quale copia hai?"). Metti `presentazione.pdf` e `podcast.m4a`
nella cartella e fai doppio clic su `genera_video.bat`: il programma installa
Python 3.13 su x86-64 (3.11 su ARM64, via winget), Tesseract,
ffmpeg e i modelli, e poi genera il video. Vedi
[Primo avvio automatico](#primo-avvio-automatico).

Git serve solo se vuoi clonare il repository; dallo ZIP non ti serve.

1. **Installa Python 3.13** (3.11 su ARM64) da [python.org](https://python.org) — spunta **"Add Python to PATH"**. La finestra supportata è 3.11–3.13 (il 3.10 è fuori supporto dal 2026-10-01; il 3.14 è bloccato da `moviepy`/`fastembed` sul tetto di `pillow`). *(Solo se non usi l'avvio automatico, o se `winget` non è disponibile.)*
2. **Installa Git** da [git-scm.com](https://git-scm.com) (se non presente, e solo se vuoi clonare).
3. **Clona il repository**:
   ```bash
   git clone https://github.com/riefolog-cyber/sync-video.git
   cd sync-video
   ```
4. **Aggiungi i tuoi file**: `presentazione.pdf` e `podcast.m4a` nella stessa cartella.
5. **Lancia `genera_video.bat`** — tutto il resto è automatico. A fine run il
   programma controlla da solo il video prodotto (un fotogramma a metà di ogni
   slide), **corregge da sé** i confini che non tornano e rigenera il video, poi
   stampa un riepilogo in parole semplici: quante slide, quanto durano, cosa è
   stato corretto e cosa conviene controllare a mano.

### Cosa viene adattato al tuo PC

Al primo avvio il programma guarda l'hardware e sceglie da sé. Non devi
configurare nulla: se vuoi sapere cosa ha deciso, la riga del riepilogo a fine
run lo dice.

| Cosa | Come viene scelto |
|---|---|
| Motore di trascrizione | GPU NVIDIA → CUDA (float16); iGPU Intel → OpenVINO su GPU; altrimenti CPU (int8) |
| **Encoding del video** | NVENC / QSV / AMF / VideoToolbox se la GPU li supporta, altrimenti `libx264` su CPU |
| Thread whisper | core **fisici**, senza tetto rigido |
| Thread embedding / video | `min(12, core fisici)` — il tetto serve a non saturare la banda memoria |
| Thread OCR | `min(6, core fisici)` — è I/O + CPU |
| Batch embedding | `16` sotto 6 GB di RAM, `32` sotto 12 GB, `64` oltre |
| Batch whisper | `4` sotto 6 GB di RAM, `8` oltre |

**Cosa NON si adatta, e perché.** I *modelli* restano quelli di default
(`whisper small`, `multilingual-e5-large`) su ogni macchina. Il batch si
riduce, ma i pesi no: e5-large tiene ~4,3 GB in memoria e `small` altri
~500 MB, ovunque. Su un PC con poca RAM il programma **avvisa** all'avvio e
dice cosa mettere in `.env` per alleggerire — non abbassa il modello di
nascosto, perché un risultato peggiore che nessuno ha scelto è peggio di un
avviso, e i confronti con la baseline del progetto (che usa `small`)
perderebbero significato.

**Nessuna di queste scelte può far fallire la run.** Se l'encoder accelerato
non funziona (driver vecchio, device non supportato) il video viene rifatto
automaticamente su `libx264`; se il modello di trascrizione non parte sul
device richiesto si ripiega su CPU. Un video lento è sempre meglio di nessun
video.

Le variabili d'ambiente hanno sempre precedenza sul rilevamento automatico
(`WHISPER_THREADS`, `EMBED_THREADS`, `VIDEO_THREADS`, `OCR_WORKERS`,
`EMBED_BATCH`, `WHISPER_BATCH`, `VIDEO_ENCODER`): vedi
[comandi.md](comandi.md).

> **Le GPU su Linux.** Il rilevamento usa `lspci`, ma `lspci` sta nel
> pacchetto `pciutils` che non è installato di default su molte distro. Se
> manca si prova `nvidia-smi` e poi il sysfs (`/sys/class/drm/`): senza questi
> ripieghi una macchina con GPU NVIDIA restava sulla CPU senza dirlo. Se
> sospetti che il rilevamento abbia mancato la tua GPU, verifica con
> `--force-setup`.

### Primo avvio automatico

Scaricato lo ZIP del repository e fatto doppio clic su `genera_video.bat`, su
Windows **non devi installare niente a mano**. Il programma, in ordine:

1. **Python adatto** — se non c'è nessun Python utilizzabile sul PC (manca
   del tutto, è troppo vecchio/nuovo per la finestra 3.11–3.13, o su ARM è
   solo quello ARM64 nativo), lo procura da solo, in ordine: `winget`,
   se manca o fallisce download diretto da python.org con installazione
   silenziosa per-utente (niente admin), se c'è già l'installer nella cartella
   lo usa senza scaricare (chiavetta USB, PC offline con file portato a mano).
   Circa 25 MB, una volta sola. È l'unica cosa che non può fare il bootstrap
   interno, perché il bootstrap gira *dentro* Python: a installarlo è il `.bat`,
   che gira in `cmd.exe`. Resta manuale solo senza rete né file locale
   (disco pieno, policy che vietano gli eseguibili, opt-out esplicito).

   La **versione dipende dall'architettura** di quel PC:

   | Architettura | Versione | Perché |
   |---|---|---|
   | x86-64 (Intel, AMD) | **3.13** | È l'ultima della finestra supportata ed è in matrice CI (verde fino alla 3.13). Le wheel ci sono tutte per il set attuale, `audioop-lts` compreso; il 3.12 resta come ripiego se c'è già |
   | ARM64 (Snapdragon, ecc.) | **3.11** | È la versione collaudata su Windows ARM, con **Python x86-64 emulato**. Restare sull'x86-64 emulato serve ancora: `py-rust-stemmers` (dipendenza di `fastembed`) non pubblica wheel `win_arm64`, quindi con un Python ARM64 nativo `pip` proverebbe a compilarlo e morirebbe senza toolchain Rust. `faster-whisper`/`av` sono esclusi dai marcatori di `requirements.txt` sulle macchine ARM. Attenzione all'installer: serve **"Windows installer (64-bit)" x86-64**, NON quello ARM64 |

    L'architettura è letta da `%PROCESSOR_ARCHITEW6432%` quando disponibile,
    perché su Windows ARM un `cmd.exe` x64 emulato si dichiara `AMD64`: leggere
    quella variabile da sola installerebbe il pacchetto sbagliato.

    Su macchina ARM64 gli interpreti ARM64 nativi vengono scartati in
    automatico (vale solo quello x86-64 emulato), e anche l'eventuale
    installazione via `winget` chiede l'architettura x64.

   Se sul PC c'è già un Python con i pacchetti del progetto, viene usato
   quello e non si installa niente.
2. **Tesseract OCR** e **ffmpeg** — con `winget` / `apt-get` / `brew`, se mancano.
3. **I modelli** (~2,1 GB di embedding + ~460 MB di Whisper; 6,4 GB è il
   caso peggiore storico usato dal controllo spazio), annunciati prima di
   essere scaricati.
4. **I pacchetti pip** del progetto, installati nell'interprete usato dal
   programma.

> **La `.venv` NON viene creata al primo avvio.** I `.bat` (compreso
> `genera_video.bat`) scelgono l'interprete con `strumenti\_python.bat`: se esiste già una
> `.venv` la usano, altrimenti usano il Python di sistema. La venv è un passo
> **facoltativo e separato**, da fare a mano con `strumenti\crea_venv.bat` quando vuoi
> isolare i pacchetti dagli altri programmi del PC (vedi
> [Ambiente dedicato](../README.md#-ambiente-dedicato-consigliato)). Se non la
> crei, i pacchetti vanno nel Python globale: la pipeline funziona lo stesso, ma
> un `pip install` fatto per un altro progetto può cambiare una versione e
> impedire l'avvio (il rimedio è `python -m pip check`, vedi
> [troubleshooting](troubleshooting.md)).

Riepilogo: **Tesseract, ffmpeg, i modelli, i pacchetti, l'encoder video e i
thread** si adattano da soli. Python richiede winget (cioè Windows 10
1809/Windows 11) e può essere saltato.

Per **non** farlo installare e decidere tu:

```powershell
$env:SYNC_VIDEO_NO_PYTHON_INSTALL=1
.\genera_video.bat
```

Se winget non è disponibile (Linux, macOS, Windows 10 precedente, macchine
gestite) il programma lo dice esplicitamente e indica la pagina di
installazione: **non** fallisce con un errore incomprensibile.

> **Il progetto è solo Windows.** Su macOS e Linux non è supportato, e su Mac
> con chip Apple manca proprio il motore di trascrizione. Vedi l'avviso in
> cima al [README](../README.md).

### Cosa viene installato automaticamente al primo avvio

| Componente | Dimensione | Metodo |
|---|---|---|
| Pacchetti pip (14 su x86-64 con Python 3.13, che include `audioop-lts`; 13 con la 3.11/3.12) | ~250 MB | `pip install` |
| Tesseract OCR | ~40 MB | `winget` / `apt-get` / `brew` |
| ffmpeg | ~80 MB | `winget` / `apt-get` / `brew` |
| Modello embedding e5-large | **~2.1 GB** di disco | fastembed (download automatico) |
| Modello Whisper `small` (CPU) | ~460 MB | faster-whisper (download automatico) |
| Modello Whisper OpenVINO | ~75 MB (`tiny`) / ~470 MB (`small`) | `--openvino-download` (facoltativo) |
| Lingua Tesseract ITA | ~1,1 MB, **scaricata al primo avvio** | download automatico in `tessdata/` (cartella gitignored) |

> **Le dimensioni sono misurate, non stimate.** I valori sopra sono i byte
> reali occupati dopo una run completa con le versioni pinnate in
> `requirements.txt` (`fastembed==0.5.1`): la copia
> `models--qdrant--multilingual-e5-large-onnx` dentro
> `.cache/embedding_model/` pesa 2,10 GB, e il Whisper `small` nella cache
> HuggingFace 464 MB.
>
> Il 6,4 GB riportato dalle versioni precedenti di questa pagina è il
> **caso peggiore storico**: due copie del modello (2,1 + 4,3 GB). Con le
> versioni pinnate di oggi (`fastembed==0.5.1`) quella scomposizione **non si
> riproduce**: sulla macchina in cui è stata rimisurata c'è una sola copia,
> da 2,10 GB. Non è chiaro se dipenda da una versione diversa di fastembed o
> da una misura fatta su una macchina che aveva scaricato di più.
>
> Finché la cosa non è chiara, **il controllo dello spazio nel programma
> continua a usare 6,4 GB**, che è il caso peggiore: sbagliare in eccesso
> dà un avviso inutile, sbagliare in difetto fa fallire il download a metà
> con un errore che non spiega la causa.
>
> **Il modello Whisper CPU è nella cache HuggingFace**: di default in
> `~/.cache/huggingface`, ma se questa cartella non è scrivibile (profilo di
> rete, ACL, processo a bassa integrità) finisce in `.cache/huggingface/` del
> progetto. Con `HF_HOME` / `HF_HUB_CACHE` personalizzati va cercato lì. La
> copia OpenVINO è **facoltativa** e non viene scaricata dal percorso di default.
>
> **Se lo spazio non basta, il download non parte.** Un download interrotto
> a metà riempie il disco e lascia la cache dei modelli corrotta: il PC resta
> a metà sistemato e l'errore successivo non dice nulla della causa. Quindi
> il programma controlla lo spazio su **due dischi** (la cache dei modelli sta
> nella cartella del progetto, quella di Whisper nella home o in
> `.cache/huggingface/` se la home non è scrivibile) e, se non basta,
> **ferma** dicendo cosa liberare. Su **ARM nativo** il modello Whisper non è
> installabile: resta un solo disco di controllo e un solo download (~2,1 GB). Se lo spazio si libera da solo durante il
> download, si rilancia con `--ignora-spazio` e si torna al comportamento di
> prima: avviso e si prosegue.
>
> ### Prima di iniziare: `strumenti\verifica_pc.bat`
>
> Se non capisci perché il programma non parte, o vuoi sapere se un PC è adatto
> **prima** di scaricare 2,6 GB, lancia `strumenti\verifica_pc.bat`. Risponde a una domanda
> sola — «su questo computer Sync Video riuscirà a fare un video?» — riga per
> riga, e dice cosa fare quando la risposta è no.
>
> Non installa nulla (nemmeno Python: imposta `SYNC_VIDEO_NO_PYTHON_INSTALL=1`
> prima di chiamare l'helper) e non modifica nulla, quindi si può lanciare
> anche su un PC che non ha ancora ricevuto i file. Esce con codice 1 se manca
> qualcosa di essenziale.
>
> Diverso da `strumenti\controlli.bat`, che è lo strumento di chi sviluppa il codice e a
> un collega non dice nulla.

> ### Se metti un .pptx senza convertitori
>
> Non basta LibreOffice: il programma cerca, in ordine, **LibreOffice →
> GenOffice → PowerPoint → ONLYOFFICE**. Se nessuno è installato, **si
> ferma** invece di convertire lo stesso.
>
> Il motivo è che la ricostruzione di riserva mette nelle slide solo il testo
> e la prima immagine: niente layout, colori, sfondi. L'OCR ne ricava molto
> meno, la sincronizzazione peggiora, e il video esce identico a prima: un
> risultato peggiore che nessuno segnala. Il progetto per questo non mette
> `python-pptx` fra le dipendenze, e qui la scelta arriva fino in fondo.
>
> Il programma dice cosa fare: salvare il `.pptx` come PDF (PowerPoint,
> LibreOffice, Google Slides e ONLYOFFICE lo fanno tutti), oppure installare
> LibreOffice con `winget install TheDocumentFoundation.LibreOffice`.
>
> Se il tuo file è davvero solo testo e ti va bene così,
> `--fallback-senza-grafica` apre la strada e avvisa che il risultato è
> meno affidabile.
>
> ### Se la trascrizione muore in silenzio sulla GPU
>
> Sintomo: il log si ferma dopo `2. Trascrizione con OpenVINO GenAI...` senza
> traceback, e il programma finisce senza video. Il processo è morto dentro il
> codice nativo della scheda Intel (driver o memoria condivisa esaurita: la
> iGPU usa la stessa RAM del sistema) — non è un errore del programma, e per
> questo non c'è messaggio.
>
> Il programma si salva da solo in due modi, solo con scelta `auto` (un
> `--transcriber openvino` esplicito non si discute): se la RAM libera non
> basta a caricare il modello va diretto su CPU dicendolo; se un tentativo GPU
> precedente sullo stesso audio non è mai finito (file-segnale
> `.cache/openvino_attempt.json`), la run dopo parte su CPU. Prima prova
> comunque a chiudere tutto (browser per primo) e rilanciare; scorciatoia
> immediata: `genera_video.bat --transcriber whisper`.
>
> ### Se la GPU NVIDIA c'è ma mancano le librerie CUDA
>
> Sintomo: `Library cublas64_12.dll is not found or cannot be loaded` a metà
> trascrizione. La GPU e il driver funzionano; mancano cuBLAS e cuDNN, che il
> driver NVIDIA non installa. Doppio clic su `strumenti\installa_cuda.bat`: installa le
> due librerie nel Python usato dal programma, aggiunge le cartelle al PATH
> dell'utente e verifica che Windows le carichi. Poi chiudi e riapri
> `genera_video.bat`.
>
> Il programma, se le trova mancanti, ripiega da solo su CPU avvisando: il
> video esce lo stesso, più lento.
>
> ### Se lanci senza i file del video
>
> È il caso normale alla prima esecuzione: scarichi lo ZIP, avvii, e non hai
> ancora la presentazione né l'audio. **Non è un errore**: il programma
> installa tutto quello che serve, scarica i modelli, e poi si ferma con un
> avviso che dice **quale** dei due manca, cosa vede nella cartella e cosa
> mettere (esempio con entrambi assenti):
>
> ```
> ========================================================================
>    Sync Video è pronto: dipendenze, Tesseract, ffmpeg e modelli sono
>    già installati e scaricati. NON è stato prodotto alcun video.
>
>    Manca il tuo materiale (entrambi i file). Nella cartella
>      <cartella del progetto>
>    servono:
>      - la presentazione:  presentazione.pptx  (o .pdf, o .ppt)
>      - l'audio del podcast: podcast.m4a (o .mp3 / .wav / .ogg / .flac)
>    Nella cartella vedo:
>      - "genera_video.bat"
>      - ...
>
>    Poi rilancia genera_video.bat: non scaricherà più nulla.
> ========================================================================
> ```
>
> Se manca un file solo, lo dice (`Manca la presentazione...` oppure
> `Manca l'audio...`) e conferma l'altro (`Presentazione trovata: ...`).
> Se il materiale è finito in una sottocartella (il classico ZIP con doppia
> cartella), lo segnala (`Ma in queste sottocartelle c'è del materiale...`)
> invece di far cercare a mano.
>
> La presentazione vale anche con nome non standard (`presentazione (1).pptx`
> da doppio download, nome personalizzato): il programma la usa lo stesso e
> avvisa con `[Nome file]`. Vale la stessa tolleranza già usata per l'audio
> (qualsiasi nome, il più recente).
>
> Il secondo avvio non scarica più niente e parte subito. Se invece indichi un
> percorso esplicito che non esiste (`--pdf slide.pptx`), l'errore resta un
> errore: un refuso non deve diventare 3 GB di download.
>
> Al primo avvio il programma **annuncia questi download prima di farli**,
> perché un download da qualche gigabyte in silenzio è indistinguibile da un
> blocco. Se i modelli sono già in cache non stampa nulla.

> **La trascrizione è il collo di bottiglia** (≈85% del tempo su un podcast
> reale). I due acceleratori sono attivi **di default** e non richiedono setup:
>
> 1. **Decoding a batch** (`--whisper-batch 8`): stesso modello, stessi pesi,
>    stessa decodifica, solo più segmenti elaborati insieme.
> 2. **Beam size 1** (`--whisper-beam 1`): decodifica greedy.
>
> Misurato su podcast reale (17m38s, Snapdragon X Elite, small int8, 8 thread):
>
> | configurazione | tempo |
> |---|---|
> | beam 5 sequenziale | 91.5 s (su 240 s di audio) |
> | beam 1 sequenziale | 74.6 s |
> | **beam 1 + batch 8 (default)** | **40.1 s** |
>
> Sull'audio intero: 2m59s invece di ~6m40s stimati, cioè **~2.3× più veloce**.
> **Precisione:** confrontando le 10 ancore `slide N` con quelle prodotte da
> beam 5, lo scarto medio è 0.050s e il massimo **0.150s** — 20 volte sotto la
> durata minima di una slide (3s), nessuna ancora persa o aggiunta. Le ancore
> sono ciò che vincola la timeline, quindi la sincronizzazione non cambia.
> Se serve il testo più accurato possibile: `--whisper-beam 5` (il batch resta
> attivo, nessuna perdita); per disattivare il batch: `--whisper-batch 0`.
>
> **La scelta del beam è automatica.** Il beam è un parametro della
> *trascrizione*, ma le ancore `slide N` si conoscono solo *dopo* aver
> trascritto: la decisione non può essere presa in anticipo. Quindi la pipeline
> trascrive veloce (greedy) e poi corregge:
>
> - **timeline vincolata dalle ancore** (≥ metà delle slide annunciate): il testo
>   rifinisce confini già decisi, quindi la decodifica veloce resta. Nessun costo.
> - **timeline decisa dal contenuto** (nessuna ancora, o meno della metà delle
>   slide annunciate): il testo è l'unico segnale di sincronizzazione, quindi la
>   trascrizione viene rifatta a beam `5`.
>
> Il costo della seconda trascrizione si paga **una volta sola per audio**: la
> cache è per chiave, quindi la run successiva ritrova entrambe le trascrizioni
> (verificato: seconda run 0s). Con un deck ancorato non succede nulla di tutto
> questo. Disattivabile con `--no-auto-beam` (o `AUTO_BEAM=0`); si può forzare il
> percorso accurato con `AUTO_BEAM_PINNED_RATIO=1.1`. Con `--whisper-beam 2` o
> superiore la scelta automatica non interviene: hai già scelto l'accuratezza.
>
> **La scelta viene misurata, e poi seguita.** Poiché le due trascrizioni
> esistono entrambe, la pipeline ne confronta la qualità di allineamento sulle
> stesse slide e **senza ancore** (è il caso in cui il testo decide) e usa
> quella col segnale migliore:
>
> - l'accurata vince (di almeno `AUTO_BEAM_AB_MARGIN`, default `0`) → resta l'accurata;
> - vince la **veloce** → si usa la veloce: i minuti della decodifica accurata
>   non si pagano più, né per il testo né per il resto della pipeline;
> - l'accurata ha trovato **ancore** che la veloce non aveva → resta l'accurata
>   (le ancore sono riferimenti espliciti, più affidabili di un proxy di somiglianza);
> - confronto non calcolabile → resta l'accurata (scelta prudente).
>
> La misura costa ~25s per trascrizione (~50-70s in tutto su un podcast da 17
> minuti, solo nel percorso accurato), quindi viene **messa in cache** e riusata:
> rifarla a ogni run significherebbe due embedding completi per una decisione che
> non cambia. Sui dati reali del 13/09 vinceva la veloce (0.791 contro 0.770) e la
> pipeline usa la veloce: seconda run **40s in tutto**, senza re-embedding.
>
> **Quanto vale questa misura?** Verificata confrontando ~18 timeline candidate
> (corretta, spostata di 4s, invertita, mescolata, casuale) con la verità nota, su
> un deck derivato dall'audio e sul deck reale (probe temporaneo, non nel repo):
>
> - **differenze grandi → separazione netta.** Ordine invertito: 0.05 contro 0.68
>   della timeline corretta (accuratezza 0.00 contro 0.97). Il punteggio riconosce
>   senza ambiguità "slide sbagliata" e "ordine sbagliato".
> - **differenze piccole → non le distingue.** Spostando un confine di 8-20s il
>   punteggio può **salire** (0.530) mentre l'accuratezza **scende** (0.97 → 0.84):
>   il picco di somiglianza sta oltre il confine reale, perché lo speaker anticipa
>   l'argomento prima della transizione. Concordanza con la verità: 79.7%
>   (Spearman +0.743).
> - **la cosine grezza (vecchia misura) resta inutilizzabile:** varia tra 0.821 e
>   0.859 su *tutte* le candidate, giuste o sbagliate.
>
> Conseguenza pratica: uno scarto di ~0.02 fra due trascrizioni è **dentro la
> banda di rumore** del punteggio. La scelta fra le due resta legittima ma non è
> una "vittoria" dimostrata; per non ribaltare su rumore usare
> `AUTO_BEAM_AB_MARGIN=0.05`. Da sapere anche: il controllo frame **non può**
> rispondere a questa domanda — verifica che il video rispetti la timeline
> dichiarata (11/11 anche su una timeline arbitraria), non che la timeline sia
> quella giusta.
>
> Nota hardware: sullo **Snapdragon X Elite** 12 thread erano più lenti di 8
> (saturazione della banda memoria). Per questo il tetto di 12 vale solo per
> **embedding e video**, non per whisper: la trascrizione è l'unica fase che
> scala davvero con i core, quindi segue i core fisici senza tetto rigido.
>
> **L'embedding viene riusato, non ricalcolato.** La matrice slide↔blocchi è
> content-addressed (`.cache/embedding_cache/`, hash dei testi + identità del
> modello): stessi testi e stesso modello → stessi vettori, quindi le run
> ripetute sullo stesso podcast non ripagano l'embedding (misurato: 26s → 3s,
> run da 1m50s a 1m26s, timeline e 11/11 frame identici). Vale anche *dentro*
> la run: le slide embeddate per la verifica ancore e per il confronto fra
> trascrizioni sono le stesse della sincronizzazione, e il raffinamento dei
> confini le riusa. I file sono `.npz` (invisibili alla pulizia delle cache
> orfane, che guarda i `.json`) con potatura per **byte (300 MB)** e per
> **età (30 giorni)**, non per numero di file. Senza
> identità del modello la cache **non** viene usata: meglio ricalcolare che
> rischiare i vettori di un modello diverso.
>
> **La tabella tempi ora dice il vero.** Prima la riga `└ Embedding` mostrava il
> *caricamento del modello* (pochi secondi) e i ~25-30s di embedding veri non
> comparivano da nessuna parte — per questo lo spreco non era mai emerso. Ora
> `└ Embedding` è il calcolo dei vettori e `└ Modello` il caricamento, separati.
>
> **OpenVINO GenAI (solo iGPU Intel).** Su PC Intel con iGPU Iris Xe e senza
> GPU NVIDIA è un'alternativa più veloce di faster-whisper su CPU (~5 min per 28
> min di audio), con word timestamps identici. Non serve su macchine ARM/AMD,
> dove OpenVINO vede solo la CPU. Setup una tantum:
>
> ```bash
> pip install openvino openvino-genai
> python src/main.py --openvino-download   # scarica il modello OpenVINO IR
> python src/main.py                       # ora usa OpenVINO in automatico
> ```
>
> **Setup automatico al primo avvio.** Alla prima run `main.py` rileva
> l'hardware del PC (via `machine_setup.py`), sceglie il motore più adatto e
> installa/scarica tutto il necessario, senza intervento manuale:
>
> - GPU NVIDIA → faster-whisper su **CUDA** (float16)
> - iGPU Intel (Iris/UHD/Arc) → **OpenVINO GenAI** (installazione `openvino-genai`
>   + download modello IR inclusi automaticamente)
> - altrimenti → faster-whisper su CPU
>
> La scelta è ricalcolata a ogni run a partire dall'hardware rilevato e
> validata contro il runtime (vedi "Cambio di PC / hardware" qui sotto); i fatti
> hardware restano in `.cache/machine_setup.json` con l'impronta della macchina.
> Controlla con `--force-setup` (rileva di nuovo) o disabilita con
> `--no-auto-setup`.
>
> **Su un PC nuovo, scarica i modelli prima.** Al primo avvio i modelli (~2,6 GB
> senza l'OpenVINO IR facoltativo: embedding e5-large 2,1 GB, pesi Whisper;
> 6,4 GB resta il tetto storico del controllo spazio) vengono
> scaricati *dentro* la run reale, mescolati al lavoro: un timeout di rete tronca
> tutto a metà e il log non distingue "modello mancante" da "download fallito".
> Meglio tenerli separati:
>
> ```bash
> python src/main.py --prefetch-models   # scarica tutto e esce (~2,6 GB, una tantum)
> python src/main.py                     # ora la prima run non scarica nulla
> ```
>
> Ogni modello è indipendente: quello non installabile su quella CPU viene
> saltato con una nota, senza far fallire gli altri.
>
> Fallback automatico a faster-whisper se OpenVINO non è installato o il
> modello manca. Seleziona il motore con `--transcriber {auto,openvino,whisper}`
> e il device con `--openvino-device {GPU,CPU}`.
>
> L'avviso "faster-whisper su CPU è LENTO… usa OpenVINO" compare **solo** se
> su quel PC OpenVINO è realmente utilizzabile: iGPU Intel rilevata da
> `machine_setup.json`, oppure runtime installato che espone un device GPU.
> La sola CPU OpenVINO non conta (nessun guadagno di velocità): su macchine
> AMD/ARM (es. Snapdragon X) il suggerimento viene soppresso.
>
> **Controllo aggiornamenti.** `updates.py` verifica via PyPI se i pacchetti
> usati hanno versioni più recenti (risultato cachato per default 6h in
> `.cache/updates_check.json`) e, quando il controllo è attivo, chiede S/N per
> aggiornare automaticamente i pacchetti **non pinnati**; `--no-update` fa solo
> notificare, `--no-update-check` non controlla affatto.
>
> **Nel launcher consigliato il controllo è ATTIVO in sola NOTIFICA.**
> `genera_video.bat` lascia `CHECK_UPDATES=1` e passa `--no-update`: a ogni
> avvio dice se ci sono pacchetti aggiornabili e prosegue con il video,
> **senza prompt S/N**; la rete si interroga una volta ogni 6 ore (dopo è una
> lettura di cache, non una chiamata). Con `--check-updates` compare anche la
> domanda S/N (come `aggiornamenti.bat`); con `--no-check-updates` o
> `set CHECK_UPDATES=0` il controllo si salta del tutto. Dettagli in
> "Aggiornamento manuale dedicato" più sotto.
>
> Il report distingue tre motivi per cui una voce non è un'azione disponibile:
> è **pinnata** (scelta del progetto), è un salto di **major version** (da
> valutare a mano) oppure è **bloccata** dalle dipendenze già installate. PyPI
> dice cosa è pubblicato, non cosa sta in piedi in questo ambiente: `pillow 12`
> esiste, ma il pin di `fastembed` (`pillow<11`) e `moviepy` (`pillow<12`) la
> escludono, quindi `pip install -U pillow` non la installerebbe. Le voci
> bloccate si mostrano con 🚫 e il motivo, ma non entrano né nell'invito a
> `pip install -U` né nella domanda S/N: non c'è niente da installare.
>
> **Perché un pacchetto non si muove.** Quando il report dice "no" senza dire da
> cosa dipende il no, `--frozen-report` (o `aggiornamenti.bat --frozen-report`)
> spiega: per ogni pacchetto fermo elenca tutti i vincoli dei pacchetti installati
> (con ✅/🚫), il **tetto** raggiungibile in questo ambiente e, per ogni vincolo che
> esclude la candidata, fin dove si arriverebbe sciogliendolo **da solo** — gli
> altri restano, perché sciogliere un vincolo significa aggiornare il pacchetto che
> lo impone. Segnala anche quando il muro è a sua volta un pacchetto pinnato dal
> progetto. È un referto: legge PyPI, non installa nulla e non chiede conferme.
>
> **Pacchetti pinnati e test A/B.** Alcuni pacchetti sono bloccati a una
> versione specifica perché un upgrade cambierebbe il risultato validato.
> L'unico pin attuale è `fastembed==0.5.1` (le versioni successive passano da
> pooling CLS a mean pooling per e5-large, alterando gli embedding).
>
> Prima di aggiornare un pinnato, `check_fastembed_upgrade.py` esegue un
> **test A/B isolato**: raccoglie i testi reali del progetto (slide + blocchi
> trascrizione da `.cache`), calcola gli embedding con la versione installata
> e con la candidata (in una venv temporanea, senza toccare l'ambiente di
> lavoro), e confronta la coseno-similarità per vettore e la stabilità della
> **decisione di sync**. Il metro del verdetto è `decision_match`: la frazione
> di blocchi in cui coincidono le posizioni di partenza della timeline calcolata
> con la **DP monotona** di `semantic_sync` (z-score per slide, competizione
> softmax e allineamento monotono, esattamente come nella run vera). La soglia è
> **0.95** (`decision_match >= 0.95`, insieme al coseno medio). L'`argmax_match`
> stampato nel report accanto è solo il segnale grezzo per blocco (argmax dello
> z-score): non entra nel verdetto.
>
> - **EQUIVALENTE** → il pinnato viene incluso nell'aggiornamento automatico;
> - **DIVERGENTE** → resta pinnato e si aggiornano solo gli altri pacchetti.
>
> Il report è salvato in `CACHE_DIR/fastembed_ab.json` (`.cache/` di default,
> o `SYNC_VIDEO_CACHE_DIR` se impostato). Esegui manualmente con
> `python src/scripts/check_fastembed_upgrade.py`.
>
> **Aggiornamento manuale dedicato.** Per fare il check + aggiornamento dei
> pacchetti senza lanciare l'intera pipeline, usa lo script standalone
> `aggiornamenti.bat` (o `python src/aggiornamenti.py`): esegue bootstrap +
> controllo aggiornamenti con richiesta S/N, come all'avvio di `main.py`.
> `genera_video.bat` fa già il controllo a ogni avvio in sola notifica: per
> avere anche la domanda S/N aggiungi `--check-updates`, per saltarlo
> `--no-check-updates` (oppure `set CHECK_UPDATES=0`).
>
> Gli interruttori sono gli stessi di `main.py` e di `genera_video.bat`:
> `--no-update` (notifica senza installare), `--no-update-check` (non
> controllare PyPI), `--frozen-report` (referto dei pacchetti fermi),
> `--help` (elenca le opzioni, le stampa lo script Python),
> `--no-pause` (non fermarsi, per l'uso in automazione).

---

