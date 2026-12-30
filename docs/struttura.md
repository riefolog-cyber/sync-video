## 📁 Struttura progetto

```
src/                      ← Tutto il codice Python (moduli e test insieme)
main.py                  ← Orchestratore (auto-detection, cache, timing)
config.py                ← Bootstrap auto-dipendenze + costanti + CLI
ui.py                    ← Tema di console: banner, sezioni e colori (niente dipendenze)
chunks.py                ← Finestre temporali condivise (semantic_sync)
ocr.py                   ← Fase 1: PDF → immagini → OCR
transcription.py         ← Fase 2: Audio → Whisper → trascrizione
timeline.py              ← Ancore "slide N" + riconciliazione timeline
semantic_sync.py         ← Sincronizzazione semantica (embeddings, DP, raffinamento confini)
embedder.py              ← Interfaccia embedding (Protocol `Embedder`, backend fastembed)
video.py                 ← Fase 4: Assemblaggio MP4 (1080p)
pipeline_cache.py        ← Hash/caricamento/salvataggio cache (estratto da main)
pipeline_report.py       ← Formattazione tempi + report (estratto da main)
pipeline_progress.py     ← Avanzamento per fase, stima del tempo e checkpoint
pipeline_slides.py       ← Testo delle slide, ancore spostate, pagine mai discusse (estratto da main)
pipeline_floor.py        ← Pavimento anti-flicker: durate minime, referto del pavimento, numerazione stampata (estratto da main)
pipeline_beam.py         ← Scelta del beam automatico e decisione A/B fra le trascrizioni (estratto da main)
pipeline_accessori.py    ← Sottotitoli, capitoli incorporati e foglio anteprime del video (estratto da main)
pipeline_riepilogo.py    ← Riepilogo finale in parole semplici (cosa e' certo, cosa no, cosa ha deciso il programma)
pipeline_verifica.py     ← Verifica del video, anteprime slide, durate anomale e report (estratto da main)
sottotitoli.py           ← Sottotitoli `.srt` e capitoli `.capitoli.txt` dal lavoro già fatto
lezioni.py               ← `--elenca-lezioni`, elenco delle cartelle in `lezioni/` e indice `lezioni/index.html`
riepilogo.py             ← `riepilogo.html` accanto al video (una pagina per lezione)
tema.py                  ← Token dei temi (scuro, chiaro, contrasto) delle due pagine: unica fonte
numeri_json.py           ← Lettura numerica sicura da JSON sporchi (numero_finito, intero_sicuro, float_sicuro)
cache_maintenance.py     ← `--cache-du` / `--clean-cache` (peso e pulizia sicura)
controlli.py             ← Verifica completa in un comando (CI + mypy 3 piattaforme + debug)
test_sync.py             ← Suite di test unitari
test_chunks.py           ← Test finestre temporali condivise
test_prompts.py          ← Test dei prompt e dei link del README
test_integration.py      ← Test di integrazione
test_end_to_end_minimo.py ← La pipeline intera su materiale vero (lento: run notturna)
test_fixtures/           ← Materiale minimo per il test end-to-end (voce di 33s)
aiuti_test.py            ← Helper dei test (Tesseract come lo trova il programma)
src/scripts/             ← Script eseguibili (A/B fastembed, controllo modello, analisi, confronto fra due run)
genera_video.bat         ← Launcher 1-click
PROMPT_PRESENTAZIONE (PREDEFINITO).md ← Prompt NotebookLM (presentazione → podcast):
                           in radice perche' si apre a ogni nuovo podcast
strumenti/               ← Launcher di servizio, dipendenze e script ausiliari
  _python.bat            ← Scelta condivisa dell'interprete Python
  crea_venv.bat          ← Crea .venv
  controlli.bat          ← Wrapper Windows di controlli.py
  prova.bat              ← Test rapido senza generare il video (dry-run)
  verifica_pc.bat        ← Verifica che il PC possa produrre un video
  diagnostica.bat        ← Raccoglie un pacchetto di diagnosi
  pulisci.bat            ← Pulizia sicura di cache, temporanei e prodotti (--modelli, --lezioni)
  aggiornamenti.bat      ← Aggiornamento dei pacchetti pip
  installa_cuda.bat      ← Librerie CUDA per la GPU NVIDIA
  check_embedding_models.bat ← Controllo periodico del modello embedding
  confronta-embedding.ps1 ← Confronto A/B degli embedding (PowerShell)
  requirements.txt       ← Dipendenze pip (solo runtime)
  requirements-dev.txt   ← Lint e type-check per chi modifica il codice (ruff, mypy)
  mypy.ini               ← Configurazione type-check (passata con --config-file)
  ruff.toml              ← Configurazione lint (passata con --config)
tessdata/                ← Modelli lingua Tesseract portatili
docs/                    ← Documentazione + diagramma architettura
  README.md              ← Guida principale (la mostra anche GitHub)
  promemoria-prima-installazione.md ← Checklist del primo avvio su un PC nuovo
sync-video-architecture (in docs/) ← Diagramma architettura (generato con archify)
```

### 🛠️ Sviluppo

`main.py` resta grande (6.782 righe, 96 funzioni di modulo) perché tiene gli
shim che iniettano `CACHE_DIR` nelle primitive di `pipeline_*`: misurato nel
batch 110, ogni shim è chiamato dal flusso vero, quindi non è codice morto da
togliere. Il batch 111 ha misurato anche il costo di un'estrazione: 41 delle 96
funzioni sono referenziate dai test come `main.X`, per 150 riferimenti totali, e
solo 7 sono un inoltro puro — spostare un blocco vuol dire riscrivere 150 punti
e rompere il `from main import X` su cui i test si appoggiano. Meglio lasciarlo
com'è e continuare a togliere ciò che è davvero morto (le cinque intestazioni
vuote tolte nel batch 110).

I `.py` stanno tutti in `src/`. In radice restano solo `genera_video.bat`, il
file che l'utente deve trovare e cliccare, e il prompt del podcast; gli altri `.bat` stanno in
`strumenti/` e fanno `cd /d "%~dp0.."` (un livello sopra: la radice del
progetto). Così i comandi relativi (`src\main.py`, `strumenti\requirements.txt`,
`.venv`) continuano a funzionare senza cambiare il codice Python. Anche
README e requirements stanno in `docs/` e `strumenti/`, come il resto della
documentazione e degli strumenti. I moduli si trovano fra loro perché
`python src/main.py` mette `src/` sul `sys.path` — per questo gli import
restano `from config import ...` e non serve un pacchetto.

Comandi verificati per chi modifica il codice:

```bash
# Verifica completa in un colpo: CI + mypy 3 piattaforme + debug hardware
python src/controlli.py

# Test (suite completa, unittest - 2747 test)
python -m unittest discover -s src -p "test_*.py"

# Suite veloce: salta i test che avviano davvero i launcher (piu' lenti)
SYNC_VIDEO_FAST=1 python -m unittest discover -s src -p "test_*.py"

# Copertura dei test (informativa, senza soglia: dice dove i test non arrivano;
# il job notturno della CI lo pubblica ogni notte)
python -m coverage run --source=src -m unittest discover -s src -p "test_*.py"
python -m coverage report --show-missing --skip-covered

# Type-check (mypy: codice di produzione e test, tranne la deny-list in
# strumenti/mypy.ini; warn_unused_ignores: un `type: ignore` inutile e' un
# errore, su 3 piattaforme)
python -m mypy --config-file strumenti/mypy.ini src

# Lint (ruff — pulito; la config sta in strumenti/, va passata a mano)
python -m ruff check --config strumenti/ruff.toml .

# Lint + autofix
python -m ruff check --config strumenti/ruff.toml . --fix
```

**La suite non usa mai la cache vera.** Vale anche per una suite parziale, per
esempio un solo modulo di test (`test_chunks`): se `SYNC_VIDEO_CACHE_DIR` non
è impostata e il processo è una suite, `config` sceglie una cartella temporanea
e la cancella all'uscita. Lo decidono due punti: `test_00_isolamento_suite.py`
(primo modulo della suite intera, imposta la variabile prima di importare
`config`) e `config._cache_della_run` (ripiego per la suite parziale, che quel
modulo non lo importa).

**Cartella temporanea della suite.** Se la cartella temporanea di sistema non è
utilizzabile, `tempfile` ripiega sulla cartella di lavoro e i test lasciavano
`sync_zone_*` e `ripresa_*` nella radice del progetto. Ora `test_00_isolamento_suite.py`
se ne accorge (`tempfile.gettempdir()` dentro il progetto) e sposta i temporanei
in `tmp-suite/`, cancellata a fine suite e già coperta da `.gitignore` (`tmp*/`).
Non si prova la cartella temporanea del profilo: su una macchina con un filtro
antivirus che la blocca, crearci una cartella resta appeso e la suite non parte.

`strumenti/ruff.toml` esclude le metriche di complessità (PLR09xx, PLC0415) perché
rappresentano il backlog di refactoring, non guardrail di stile: il check
default resta verde. I `try/except Exception` difensivi (fallback robusti: rete
irraggiungibile, cache corrotta, embedding fallito) non vanno "stretti" senza
motivo: `strumenti/ruff.toml` li esclude da BLE001 file per file (probe hardware e rete,
fallback OCR, bootstrap).

`test_codice_morto.py` è il guard-rail che ruff e mypy non coprono: cerca
funzioni, **classi, metodi e globali** che nessun sorgente nomina (per le
globali conta le *letture*: un `global X` che assegna non è un uso), i
**parametri** che il corpo di una funzione non legge mai (ruff controlla gli
import, non i parametri), i **campi del `sync_report`** scritti e mai riletti
in produzione, le funzioni di `main.py` che ormai nomina **solo la suite**
(gli shim rimasti quando i chiamanti sono passati a `pipeline_*`), più gli
import di API rimosse. Le eccezioni legittime si registrano in `ORACOLI`
(funzioni), `GLOBALI_ESENTI` (globali), `PARAMETRI_ESENTI` (parametri) o
`CAMPI_REPORT_ESENTI` (campi del report) con il motivo scritto accanto — e un
test verifica che il registro non sia decorativo. Le esenzioni per gli hook
che invoca Python (`__getattr__`, PEP 562), per gli stub dei `Protocol` e per
le chiavi annidate del report sono chiuse: qualunque altro nome resta
sorvegliato.

### File generati (temporanei, auto-puliti)

| File | Descrizione |
|---|---|
| `video_finale.mp4` | Output video |
| `video_finale.srt` | Sottotitoli dalla trascrizione, accanto al video (scritti a fine run completa; testi lunghi mandati a capo su due righe da ~42 caratteri, mai sovrapposti tra loro); lo stesso testo è incorporato nell'MP4 come traccia sottotitoli disattivabile (`mov_text`, tag lingua da `--lang`) |
| `video_finale.vtt` | Gli stessi sottotitoli in **WebVTT** (intestazione `WEBVTT`, millisecondi col punto): è il formato che i browser leggono nativamente con `<track>`; scritto insieme all'SRT |
| `video_finale.capitoli.txt` | Capitoli del video dai confini delle slide, nel formato `MM:SS Titolo`; la stessa sequenza è incorporata nell'MP4 come capitoli del contenitore (menu dei lettori, YouTube) |
| `video_finale.anteprime.png` | Foglio di anteprime: tutte le slide in una griglia PNG (fino a 60 celle, 480 px l'una) con «Slide N · m:ss», per controllare o documentare l'ordine del video in un colpo d'occhio |
| `lezioni/NOME/` | Cartella di una lezione con `--lezione`: input copiati, video, riepilogo, sottotitoli, slide e cache locale |
| `riepilogo.html` | La lezione come pagina web autoconsistente (tema Quarzo): stato e motivo, anello dei confini misurati, riga di tempo in SVG (asse, tacche, scarti, salto al minuto del video), elenco delle slide in tabella con l'anteprima di ogni pagina (miniature JPEG inline, con tetto di numero e peso, riusate dalla cache finché il file della slide non cambia), verifica del video, suggerimenti pratici per ogni dubbio (`--review`, link al punto del video, `--skip-slides N`) e pagine poco parlate o mai discusse (`--solo-riepilogo` la rigenera, ritrovando le anteprime in `.cache/anteprime_slide.json`) |
| `riepilogo_condiviso.html` | Copia condivisibile del riepilogo: stessi numeri e grafici, ma senza sorgenti, percorsi, nomi dei file, titoli delle slide, anteprime e correzioni (`--riepilogo-condivisibile`) |
| `riepilogo.json` | Lo stesso riepilogo in forma macchina-leggibile: `schema` (1), `stato` (`video_pronto`, `dry_run`, `video_assente`, `interrotta`), `verdetto`, pagine/parlato, ancore, segmenti, `da_guardare`, `verifica_video`, `tempi`, correzioni dei nomi, `confronto_precedente`
(la frase del confronto con la run precedente; stringa vuota se lo snapshot manca o è il marcatore di una run interrotta). Lo scrive la run accanto a `riepilogo.html` (non la copia condivisibile) e si può riscrivere da solo con `--riepilogo-json`. Per controllare molte lezioni da uno script senza leggere l'HTML; l'indice `lezioni/index.html` lo usa per la pillola dell'esito («tutto verificato» / «N da guardare» / «run interrotta») |
| `temp_slides/` | Slide renderizzate, tenute finché la cache le trova (le cancella `pulisci.bat`) |
| `.cache/transcript_raw_<hash>.txt` | Trascrizione RAW (`parola [1.2s]`), per debug e come fallback delle parole: l'hash è il percorso dell'audio, così due podcast nella stessa cartella non si sovrascrivono |
| `.cache/embedding_cache/` | Vettori embedding content-addressed (`.npz`); potatura per **byte** (300 MB) e per **età** (30 giorni) |
| `.cache/` | Cache OCR, trascrizione, embedding; `run_progress.json` è il checkpoint fra le fasi (stima del tempo e ripresa) |

La cache della trascrizione è indicizzata da **tutto ciò che cambia il testo
prodotto** — audio, lingua, modello, motore risolto (`auto` può essere OpenVINO
o faster-whisper) e i parametri del motore (`..._small_whisper_cpu_int8_beam1_batch8.json`).
Conseguenza pratica: cambiando `--whisper-beam`, `--whisper-batch`, il compute
type o il device la trascrizione viene **rifatta**, invece di riusare in
silenzio un testo prodotto con altre impostazioni. Al primo avvio dopo un
aggiornamento che cambia questi parametri, quindi, la trascrizione riparte da
zero una volta sola.

Anche la cache degli embedding è indicizzata dal **contenuto** (testi + identità
del modello), non dalla sessione: ripetere la stessa run riusa i vettori (0s di
embedding), cambiando `--semantic-model` vengono ricalcolati.

Con `--lezione` i `parziali/` della trascrizione stanno nella cache della
lezione (`lezioni/NOME/.cache/parziali/`), non in quella condivisa: sono
materiale di quella lezione. Modelli e embedding restano nella cache condivisa.

`pulisci.bat` svuota la cache di contenuto del progetto (anche se spostata da
`.env`) tenendo i modelli ML. Nelle cache delle lezioni (`lezioni/NOME/.cache`)
non svuota il contenuto: cancella solo `verify_frames`, i file `.tmp` (compresa
`ppt_pdf`) e i video temporanei `*.tmp.mp4`. Nella radice rimuove `temp_slides`,
`.mypy_cache`, `.ruff_cache` (anche in `strumenti`), `__pycache__`, i prodotti
della run, i log con le copie ruotate `.log.1-.log.3` e i video temporanei
`*.tmp.mp4`. Nelle cartelle dei modelli tenute
elimina anche i download incompiuti (`.part`, `.incomplete`, `.download`,
`.tmp`) senza toccare i pesi. Prima di chiedere conferma mostra quanto spazio
libererà (`cache_maintenance.spazio_pulibile`, stessi pattern del launcher).
`pulisci.bat --lezioni` chiede una conferma dedicata [s/N] e rimuove anche le
cartelle in `lezioni/` con i loro video, riepiloghi e cache locali (con
`--forza` salta la domanda, come per `--modelli`); gli input nella radice
restano al loro posto.

---

