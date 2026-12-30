## 🎮 Comandi

```bash
# Default (cerca presentazione.pdf + un audio .mp3/.m4a/.wav/.aac/.ogg/.flac nella cartella)
python src/main.py

# File personalizzati
python src/main.py --pdf slides.pdf --audio registrazione.mp3

# Anteprima timeline (niente video)
python src/main.py --preview

# Dry-run: genera timeline senza produrre video
python src/main.py --dry-run --debug

# Rivedi i confini dubbi dell'ultima run (non rifà la pipeline né il video, ma rigenera le anteprime e riscrive report e riepilogo)
python src/main.py --review

# Forza nuova analisi (ignora cache)
python src/main.py --no-cache

# Whisper con modello più piccolo (più veloce) o più grande (più preciso)
python src/main.py --whisper-model small
python src/main.py --whisper-model large-v3

# Trascrizione: forza OpenVINO (iGPU, più veloce) o solo faster-whisper
python src/main.py --transcriber openvino
python src/main.py --transcriber whisper

# Esegui i test (pipeline, chunking, integrazione)
python -m unittest discover -s src -p "test_*.py"
```

### Opzioni principali

| Opzione | Default | Descrizione |
|---|---|---|
| `--pdf` | `presentazione.pdf` | PDF o PPTX |
| `--audio` | auto | File audio: il primo trovato nella cartella fra .mp3, .m4a, .wav, .aac, .ogg, .flac |
| `--output` | `video_finale.mp4` | File video output |
| `--lezione` | — | Cartella per lezione in `lezioni/NOME`: copia gli input nella cartella (se mancano) e tiene lì video, riepilogo, sottotitoli, capitoli, slide e cache. I modelli ML restano nella cache condivisa del progetto; le trascrizioni già fatte per lo stesso audio e l'OCR delle stesse slide vengono riusati dalla cache del progetto. A fine run aggiorna `lezioni/index.html` |
| `--aggiorna-input` | — | Con `--lezione`, se il PDF o l'audio del progetto sono diversi dalla copia della lezione, sostituisce quella copia prima della run. Senza il flag la lezione usa la sua copia e avvisa della differenza |
| `--elenca-lezioni` | — | Elenca le cartelle in `lezioni/` con video, riepilogo e report, poi esce senza avviare la pipeline |
| `--pulisci-backup` | — | Rimuove i video `(precedente)` lasciati dalle run precedenti, poi esce |
| `lezioni/index.html` | — | Pagina statica (nessuno script, nessuna risorsa esterna, tema Quarzo chiaro/scuro dal sistema) con una scheda per lezione: data dell'ultima modifica, badge video/riepilogo/report e link a video e riepilogo. La aggiornano `--lezione` a fine run e `--tutte-le-lezioni` a fine blocco |
| `--tutte-le-lezioni` | — | Esegue la pipeline su tutte le cartelle di `lezioni/`, una dopo l'altra, ognuna nel proprio processo: una lezione che fallisce non ferma le altre. Alla fine stampa una tabella con esito, tempo e motivo e aggiorna `lezioni/index.html`; esce 0 se sono riuscite tutte, 1 se almeno una ha fallito. Non si combina con `--lezione`, con i comandi che escono subito (`--review`, `--elenca-lezioni`, `--clean-cache`, ...) né con i flag che indicano un file preciso (`--pdf`, `--audio`, `--output`, `--slides-dir`, `--timeline-override`, `--fix-slide`, `--log-file`, `--glossario`). Accetta gli altri flag della run (es. `--dry-run`, `--no-cache`, `--strict-sync`) e li passa a ogni lezione |
| `--ripresa` / `--resume` | — | Solo con `--tutte-le-lezioni`: salta le lezioni già pronte (video, riepilogo e ultimo stato `video_pronto`; una lezione vecchia senza `riepilogo.json` conta come pronta se video e riepilogo ci sono, mentre un `riepilogo.json` illeggibile viene rilanciato) e lancia solo le altre. Una lezione con video vecchio ma ultima run interrotta viene rilanciata. Non riguarda la trascrizione interrotta: per quella c'è `--no-ripresa` |
| `--flow` | auto-detect | `slide-audio` o `audio-slide`; se l'audio non annuncia nulla il flusso è **assunto** (`slide-audio`) e la timeline è stimata dal contenuto |
| `--dry-run` | — | Solo timeline, niente video |
| `--review` | — | Rilegge report e trascrizione dell'ultima run e ristampa i dubbi sui confini con le anteprime, dal video già esistente: nessuna pipeline, nessun download. Aggiorna anche `.cache/sync_report.json` e il riepilogo con i collegamenti alle anteprime create (e con i dubbi ricalcolati dai report vecchi). In un terminale interattivo chiede il nuovo secondo per ogni dubbio e lo salva in `timeline_override.json` (stesso meccanismo di `--fix-slide`; Invio lascia com'è) |
| `--preview` | — | Mostra timeline e esci |
| `--glossario` | auto (accanto al video, poi radice del progetto) | Nomi corretti e correzioni esplicite per la trascrizione, uno per riga (i `#` aprono un commento): un nome da solo (es. `Marcel Proust`) entra nel vocabolario e fa correggere le parole a una lettera di distanza; `sbagliato -> giusto` (anche più parole) è una correzione esplicita che vince su tutto. Senza il flag si usa `glossario.txt` accanto al video (cartella della lezione) e poi nella radice. Un percorso indicato ma **mancante o non valido ferma l'avvio** (codice 2); un `glossario.txt` trovato per caso e illeggibile viene segnalato e ignorato |
| `--timeline-override` | auto (accanto al video, poi radice del progetto) | Correzioni manuali dei confini, applicate dopo il calcolo e prima del rendering: `{"5": 252.0}` oppure `[{"slide": 5, "start": 252.0}]`. Senza il flag si usa `timeline_override.json` nella cartella del video, poi nella radice: se non c'è, nessuna correzione. Un percorso indicato ma **mancante viene segnalato**; una slide ripetuta o un override che rompe l'ordine o il minimo leggibile vengono **rifiutati** col motivo, invece di essere aggiustati |
| `--fix-slide` | — | Scrive una correzione nel file di override senza aprirlo a mano: `--fix-slide 5=252.0`, ripetibile (`--fix-slide 5=252.0 --fix-slide 9=431.25`). Le correzioni già nel file restano: è lo stesso file che si scriverebbe a mano. Prima di riscrivere salva il contenuto precedente in `.bak`. Da solo **non ferma la run**: la correzione si applica e il video viene generato. Per scrivere solo l'override e fermarsi prima del video aggiungi `--dry-run` |
| `--annulla-fix` | — | Annulla l'ultima correzione salvata in `timeline_override.json` (scritta da `--fix-slide` o da `--review`): ripristina il backup `.bak`, oppure rimuove il file se era stato creato da zero, poi esce |
| `--snap-pauses` | True | Sposta i confini **non ancorati** sulla pausa più vicina (entro 1.5 s) o, se il taglio cade dentro una parola, sul confine di parola. Le ancore pronunciate non si toccano, e nessuno spostamento può violare il minimo di durata. Attivo di default: sul materiale di prova ha portato **12 confini su 12** su una pausa, con spostamenti di 0,1–0,9 s |
| `--no-snap-pauses` | — | Lascia i confini stimati dove li mette il pavimento anti-flicker, anche se cadono a metà parola. Utile per confrontare una run con il riferimento |
| `--no-cache` | — | Ignora le cache **e** non riusa il video già renderizzato |
| `--debug` | — | Log dettagliato |
| `--transitions` | `0.0` | Dissolvenza tra slide (s) |
| `--lang` | `ita` | Lingua OCR |
| `--whisper-model` | `small` | tiny/base/small/medium/large, oppure `large-v3`/`turbo`, un repo HuggingFace o un percorso locale |
| `WHISPER_MODEL` (env) | `small` | Modello usato da `genera_video.bat` (es. `set WHISPER_MODEL=tiny` per la bozza veloce) |
| `VERIFY_VIDEO` (env) | `1` | Controllo del video finito attivato da `genera_video.bat` (pochi secondi): `set VERIFY_VIDEO=0` per disattivarlo |
| `SYNC_VIDEO_NO_PYTHON_INSTALL` (env) | — | Impostala a `1` per **non** far installare Python automaticamente con winget al primo avvio su Windows |
| `SYNC_VIDEO_NO_VENV` (env) | — | Impostala a `1` per usare il Python di sistema invece della cartella `.venv` del progetto |
| `SYNC_VIDEO_VERIFICA_IMPORT` (env) | — | Impostala a `1` per far **verificare l'import di ogni pacchetto a ogni avvio**. Normalmente il controllo gira solo quando il bootstrap ha appena installato/aggiornato qualcosa: su un ambiente fermo costa 1,39 s di import (fastembed, moviepy, av, onnxruntime…) e ripete ciò che il pin delle versioni ha già verificato. Serve a chi sospetta un ambiente rotto (o lavora sul PC di un altro) e vuole il messaggio lungo subito, invece di un traceback al primo uso |
| `SYNC_VIDEO_TELEMETRIA` (env) | — | Impostala a `1` per **lasciare attiva la telemetria di OpenVINO**. Per default il programma scrive il rifiuto nel file di consenso (`0`) la prima volta che sta per importare OpenVINO: l'import manda una richiesta a Google Analytics e costava 0,36 s all'avvio. Un consenso già dato dall'utente (`1`) non viene mai ribaltato |
| `--transcriber` | `auto` | `auto`/`openvino`/`whisper` (OpenVINO ~1.5x più veloce) |
| `--whisper-beam` | `1` | Beam size faster-whisper. `1` = decodifica greedy, default **misurato**: ~2.3× più veloce con le ancore `slide N` entro 0.15s da beam 5. Con `1` la pipeline **sceglie da sola**: decodifica veloce se le slide sono vincolate dalle ancore, altrimenti rifà la trascrizione a beam `5` (vedi sopra). `2`-`5` = scelta manuale, nessuna correzione automatica |
| `--no-auto-beam` | — | Disattiva la scelta automatica del beam: usa esattamente `--whisper-beam` (o `AUTO_BEAM=0`) |
| `AUTO_BEAM_PINNED_RATIO` (env) | `0.5` | Frazione di slide vincolate da ancore sotto la quale scatta la decodifica accurata (`1.1` = forza sempre il percorso accurato). `WHISPER_BEAM_ACCURATE` (env, default `5`) sceglie il beam di quella decodifica |
| `AUTO_BEAM_AB_MARGIN` (env) | `0.0` | Quanto deve vincere la decodifica **accurata** (in `avg_z`) per essere preferita alla veloce. `0.0` = basta non perdere. La **risoluzione misurata** del punteggio è ~`0.05-0.10` (vedi sotto): con `AUTO_BEAM_AB_MARGIN=0.05` la veloce subentra solo se il vantaggio è fuori dalla banda di rumore |
| `--whisper-batch` | `8` (`4` sotto i 6 GB di RAM) | Segmenti decodificati insieme (stesso modello e stessa decodifica: cambia solo il throughput). `0` = sequenziale. Ripiega da solo se il decoder a batch non è disponibile |
| `WHISPER_BEAM` / `WHISPER_BATCH` (env) | `1` / `8` | Override dei due parametri senza toccare la riga di comando |
| `EMBED_THREADS` (env) | `min(12, core fisici)` | Thread ONNX per gli embedding |
| `WHISPER_THREADS` (env) | core fisici, senza tetto | Thread per faster-whisper |
| `VIDEO_THREADS` (env) | `min(12, core fisici)` | Thread di encoding **solo con libx264**: con un encoder accelerato lavora la GPU |
| `OCR_WORKERS` (env) | `min(6, core fisici)` | Thread per la conversione delle pagine in OCR |
| `EMBED_BATCH` (env) | `16` / `32` / `64` per RAM <6 / <12 / ≥12 GB | Testi per volta nel modello di embedding |
| `--video-encoder` | `auto` | `auto` sceglie NVENC/QSV/AMF/VideoToolbox se la GPU li supporta, altrimenti `libx264` su CPU. Se l'encoder accelerato fallisce a runtime **ripiega automaticamente** su libx264 |

> **Si vede se la trascrizione arriva dalla cache, e perché no.** La chiave
> della trascrizione contiene l'hash del **contenuto** dell'audio e i parametri
> di decodifica (motore, modello, device, compute type, beam, batch): basta
> cambiarne uno — o riscaricare il podcast da NotebookLM, che produce byte
> diversi — per rifare la decodifica da capo. La run lo dice in entrambi i casi:
> `[CACHE] Trascrizione recuperata dalla cache: nessuna decodifica`,
> `[CACHE] Trascrizione da rifare: stesso audio, parametri diversi (in cache ->
> adesso: batch: batch16 -> batch8)`, `l'audio è cambiato: in .cache/ c'è la
> trascrizione di un altro file (… contro …)`, oppure `nessuna trascrizione in
> cache per questo audio` alla prima run. Su CPU 26 minuti di audio costano ~7
> minuti di decodifica: se la riga dice "parametri diversi", conviene rimettere i
> parametri di prima invece di aspettare.

> **I thread non hanno tutti lo stesso default**, e il tetto non è 8.
> Oggi sono differenziati perché i due limiti misurati sono diversi: la
> **banda memoria** (embed/video: `min(12, core fisici)` — sullo Snapdragon X
> Elite 12 thread erano più lenti di 8) e il **throughput puro** (whisper:
> segue i core fisici senza tetto rigido, perché è l'unica fase che scala
> davvero con i core). L'OCR ha un tetto proprio (`min(6, core fisici)`)
> perché è I/O + CPU.
>
> Il default si calcola sui **core fisici**, non su quelli logici: i fratelli
> SMT non danno throughput, solo context switch. Il override via env ha
> sempre precedenza. La riga di riepilogo a fine run dice cosa è stato usato
> e da dove (`auto da 14 fisici`). I core fisici si rilevano senza
> `psutil`: `ctypes` su Windows, `/proc/cpuinfo` su Linux, `sysctl` su macOS.
>
> Se la trascrizione è il collo di bottiglia della tua run, conviene misurare:
>
> ```powershell
> $env:WHISPER_THREADS="14"   # 14 = core fisici della i7-12700H (6P+8E)
> $env:EMBED_THREADS="14"
> $env:VIDEO_THREADS="14"
> .\.venv\Scripts\python.exe src/main.py --no-cache
> ```
>
> Misura tempo e qualità (`--whisper-beam 1` veloce vs `5` accurato): il beam
> influenza la timeline, i thread no. Tieni il valore che misuri migliore in
> `.env`.

| Opzione | Default | Descrizione |
|---|---|---|
| `--openvino-device` | `GPU` | Device OpenVINO (`GPU` iGPU o `CPU`) |
| `--openvino-download` | — | Scarica modello OpenVINO IR (una tantum) |
| `--prefetch-models` | — | Scarica embedding e pesi Whisper, poi esce senza toccare PDF o audio. Su ARM nativo scarica SOLO l'embedding (~2,1 GB: non esiste un motore di trascrizione installabile) e il controllo spazio considera una sola cartella. L'IR OpenVINO viene scaricato solo se il motore configurato è OpenVINO; sulle altre macchine il log dice che non serve. Utile dopo un clone o un cambio di macchina |
| `--semantic-model` | `intfloat/multilingual-e5-large` | Modello embedding (serve l'id completo del repo, non `e5-large`: fastembed non accetta l'abbreviazione). Cambiando modello i pesi si riscaricano (una tantum, 2,1 GB per e5-large) e il log lo **annuncia** con la dimensione: avere già un altro modello in cache non conta |
| `--slide-offset` | `0` | Sposta di N pagine i numeri "slide N" detti a voce: se il relatore dice "slide 1" mostrando la pagina 2 (copertina non contata) usa `+1`. I tempi restano quelli annunciati, la verifica automatica del mapping viene saltata. Da usare solo dopo aver visto il video: dopo un annuncio il parlato anticipa spesso la pagina seguente, quindi un offset "dominante" nei numeri non è una prova. Nel log elenca per ogni annuncio la pagina e il titolo su cui finisce, così un offset sbagliato si vede subito |
| `--semantic-window` | `4.0` | Secondi per blocco |
| `--semantic-min-duration` | `3.0` | Durata minima slide (s) |
| `--semantic-temperature` | `0.15` | Competizione softmax (più bassa = picchi più netti) |
| `--semantic-min-z` | `0.45` | Soglia sul **picco medio normalizzato** (z-score per slide, la stessa matrice usata dal posizionamento): è la misura che distingue un allineamento giusto da slide mescolate. Sotto soglia la timeline **non** viene scartata: viene segnalata (gate `--strict-sync`, report e riepilogo finale). Tarata su dati reali: ordine giusto 0.61-0.75, slide mescolate 0.30-0.43, invertite 0.18, non correlate ≤0.09, quasi-duplicate 0.006 |
| ~~`--semantic-min-sim`~~ | — | **Rimosso.** Era una soglia sulla similarità media *grezza* e non poteva mai scattare: misurata sui dati reali, anche un testo senza senso dà 0.75 di coseno contro una slide e il parlato reale non scende mai sotto 0.75, quindi la soglia (0.10) era fuori scala di un fattore ~7. Un presidio che non presidia è peggio di non averlo. La decisione è su `--semantic-min-z`, che è libero da scala. Se hai lo `--semantic-min-sim` in uno script, toglilo: il flag non esiste più |
| `--require-full-anchors` | — | Interrompi se il podcast non annuncia TUTTE le slide (ancore `slide N` incomplete) invece di generare un video con durate stimate. Utile in batch/CI (`genera_video.bat`) |
| `--require-flow` | — | Interrompi se l'audio non annuncia le slide (nessun "slide N" e nessun "blocco successivo"). Senza questo flag la run **procede** in modalità stimata: flusso assunto `slide-audio`, zero ancore, confini decisi dal contenuto |
| `--min-anchor-coverage` | `0.5` | Nel flusso slide → podcast, **interrompi prima della sincronizzazione** se la frazione di transizioni con ancora `slide N` è sotto la soglia (default 50%: con `--no-confirm` la pausa interattiva viene saltata e senza gate un podcast condensato generava un video degradato in silenzio). La soglia è anche il metro della decodifica accurata: sotto di essa la trascrizione dell'audio intero col beam accurato viene tentata PRIMA di fermarsi, e il recupero delle zone cieche prima ancora, quindi gate e avviso arrivano solo dopo i rimedi e dicono cosa è stato provato. `0` disattiva. Più morbido di `--require-full-anchors`, che pretende il 100% |
| `--strict-sync` | — | Modalità "non consegnare un video sospetto". Blocca PRIMA della generazione se un segmento di durata anomala risulta disallineato dal contenuto (il parlato somiglia a un'altra slide); blocca DOPO la generazione (il video resta su disco, ma l'esito è un errore) se la verifica frame vs slide trova segmenti con la slide sbagliata. Attiva automaticamente `--verify-video`. Default: avviso soltanto. Il report dei segmenti è salvato comunque in `.cache/sync_report.json` |
| `--verify-video` | — | Dopo la generazione estrae un frame a metà di ogni segmento e lo confronta con la slide attesa: è l'unico controllo sull'ARTEFATTO (la timeline può essere coerente e il video comunque sbagliato). In `.cache/verify_frames/` restano **solo i fotogrammi dei segmenti sbagliati** (gli unici da guardare) e l'esito finisce in `sync_report.json`. Una cartella vuota significa "tutti i segmenti **controllati** erano corretti": se il log avvisa che la verifica è incompleta, alcuni segmenti non sono stati guardati. `genera_video.bat` lo attiva di default (pochi secondi in più) |
| `--no-auto-repair` | — | Disattiva la **riparazione automatica**. Quando la verifica del video trova un segmento con la slide sbagliata, la pipeline sposta da sola quel confine (motore embedding, solo nella direzione indicata dall'evidenza) e rigenera il video, poi lo ricontrolla. Con questo flag l'esito resta un avviso e il video non viene rifatto |
| `--force-setup` | — | Rileva l'hardware da capo e riscrive i fatti in `.cache/machine_setup.json` (utile se hai cambiato GPU o spostato la cartella). La *decisione* sul motore viene comunque ricalcolata a ogni run |
| `--no-auto-setup` | — | Salta il rilevamento hardware: il motore è solo quello passato con `--transcriber` |
| `--whisper-device` | `cpu` | Device faster-whisper (`cpu`/`cuda`; il default si può cambiare con `WHISPER_DEVICE`). **Sceglilo a mano solo se sai cosa fai**: in quel caso un fallimento di CUDA non viene ripiegato su CPU in silenzio, perché un fallback non richiesto sarebbe una sorpresa |
| `--whisper-compute-type` | `int8` | Precisione faster-whisper (`int8` CPU, `float16` CUDA; il default si può cambiare con `WHISPER_COMPUTE_TYPE`) |
| `--openvino-model-dir` | `.cache/whisper_openvino_small` | Cartella del modello OpenVINO IR (il default si può cambiare con `OPENVINO_MODEL_DIR`). Prima di riscaricare la svuota **solo** se contiene davvero un modello (pesi `.xml`/`.bin`, o un download interrotto): con un percorso sbagliato (documentazione, codice, la cartella del progetto) si ferma con un messaggio invece di cancellarli |
| `--engine` | `ffmpeg` | Motore di rendering video: `ffmpeg` è il default veloce. `moviepy` non va scelto a mano per le dissolvenze: con `--transitions` maggiore di 0 viene usato automaticamente anche con `--engine ffmpeg` |
| `--ocr-workers` | `min(6, core fisici)` | Thread per l'OCR (sovrappone `OCR_WORKERS`) |
| `--dpi` | `300` | Risoluzione di rendering delle slide per l'OCR |
| `--fallback-senza-grafica` | — | Converte il PPTX ricostruendo le slide dal solo testo (niente layout, colori o sfondi), quando nessun convertitore è installato. Di default il programma si ferma: la sincronizzazione peggiorerebbe senza che nessuno lo veda |
| `--ignora-spazio` | — | Non fermarti quando lo spazio disco non basta per i modelli: avvisa e prosegue. Di default il download non parte, perché a metà lascia il PC con una cache corrotta |
| `--cache-du` | — | Mostra il peso di ogni voce di `.cache/` e delle cache delle lezioni (`lezioni/NOME/.cache/`), il peso dei download incompleti dei modelli, più una stima dei byte recuperabili subito con `--clean-cache` (frame di verifica e parziali vecchi; non conta JSON orfani e modelli), poi esci (non genera il video) |
| `--indice-lezioni` | — | Rigenera `lezioni/index.html` dallo stato attuale delle cartelle ed esce, senza pipeline. Utile dopo aver sistemato i file a mano |
| `--clean-cache` | — | Pulisce la cache sicura (JSON orfani, embedding oltre il tetto, frame di verifica) ed esce. Pulisce anche le cache delle lezioni (`lezioni/NOME/.cache/`): gli orfani vengono riconosciuti dagli input della lezione stessa. Se gli input mancano, la cache di contenuto della lezione resta intatta e il log dice quale input manca. Il log dice quanti byte sono stati liberati. Non tocca i modelli pesanti: per quelli serve anche `--include-models` |
| `--include-models` | — | Con `--clean-cache`, rimuove anche i modelli ML scaricati (GB di re-download al prossimo avvio) |
| `--yes` | — | Con `--clean-cache --include-models`, salta la conferma interattiva |
| `--slides-dir` | `temp_slides` | Cartella delle slide renderizzate |
| `--skip-slides` | — | Esclude un elenco di slide (indici 1-based, es. `1,4,9`) dal flusso |
| `--no-accessori` | — | Non scrive gli accessori accanto al video (`.srt`, `.vtt`, `.capitoli.txt`, `.anteprime.png`): solo video e `riepilogo.html` |
| `--no-confirm` | — | Non chiedere conferma interattiva (per batch/CI) |
| `--version` | — | Stampa la versione del programma (da VERSIONE.txt nello ZIP, altrimenti dal git locale) ed esce senza fare nulla |
| `--no-update` | — | Al controllo aggiornamenti: notifica senza installare (è il modo in cui `genera_video.bat` fa il controllo di default) |
| `--no-update-check` | — | Non controllare gli aggiornamenti su PyPI (lo passa `genera_video.bat --no-check-updates`, o con `set CHECK_UPDATES=0`) |
| `genera_video.bat --check-updates` | — | Nel launcher il controllo aggiornamenti gira già a ogni avvio in sola notifica (`--no-update`); con questo flag compare anche la domanda S/N, come con `strumenti\aggiornamenti.bat`. È un flag del `.bat`, non di `main.py` |
| `genera_video.bat --no-check-updates` | — | Salta il controllo aggiornamenti nel launcher (stesso effetto di `set CHECK_UPDATES=0`). È un flag del `.bat`, non di `main.py` |
| `--frozen-report` | — | Diagnostica i pacchetti **fermi**: per ognuno elenca chi lo vincola (tutti i vincoli dei pacchetti installati), il tetto raggiungibile in questo ambiente e a quali versioni si arriverebbe sciogliendo i vincoli **uno alla volta**. Legge PyPI, non installa nulla e non chiede conferme: stampa il referto ed esce. Stesso interruttore in `strumenti\aggiornamenti.bat` |
| `--semantic-cache-dir` | `.cache/embedding_model` | Cartella dei modelli embedding |
| `--log-file` | — | Scrivi anche il log su file (ruota oltre 5 MB: il file vecchio diventa `.1`, `.2`, `.3`) |
| `--solo-riepilogo` | — | Riscrive `riepilogo.html` dal report dell'ultima run, senza rifare la pipeline (esce 0 se lo scrive, 1 se il report non c'è) |
| `--solo-accessori` | — | Riscrive solo gli accessori accanto al video — `<video>.srt`, `<video>.vtt`, `<video>.capitoli.txt` e `<video>.anteprime.png` — dal report dell'ultima run e dalle cache di trascrizione e slide, senza rifare la pipeline (esce 0 se almeno un file è scritto, 1 se manca il report o non resta nulla in cache) |
| `--riepilogo-json` | — | Scrive `riepilogo.json` dal report dell'ultima run, senza rifare la pipeline: stato, verdetto, pagine e parlato, ancore, segmenti, voci da guardare, decisioni della run, verifica del video e tempi (schema `1`; stessi codici di uscita di `--solo-riepilogo`). Di norma lo scrive già la run accanto a `riepilogo.html`: il comando serve a riscriverlo o recuperarlo |
| `--riepilogo-condivisibile` | — | Scrive `riepilogo_condiviso.html` dal report dell'ultima run, senza percorsi, nomi dei file, titoli delle slide, correzioni e trascrizione, poi esce (stessi codici di `--solo-riepilogo`) |
| `--apri-report` | — | A fine run apre `riepilogo.html` nel browser (vale anche per gli abort; un errore nell'apertura non cambia l'esito) |
| `--no-ripresa` | — | Non riprende una trascrizione interrotta: decodifica tutto da capo (utile se sospetti un parziale avvelenato) |

## Codici di uscita

| Codice | Significato |
|---|---|
| `0` | Run completata (video scritto, oppure `--dry-run` arrivato in fondo); anche i comandi di ispezione riusciti (`--cache-du`, `--frozen-report`, `--review` con report presente **e verificabile**, `--prefetch-models`, primo avvio senza materiali) |
| `1` | Esecuzione interrotta: un errore, oppure un gate di qualità (`--require-flow`, `--require-full-anchors`, copertura delle ancore sotto soglia), oppure `--review` senza report, oppure `--solo-riepilogo`/`--solo-accessori`/`--riepilogo-json`/`--riepilogo-condivisibile` senza report (o senza nulla in cache per gli accessori) |
| `2` | `src/scripts/prova_materiale_reale.py`: confronto **non verificabile** (materiale diverso dal riferimento o riferimento assente); `analysis_sync.py`: non verificabile — timeline fuori dal deck, video mancante, `timeline_finale.json` assente (run interrotta prima del video o cache parziale). Non è un guasto del programma |
| `3` | `--review`: non verificabile — report scritto da `--preview`/`--dry-run` (nessun video per quella timeline) oppure controllo annunci/confini mai eseguito. `--version` non usa questo codice |

Una run concorrente sulla stessa cartella **si ferma con errore e codice 1** dopo aver aspettato fino a 15 minuti: non è solo un avviso.

Una run che finisce scrive anche `riepilogo.html` accanto al video: pagine,
ancore, sezione più corta, sorgenti e cosa guardare a mano. Se una run
precedente si era interrotta, la trascrizione riprende da dove era arrivata e
il riepilogo lo dice ("Trascrizione ripresa da 12m00s"); con `--no-ripresa`
si decodifica tutto da capo. Se hai cambiato solo il testo del riepilogo,
`--solo-riepilogo` lo riscrive dal report in un secondo. I numeri della tabella delle baseline (`docs/verifica.md`) si
generano dalla run appena fatta con `python src/scripts/riga_baseline.py`.

---

