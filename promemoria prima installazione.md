# Promemoria prima installazione (nuovo PC)

Per provare Sync Video partendo dalla versione funzionante.

Questo è il percorso minimo. Per tutto il resto — cosa viene adattato al
tuo PC, come cambiare un default, cosa fare quando qualcosa va storto —
vedi [docs/setup.md](docs/setup.md).

## 1. Prerequisiti

**Su Windows non devi installare niente a mano.** Scarichi lo ZIP, metti
`presentazione.pdf` e `podcast.m4a` nella cartella e fai doppio clic su
`genera_video.bat`: il programma installa da sé Python 3.13 (3.11 x64
su Windows ARM: serve l'installer a 64 bit, non quello ARM64), Tesseract,
ffmpeg, i pacchetti e i modelli, poi genera il video.

Restano due cose che il programma non può fare al posto tuo:

- **~2,6 GB di spazio libero** per i modelli al primo avvio, una tantum
  (embedding ~2,1 GB + Whisper ~0,5 GB; il controllo usa 6,4 GB, caso peggiore
  storico). Se lo spazio non basta te lo dice prima di scaricare, con la cifra.
- **I tuoi due file**: la presentazione e l'audio.

Su **Linux e macOS il programma non è supportato** (vedi l'avviso in cima al
README): serve Windows 10/11.

> Se preferisci installare Python tu, o se winget non è disponibile, puoi
> disattivare l'installazione automatica:
> `set SYNC_VIDEO_NO_PYTHON_INSTALL=1` prima di lanciare il `.bat`.
> Il programma avvisa e si ferma con le istruzioni.

## 2. Procurati i file

- **Prova veloce (consigliata):** scarica lo ZIP dalla pagina Releases del
  progetto (ogni pacchetto ha data e versione nel nome e dentro
  `VERSIONE.txt`, e `genera_video.bat --version` la ristampa), estrailo dove
  vuoi. Per aggiornarlo in futuro riscarica il pacchetto piu' recente.
- **Uso continuativo:** `git clone https://github.com/riefolog-cyber/sync-video.git`
  (serve Git installato). Poi gli aggiornamenti arrivano con `git pull`.

## 3. Aggiungi i tuoi materiali

Metti nella cartella del progetto:

- `presentazione.pdf` — le slide (numerate dalla 1, niente copertina)
- `podcast.m4a` — l'audio (vanno bene anche `.mp3` o `.wav`)

Il podcast deve seguire il prompt giusto (vedi `PROMPT_PRESENTAZIONE
(PREDEFINITO).md` per il flusso consigliato): la presentazione come
**UNICA fonte** nelle fonti di NotebookLM.

## 4. Avvia

Doppio clic su **`genera_video.bat`** e aspetta il riepilogo finale.

- La prima volta scarica i modelli (~2,6 GB misurati; il programma ne
  chiede ~9 GB perché controlla sul caso peggiore): è normale che sembri
  fermo,
  i download vengono annunciati prima di partire.
- Al primo avvio vedi anche cosa è stato deciso per il tuo PC (motore di
  trascrizione, encoder video, thread in base ai core, batch in base alla
  RAM): è il rilevamento automatico, non devi configurarlo.
- La trascrizione è la fase più lunga (su CPU anche più della durata
  dell'audio): pazienza al primo giro, poi è tutto in cache.
- `strumenti\aggiornamenti.bat` per la prova **non serve**: serve solo in
  seguito per tenere aggiornati i pacchetti Python.

> Se il tuo PC ha poca RAM (< 12 GB) vedrai un avviso che i modelli di
> default sono pesanti. Il batch si riduce da solo. Il peso vero è però
> quello del modello di embedding (~4,3 GB), non di Whisper (~500 MB):
> `WHISPER_MODEL=tiny` non lo tocca. Se proprio serve alleggerire, metti
> `EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-mpnet-base-v2`
> in un file `.env` nella cartella del progetto,
> sapendo che la similarità media scende da 0.791 a 0.421 sulla prova reale:
> la sincronizzazione peggiora parecchio. Il programma non abbassa nulla
> di nascosto.

## 5. Come capire se è andato bene

Nel riepilogo finale cerca le intestazioni e le righe qui sotto:

- `COSA È CERTO`: deve contenere `Il video finito è stato controllato:`
  (ogni pezzo del video mostrava la slide prevista) e, se il podcast annunciava
  le slide, `I cambi di slide sono quelli annunciati a voce dal relatore`.
- `COSA NON È CERTO`: deve finire con `Niente da controllare a mano.`. Se sotto
  c'è dell'altro, c'è qualcosa da guardare nel video.
- `Quanto è sicuro il programma:` con esito `ALTO`. Se dice `BASSO`, torna al
  blocco precedente: i punti da guardare sono elencati lì.
- `COSA HA DECISO IL PROGRAMMA`, quando compare, raccoglie solo le scelte
  automatiche (durate minime, confini spostati): non sono dubbi e non devi
  guardare il video per quelle.

Se invece la run si interrompe per `Copertura ancore insufficiente`,
l'audio non annunciava abbastanza slide: rigenera il podcast seguendo il
prompt (una sezione sviluppata per pagina, annunci `slide N` dalla 2
all'ultima) e rilancia.
