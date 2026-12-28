#!/usr/bin/env python3
"""
Sincronizzazione semantica offline (sentence embeddings, e5-large) — motore
di allineamento del pipeline per il flusso ordinato.

Offline e deterministico: allinea le slide (OCR) con la trascrizione usando
la somiglianza semantica blocco-slide, senza chiamate di rete e senza
modelli esterni:

  1. raggruppa le parole Whisper/OpenVINO in blocchi temporali
  2. codifica slide (OCR) e blocchi con fastembed (ONNX, multilingue)
  3. normalizza la similarità per-slide (z-score sul baseline della singola
     slide: conta i picchi locali, non la distanza assoluta) così una slide
     riassuntiva con similarità uniformemente alta non cattura l'audio
  4. programmazione dinamica a segmenti monotoni → assegna a ogni slide il
     blocco di inizio, garantendo tempi strettamente crescenti
  5. valida con reconcile_timeline (precisione assoluta)

Stessa filosofia del progetto: se il segnale è insufficiente restituisce None
invece di inventare distribuzioni uniformi (il chiamante interrompe con avviso).

È l'unico motore di posizionamento: le slide senza ancora esplicita vengono
posizionate qui e raffinate a livello di parola (nessuna rete, nessun
servizio esterno).
"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import math
import os
import re
import tempfile
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np

from chunks import TimeIndex, Word, build_windows, words_text_in_window
from config import (
    CACHE_DIR,
    DEFAULT_EMBED_THREADS,
    DEFAULT_EMBEDDING_CACHE_DIR,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    DEFAULT_MIN_SEGMENT_SECONDS,
    DEFAULT_SEMANTIC_MIN_Z,
    DEFAULT_SEMANTIC_TEMPERATURE,
    _gia_scaricato,
    log,
)
from timeline import filter_anchor_remaps, reconcile_timeline

if TYPE_CHECKING:  # pragma: no cover - serve solo al type-check
    # fastembed NON si importa a runtime: costa 1,6 s su OGNI avvio (misurato, e
    # dentro c'e' pure `fastembed.image`, che qui non serve: gli embedding sono
    # di testi) e su una run a cache piena il modello non si apre nemmeno.
    from fastembed import TextEmbedding


# None = non ancora provato, False = provato e non c'e', True = importato.
_HAS_FASTEMBED: bool | None = None


def _text_embedding() -> Any:
    """La classe `TextEmbedding` di fastembed, importata al PRIMO uso.

    L'import costa ~1,6 s su ogni avvio e la maggior parte delle run non ha
    bisogno di nessun vettore nuovo (il modello si apre solo se un testo manca
    dalla cache, vedi `_EmbedFnPigro`): chi importa questo modulo non paga piu'
    quel tempo se non lo usa. Dopo il primo import la funzione costa un lookup
    in `sys.modules`, quindi non serve una cache propria.

    Se qualcuno ha gia' scritto `TextEmbedding` nel namespace (i test fanno
    `patch("semantic_sync.TextEmbedding", ...)` e
    `patch.object(semantic_sync.TextEmbedding, ...)`) si restituisce QUELLA, non
    la classe importata: il patch deve continuare a funzionare. Per questo il
    valore NON viene copiato altrove: un finto memorizzato qui sopravviverebbe
    alla fine del patch e avvelenerebbe i test successivi.
    """
    global _HAS_FASTEMBED
    iniettata = globals().get("TextEmbedding")
    if iniettata is not None:
        return iniettata
    if _HAS_FASTEMBED is False:
        return None  # gia' provato: non si ritenta a ogni chiamata
    try:
        from fastembed import TextEmbedding as classe
    except Exception:  # noqa: BLE001 - fastembed puo' mancare o essere rotto
        _HAS_FASTEMBED = False
        return None
    _HAS_FASTEMBED = True
    return classe


def __getattr__(nome: str) -> Any:
    """`semantic_sync.TextEmbedding` continua a esistere (PEP 562).

    Senza questo, `patch.object(semantic_sync.TextEmbedding, ...)` e
    `patch("semantic_sync.TextEmbedding", ...)` troverebbero un attributo
    mancante: la pigrizia diventerebbe un vincolo sui test invece di un
    risparmio. L'accesso all'attributo paga l'import (una volta sola).
    """
    if nome == "TextEmbedding":
        return _text_embedding()
    raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")

# Tempo cumulato di caricamento dei modelli embedding (download + ONNX in RAM).
# Esposto al chiamante per il riepilogo tempi di main.py.
_MODEL_LOAD_SECONDS = 0.0

# Tempo cumulato di EMBEDDING vero e proprio (calcolo dei vettori), distinto dal
# caricamento del modello: è la voce che domina la sincronizzazione (misurato:
# ~25s per 261 blocchi con e5-large) e che il riepilogo tempi non mostrava.
_EMBED_SECONDS = 0.0

# Cache degli embedding, content-addressed: stessi testi + stesso modello =
# stessi vettori, quindi si può riusare senza toccare la precisione. Vive su
# disco (.npz, invisibile alla pulizia delle cache orfane che guarda i .json) e
# in memoria per la singola run, dove lo stesso embedding serve più volte (il
# confronto fra trascrizioni e la sincronizzazione embeddano gli stessi blocchi).
_EMBED_CACHE_DIR: Path = CACHE_DIR / "embedding_cache"
# Il tetto e' in BYTE e in ETA', non in numero di file: una run ancorata scrive
# ~3 voci (slide+blocchi, refine, stabilita') e una run senza ancore ~18 (le
# finestre del refine sono una lista per confine); una voce da 386 testi pesa
# 1,5 MB e una da 15 testi 48 KB, e contare i file poteva per prima la voce
# che costa di piu' da ricalcolare.
_EMBED_CACHE_MAX_BYTES = 300 * 1024 * 1024
# Una voce non riusata da 30 giorni non serve piu' a nessuno.
_EMBED_CACHE_MAX_ETA_GIORNI = 30
_EMBED_MEMO: dict[str, tuple[np.ndarray, float]] = {}

# Indice del riuso PARZIALE, costruito una volta per processo: embed_id ->
# {chiave_testo: (path, riga, mtime)}. Senza, ogni `_riuso_parziale` faceva
# glob + stat + ordinamento + apertura di TUTTI gli npz solo per leggere
# modello e chiavi (che non cambiano fra due chiamate). La mtime per voce e
# quella della cartella servono a rilevare modifiche esterne (un altro
# processo che scrive o cancella una voce): in quel caso l'indice si rifà.
_EMBED_INDEX: dict[str, dict[str, tuple[Path, int, float]]] = {}
_EMBED_INDEX_DIR_MTIME: float | None = None
# Quante voci scritte dall'ultima potatura: la potatura NON sta più nel
# percorso di salvataggio di ogni singola voce, ma scatta solo sopra soglia
# (oppure su richiesta esplicita a fine run, vedi `potatura_cache_embedding`).
_EMBED_SCRITTURE_DALLA_POTATURA = 0
_EMBED_PRUNE_OGNI_SCRITTURE = 20

# ``--no-cache`` deve ignorare anche questi vettori, altrimenti il flag
# mentirebbe su una delle poche cache che sopravvivono alla pulizia orfana.
_EMBED_CACHE_ENABLED = True

# Cache a livello di modulo dei modelli embedding caricati: evita di ricaricare
# i pesi ONNX quando la verifica deterministica delle ancore e la sync semantica
# usano lo stesso modello nello stesso processo.
_EMBED_MODEL_CACHE: dict[tuple[str, str], TextEmbedding] = {}

# Segnale debole rilevato dall'ULTIMA sincronizzazione semantica (guard-rail).
# Esposto al chiamante perché il riepilogo finale di main.py avvisi l'utente che
# la timeline è "probabile, non garantita" (slide simili / parlato fuori ordine).
_WEAK_SIGNAL_SEEN = False

# Qualità dell'ULTIMO allineamento (guard-rail): media grezza e normalizzata
# dei blocchi assegnati, per il report e il riepilogo finale di main.py.
_LAST_QUALITY: dict[str, float] = {}


def model_load_seconds() -> float:
    """Restituisce i secondi cumulati di caricamento dei modelli embedding."""
    return _MODEL_LOAD_SECONDS


def embed_seconds() -> float:
    """Secondi cumulati di EMBEDDING (calcolo dei vettori), non di caricamento.

    Esposto al riepilogo tempi: senza questa voce il costo più grande della
    sincronizzazione restava fuori dalla tabella (la riga "Embedding" mostrava
    il caricamento del modello, pochi secondi).
    """
    return _EMBED_SECONDS


def reset_embed_cache() -> None:
    """Svuota memo e indice di processo della cache embedding (usato dai test)."""
    global _EMBED_SECONDS, _MODEL_LOAD_SECONDS
    _EMBED_MEMO.clear()
    invalida_indice_embedding()
    # I contatori di tempo sono di MODULO: senza azzerarli, due main() nello
    # stesso processo sommano i secondi della prima run nella seconda.
    _EMBED_SECONDS = 0.0
    _MODEL_LOAD_SECONDS = 0.0


def invalida_indice_embedding() -> None:
    """Scarta l'indice del riuso parziale: si ricostruisce al prossimo uso.

    Serve quando una voce viene scritta o potata fuori dal normale percorso
    (cache_maintenance, un altro processo, un test che cambia i file).
    """
    global _EMBED_INDEX_DIR_MTIME
    _EMBED_INDEX.clear()
    _EMBED_INDEX_DIR_MTIME = None


def set_embed_cache_enabled(enabled: bool) -> None:
    """Attiva/disattiva la cache embedding in-process (``--no-cache``).

    Non cancella nulla su disco: disattiva solo lettura e scrittura per la run
    corrente, così ``--no-cache`` significa davvero "ricalcola".
    """
    global _EMBED_CACHE_ENABLED
    _EMBED_CACHE_ENABLED = enabled


def weak_signal_seen() -> bool:
    """True se l'ultima sincronizzazione semantica ha rilevato un segnale debole."""
    return _WEAK_SIGNAL_SEEN


def last_quality() -> dict[str, float]:
    """Qualità dell'ultimo allineamento (chiavi presenti in base al percorso).

    Nel percorso DP ci sono ``avg_sim`` (cosine grezza), ``avg_z`` (picco medio
    normalizzato) e la soglia ``min_avg_z``. Nel percorso tutto-ancorato i
    blocchi non vengono embeddati, quindi ``avg_sim``/``avg_z`` NON esistono:
    ci sono solo ``min_avg_z`` e ``confusability`` (e ``concordance`` quando
    calcolabile). Se l'embedding delle slide fallisce il dict puo' essere
    vuoto. I chiamanti usano sempre ``.get()``: il contratto e' "il più
    possibile", non "queste chiavi ci sono sempre".

    Esposta al chiamante per il report (``sync_report.json``) e il riepilogo
    finale: così una run può essere riesaminata senza rifare l'embedding.
    """
    return dict(_LAST_QUALITY)


def reset_weak_signal_flag() -> None:
    """Azzera il flag di segnale debole (usato nei test tra chiamate diverse)."""
    global _WEAK_SIGNAL_SEEN
    _WEAK_SIGNAL_SEEN = False
    _LAST_QUALITY.clear()


def _set_weak_signal() -> None:
    """Segnala che l'ultima sincronizzazione ha prodotto un segnale debole."""
    global _WEAK_SIGNAL_SEEN
    _WEAK_SIGNAL_SEEN = True

EmbedFn = Callable[[Sequence[str]], np.ndarray]

# Concordanza dei picchi "moderata": soglia usata da weak_signal come aggravante
# quando le slide sono anche confondibili tra loro (concordanza < 70%).
MODERATE_CONCORDANCE_THRESHOLD = 0.7


@dataclass(frozen=True)
class SemanticOptions:
    """Parametri di tuning della sincronizzazione semantica.

    Raggruppa le soglie/tempi condivisi tra l'orchestratore (``*_from_words``)
    e le funzioni pure (``*_from_texts``): così i default e i valori effettivi
    non possono divergere tra i due livelli e i call-site passano un solo
    oggetto invece di filetti di parametri posizionali.
    """

    window_seconds: float = 4.0
    min_slide_duration: float = 3.0
    # Guard-rail sulla scala normalizzata (z-score per slide): un picco medio
    # sotto questa soglia significa allineamento dubbio (vedi _mean_pair_scores).
    # È l'unica soglia di qualità: sulla scala grezza dei coseni la soglia
    # sarebbe un presidio finto (tutto sta sopra 0.75, anche con testi avversi).
    min_avg_z: float = DEFAULT_SEMANTIC_MIN_Z
    temperature: float = DEFAULT_SEMANTIC_TEMPERATURE
    min_segment_seconds: float = 8.0
    model_name: str | None = None
    alternate_model_name: str | None = None
    cache_dir: str | None = None


# =====================================================================
# COSTRUZIONE BLOCCHI TRASCRIZIONE (finestre temporali)
# =====================================================================
def build_semantic_blocks(
    words: list[Word],
    total_duration: float,
    window_seconds: float = 4.0,
    min_words: int = 3,
) -> list[dict[str, object]]:
    """
    Raggruppa le parole in finestre temporali fisse di `window_seconds` secondi.
    Le finestre con meno di `min_words` parole (silenzi) vengono scartate;
    ogni blocco conserva il timestamp di inizio della finestra.
    """
    blocks: list[dict[str, object]] = []
    for w in build_windows(words, total_duration, window_seconds):
        if len(w["words"]) < min_words:
            continue
        blocks.append(
            {
                "time": w["start"],
                "first_time": w["first_time"],
                "text": w["text"],
            }
        )
    return blocks


# =====================================================================
# PULIZIA TESTO SLIDE
# =====================================================================
def _clean_slide_text(text: str, max_chars: int = 2000) -> str:
    """Normalizza il testo OCR di una slide per l'embedding.

    max_chars alto (2000): slide ricche di testo non vengono troncate a metà,
    altrimenti l'embedding perderebbe i concetti della parte finale.
    """
    t = re.sub(r"\s+", " ", text or "").strip().lower()
    return t[:max_chars]


# =====================================================================
# EMBEDDING (fastembed / ONNX)
# =====================================================================
def _dimensione_modello(candidate: str) -> str:
    """' (2,2 GB da scaricare)' secondo fastembed, o '' se non e' in elenco.

    La cifra arriva dalla libreria, non da una costante scritta qui: con
    `--semantic-model` diverso il download pesa un altro tanto, e un numero
    inventato sarebbe peggio di nessun numero.

    Dice "da scaricare" perche' il primo avvio annuncia un'altra cifra, i
    6,4 GB che il modello occupa IN CACHE (fastembed tiene due copie): due
    numeri diversi nello stesso log, senza l'etichetta, sembrano un errore.
    """
    classe = _text_embedding()
    if classe is None:
        return ""
    try:
        for voce in classe.list_supported_models():
            if voce.get("model") != candidate:
                continue
            gb = voce.get("size_in_GB")
            if isinstance(gb, (int, float)) and gb > 0:
                return f" ({gb:.1f} GB da scaricare)".replace(".", ",")
    except Exception:  # noqa: BLE001 - l'elenco non e' indispensabile
        return ""
    return ""


def _cartelle_modello(candidate: str, cache_dir: Path) -> list[Path]:
    """Le sottocartelle della cache che contengono QUESTO modello.

    fastembed nomina le cartelle in due modi: `models--<org>--<repo>` (snapshot
    huggingface) e `fast-<nome breve>` (pesi già convertiti). Si cerca il nome
    del repository, oppure il nome breve del modello: così e5-small non
    "copre" e5-large solo perché condividono il prefisso del nome.
    """
    repo = "models--" + candidate.replace("/", "--")
    breve = candidate.rsplit("/", 1)[-1].lower()
    try:
        voci = [p for p in cache_dir.iterdir() if p.is_dir()]
    except OSError:
        return []
    return [p for p in voci if p.name == repo or (breve and breve in p.name.lower())]


def _modello_gia_scaricato(candidate: str, cache_dir: Path) -> bool:
    """True se i pesi di QUESTO modello sono in cache, completi.

    `config._gia_scaricato` guarda una cartella: passandogli la RADICE della
    cache rispondeva "sì" appena c'era un modello qualsiasi. Con
    `--semantic-model intfloat/multilingual-e5-large` su una macchina che
    aveva già e5-small, i 2,1 GB partivano senza l'annuncio che esiste
    proprio per quel caso (verificato: nessuna riga nel log).

    Se la cache ha il layout per modello (una sottocartella per repository)
    la risposta e' "questo modello c'e'?"; se è piatta (pesi direttamente
    nella radice) vale il criterio di `_gia_scaricato`.
    """
    cartelle = _cartelle_modello(candidate, cache_dir)
    if cartelle:
        return any(_gia_scaricato(p) for p in cartelle)
    try:
        per_modello = any(
            p.is_dir() and p.name.startswith(("models--", "fast-")) for p in cache_dir.iterdir()
        )
    except OSError:
        # Cache non elencabile (non esiste ancora): vale il criterio storico.
        return _gia_scaricato(cache_dir)
    if per_modello:
        # Layout per modello e questo non c'e': si scarica davvero.
        return False
    return _gia_scaricato(cache_dir)


def _annuncia_download_modello(candidate: str, cache_dir: str) -> None:
    """Una riga PRIMA del download dei pesi, quando c'e' davvero da scaricare.

    `TextEmbedding(...)` scarica senza scrivere niente finche' non ha finito:
    con e5-large sono 2,1 GB, e il log resta fermo sull'ultima fase calcolata,
    indistinguibile da un blocco (misurati venti minuti di silenzio, con la
    finestra che sembrava morta). Il criterio per sapere se il download parte
    e' lo stesso del controllo spazio (`config._gia_scaricato`), applicato
    alla cartella di QUESTO modello: una cartella presente ma con file a meta'
    NON conta come gia' scaricata.
    """
    if _modello_gia_scaricato(candidate, Path(cache_dir)):
        return
    # "Qualche minuto" era una promessa che i fatti hanno smentito: 2,1 GB
    # a 1,5 MB/s sono venti minuti di log fermo. Chi legge "qualche minuto"
    # chiude la finestra al decimo, e la run muore a meta' download.
    log.info(
        "   [Semantico] Primo uso: scarico il modello %s%s, una tantum. "
        "Puo' restare fermo qui anche venti minuti su una linea lenta: "
        "non e' bloccato.",
        candidate,
        _dimensione_modello(candidate),
    )


def _crea_embedding(classe: Any, nome: str, cache_dir: str) -> Any:
    """Costruisce il `TextEmbedding`, riprovando UNA volta se i link falliscono.

    fastembed scarica con huggingface_hub in parallelo: su Windows senza
    Developer Mode la creazione di un link simbolico puo' essere negata
    (WinError 1314) mentre la cache viene scritta. I pesi sono gia' li': il
    secondo tentativo copia i file e riesce. Ogni altro errore (rete,
    permessi) non migliora ritentando e passa al chiamante.
    """
    opzioni: dict[str, Any] = {
        "model_name": nome,
        "cache_dir": str(cache_dir),
        "threads": DEFAULT_EMBED_THREADS,
    }
    try:
        return classe(**opzioni)
    except OSError as errore:
        if getattr(errore, "winerror", None) != 1314:
            raise
        log.warning("   ⚠️  Link simbolici non permessi sui pesi: riprovo copiando i file.")
        return classe(**opzioni)


def _load_embed_model(
    model_name: str,
    cache_dir: str,
    alternate_name: str | None = None,
) -> TextEmbedding | None:
    """
    Carica il modello fastembed, con fallback automatico.

    Se il modello principale non si carica (es. download interrotto, modello
    non più disponibile), riprova con `alternate_name` prima di restituire
    None: e5-large è il default (vedi config.py), mpnet è l'alternativa.
    """
    global _MODEL_LOAD_SECONDS
    classe = _text_embedding()
    if classe is None:
        log.warning("   [Semantico] fastembed non installato. Installa con: pip install fastembed")
        return None

    candidates: list[tuple[str, bool]] = [(model_name, False)]
    if alternate_name and alternate_name != model_name:
        candidates.append((alternate_name, True))

    for candidate, is_alt in candidates:
        try:
            key = (candidate, cache_dir)
            model = _EMBED_MODEL_CACHE.get(key)
            if model is None:
                _t0 = time.perf_counter()
                _annuncia_download_modello(candidate, cache_dir)
                # threads: il default di fastembed è conservativo (spesso 1-4
                # thread ONNX); su CPU multi-core usare ~8 quasi raddoppia la
                # velocità di calcolo. Configurabile con EMBED_THREADS.
                model = _crea_embedding(classe, candidate, cache_dir)
                log.debug("   [Semantico] Thread ONNX embedding: %d", DEFAULT_EMBED_THREADS)
                _MODEL_LOAD_SECONDS += time.perf_counter() - _t0
                _EMBED_MODEL_CACHE[key] = model
            if is_alt:
                log.warning(
                    "   [Semantico] Modello principale non disponibile: uso il fallback %s.",
                    candidate,
                )
            else:
                log.info("   [Semantico] Modello embedding: %s", candidate)
            return model
        except Exception as e:  # noqa: BLE001 - fastembed può lanciare molti tipi
            log.warning(
                "   [Semantico] Impossibile caricare il modello embedding (%s): %s",
                candidate,
                e,
            )
    return None


def _make_embed_fn(model: TextEmbedding, batch_size: int | None = None) -> EmbedFn:
    """Avvolge fastembed: restituisce embeddings normalizzati (cosine).

    Per i modelli E5 (es. multilingual-e5-large) aggiunge il prefisso
    "passage: " previsto dal modello (ricerca simmetrica slide↔blocchi).

    `batch_size=None` -> `config.DEFAULT_EMBED_BATCH`, che scala con la RAM
    della macchina (16 sotto i 6 GB, 32 sotto i 12, 64 oltre). Il batch e'
    memoria di picco: su una macchina piccola un batch da 64 e' cio' che
    fa finire la run in OutOfMemory.

    Attenzione: il batch entra in `embed_id`, quindi nella chiave della cache
    content-addressed. Cambiarlo (o cambiare macchina) invalida la cache
    embedding: e' il comportamento giusto, ma fa rifare il lavoro.
    """
    from config import DEFAULT_EMBED_BATCH

    if batch_size is None:
        batch_size = DEFAULT_EMBED_BATCH

    def _embed(texts: Sequence[str]) -> np.ndarray:
        global _EMBED_SECONDS
        prepared = list(texts)
        if getattr(model, "model_name", "") and "e5" in str(model.model_name).lower():
            prepared = ["passage: " + t for t in prepared]
        t0 = time.time()
        try:
            vecs = [np.asarray(v, dtype=np.float32) for v in model.embed(prepared, batch_size=batch_size)]
        finally:
            # Anche un embedding fallito è tempo speso: va contato.
            _EMBED_SECONDS += time.time() - t0
        arr = np.vstack(vecs)
        # Un backend puo' restituire inf (overflow float32): senza questa
        # guardia `inf/inf` diventerebbe NaN e avvelenerebbe la matrice di
        # similarita' e la cache. Stessa difesa di FunctionEmbedder.embed.
        np.copyto(arr, 0.0, where=~np.isfinite(arr))
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return cast(np.ndarray, arr / norms)

    # Identità della configurazione attaccata alla funzione: è ciò che rende
    # SICURA la cache content-addressed (stessi testi + stesso modello + stessa
    # dimensione di batch = stessi vettori; il batch entra nell'identità perché
    # il padding è per-batch). Un embed_fn senza identità (es. finto, nei test)
    # non usa la cache.
    model_id = str(getattr(model, "model_name", "") or "")
    cast(Any, _embed).embed_id = f"{model_id}|b{batch_size}" if model_id else ""
    return _embed


class _ModelloEmbeddingNonDisponibile(RuntimeError):
    """Nessun modello embedding caricabile (ne' il principale ne' il fallback)."""


class _EmbedFnPigro:
    """EmbedFn che carica il modello fastembed al PRIMO uso, non alla nascita.

    `_load_embed_model` apre una sessione ONNX da 2,1 GB: misurati 3,7 s e
    2 GB di RAM su questa macchina. Su un rilancio identico, pero', ogni
    vettore e' gia' in cache e il modello non viene mai interrogato: si
    pagavano 3,7 s per rispondere "sono in cache" a una funzione che nessuno
    chiamava (profilo di una run a cache calda: 3,7 s su 8,7 s totali, il 40%).

    L'identita' (`embed_id`) e' quindi PRONOSTICATA con la stessa formula di
    `_make_embed_fn` (modello + batch), cosi' la cache si puo' consultare
    senza modello. Se la previsione e' sbagliata - fastembed normalizza il
    nome, oppure si carica il modello alternativo - la lettura manca e
    `_embed_list` riconsulta la cache con l'identita' vera: il modello si
    carica come prima e l'unico costo e' la previsione buttata.
    """

    def __init__(
        self,
        model_name: str,
        cache_dir: str | Path,
        alternate_name: str | None = None,
        batch_size: int | None = None,
    ) -> None:
        from config import DEFAULT_EMBED_BATCH

        self._batch_size = DEFAULT_EMBED_BATCH if batch_size is None else batch_size
        self._model_name = model_name
        self._cache_dir = str(cache_dir)
        self._alternate_name = alternate_name
        # Stessa stringa di `_make_embed_fn`: e' l'identita' con cui i vettori
        # vengono salvati, e senza di essa la cache non si puo' consultare.
        self._previsto = f"{model_name}|b{self._batch_size}" if model_name else ""
        self._fn: EmbedFn | None = None

    @property
    def embed_id(self) -> str:
        """Identita' definitiva se il modello e' carico, altrimenti la prevista."""
        if self._fn is not None:
            return str(getattr(self._fn, "embed_id", "") or "")
        return self._previsto

    @property
    def caricato(self) -> bool:
        """True se il modello e' gia' stato caricato (il costo e' stato pagato)."""
        return self._fn is not None

    def prepara(self) -> None:
        """Carica il modello adesso; solleva se non e' disponibile.

        Serve a `_embed_list`: davanti a un vettore mancante il modello va
        caricato PRIMA di decidere cosa riusare, perche' l'identita' vera puo'
        smentire quella prevista e i vettori di due identita' diverse non si
        mescolano.
        """
        if self._fn is not None:
            return
        model = _load_embed_model(
            self._model_name,
            self._cache_dir,
            alternate_name=self._alternate_name,
        )
        if model is None:
            raise _ModelloEmbeddingNonDisponibile(
                f"nessun modello embedding caricabile ({self._model_name})"
            )
        self._fn = _make_embed_fn(model, self._batch_size)

    def __call__(self, texts: Sequence[str]) -> np.ndarray:
        self.prepara()
        fn = self._fn
        assert fn is not None  # prepara() lo garantisce
        return fn(texts)


def _embed_fn_pigro(options: SemanticOptions, batch_size: int | None = None) -> _EmbedFnPigro:
    """EmbedFn pigro per queste opzioni (vedi `_EmbedFnPigro`)."""
    return _EmbedFnPigro(
        options.model_name or DEFAULT_EMBEDDING_MODEL,
        options.cache_dir or DEFAULT_EMBEDDING_CACHE_DIR,
        alternate_name=options.alternate_model_name or DEFAULT_EMBEDDING_MODEL_ALTERNATE,
        batch_size=batch_size,
    )


def _normalizza_l2_in_place(mat: np.ndarray) -> np.ndarray:
    """Normalizza L2 riga per riga SENZA allocare una seconda matrice.

    I vettori che arrivano da `_embed_list` sono già normalizzati, ma il
    raffinamento li usa dopo averli presi dalla cache: ricalcolare norma e
    divisione in place evita due copie complete (una per il dividendo, una per
    il `.astype`) su matrici di centinaia di righe. `np.maximum` è la guardia
    sullo zero: un vettore nullo resta nullo, non diventa NaN.
    """
    if mat.size == 0:
        return mat
    # `np.divide(..., out=mat)` con dtype intero/bool -> UFuncOutputCastingError.
    # Converti in floating se non lo e' gia' (in-place resta per gli array float).
    if not np.issubdtype(mat.dtype, np.floating):
        mat = mat.astype(np.float32) if mat.dtype == np.float32 else mat.astype(np.float64)
    norme = np.linalg.norm(mat, axis=1, keepdims=True)
    return cast(np.ndarray, np.divide(mat, np.maximum(norme, 1e-9), out=mat))


def _embed_cache_key(embed_id: str, texts: Sequence[str]) -> str:
    """Chiave content-addressed dell'embedding di una lista di testi."""
    h = hashlib.sha1(usedforsecurity=False)
    h.update(embed_id.encode("utf-8"))
    h.update(b"\x00")
    for t in texts:
        # Lunghezza PRIMA del testo: con un semplice separatore, ["a", "b"] e
        # ["a\x01b"] producevano gli stessi byte e quindi la stessa chiave di
        # cache per due liste diverse.
        raw = t.encode("utf-8")
        h.update(len(raw).to_bytes(8, "big"))
        h.update(raw)
    return h.hexdigest()[:16]


def _chiave_testo(testo: str) -> str:
    """Chiave di un singolo testo (per il riuso parziale fra liste diverse)."""
    return hashlib.sha1(testo.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def _indice_embedding() -> dict[str, dict[str, tuple[Path, int, float]]]:
    """Indice in memoria ``embed_id -> {chiave_testo: (file, riga, mtime)}``.

    Lo si costruisce una volta: le voci di cache non cambiano (content-addressed)
    e il costo della scansione iniziale si paga una sola volta per processo.
    Un cambiamento della cartella (nuova voce, potatura, altro processo) o
    della mtime di una voce la rileva e rifà l'indice, senza mai riusare una
    chiave che punta a un file scomparso o riscritto.
    """
    global _EMBED_INDEX_DIR_MTIME
    try:
        mtime_cartella = _EMBED_CACHE_DIR.stat().st_mtime
    except OSError:
        invalida_indice_embedding()
        return _EMBED_INDEX
    if mtime_cartella == _EMBED_INDEX_DIR_MTIME:
        return _EMBED_INDEX
    indice: dict[str, dict[str, tuple[Path, int, float]]] = {}
    try:
        voci = sorted(
            _EMBED_CACHE_DIR.glob("emb_*.npz"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        invalida_indice_embedding()
        return _EMBED_INDEX
    for path in voci:
        try:
            info = path.stat()
            with np.load(path, allow_pickle=False) as data:
                modello = str(np.asarray(data["model"]).reshape(()))
                chiavi = np.asarray(data["keys"]).astype("U16")
        except (OSError, ValueError, KeyError):
            # Voce vecchia (senza chiavi/modello) o illeggibile: non serve
            # nemmeno come indizio per il riuso.
            continue
        per_modello = indice.setdefault(modello, {})
        # Ordine per mtime decrescente, come nella scansione originaria: se due
        # voci contengono lo stesso testo, vince la PIU' RECENTE.
        for riga, chiave in enumerate(chiavi):
            per_modello.setdefault(str(chiave), (path, riga, info.st_mtime))
    _EMBED_INDEX.clear()
    _EMBED_INDEX.update(indice)
    _EMBED_INDEX_DIR_MTIME = mtime_cartella
    return _EMBED_INDEX


def _riuso_parziale(
    embed_id: str, texts: Sequence[str], _retry: bool = True
) -> tuple[dict[int, np.ndarray], list[int]]:
    """Vettori già calcolati per una lista, anche se la lista è cambiata.

    La cache per lista copre il caso "gli stessi testi, lo stesso modello". Ma
    il caso reale è un altro: la trascrizione rifatta cambia POCHE parole, e
    la lista dei blocchi cambia tutta (una chiave diversa, quindi zero
    riutilizzo) mentre i vettori sono quasi tutti identici. Misurato: 7 cache
    da 386 testi in 90 minuti, ~15s di embedding pagati a ogni re-run.

    Qui si cerca nelle voci gia' scritte la stessa chiave di testo: un file
    con i vettori e le chiavi dei testi che li hanno prodotti. Si riusano i
    vettori trovati e si ricalcolano solo quelli che mancano.

    Le chiavi dei testi NON bastano da sole: lo stesso testo embedding cambia
    se cambiano modello o batch, quindi ogni voce porta con se' l'identita' del
    modello e il riuso e' concesso solo a identita' uguale.

    La ricerca delle chiavi usa l'indice in memoria (`_indice_embedding`); i
    file npz si aprono SOLO per leggere i vettori davvero riusati, non per
    scoprire quali testi contengono. `_retry` e' una guardia interna: se una
    voce indicizzata e' sparita o cambiata, si rifa' l'indice una volta.
    """
    if not embed_id or not _EMBED_CACHE_ENABLED:
        return {}, list(range(len(texts)))
    wanted = [_chiave_testo(t) for t in texts]
    indice = _indice_embedding().get(embed_id, {})
    # path -> {posizione nel testo: (riga nel file, mtime attesa)}
    da_leggere: dict[Path, dict[int, tuple[int, float]]] = {}
    for pos, chiave in enumerate(wanted):
        voce = indice.get(chiave)
        if voce is None:
            continue
        path, riga, mtime = voce
        da_leggere.setdefault(path, {})[pos] = (riga, mtime)

    trovati: dict[int, np.ndarray] = {}
    for path, richieste in da_leggere.items():
        _, mtime = next(iter(richieste.values()))
        try:
            if path.stat().st_mtime != mtime:
                # File riscritto: la riga indicizzata potrebbe non essere piu'
                # la stessa. Si rifa' tutto una volta.
                raise OSError("voce di cache cambiata")
            with np.load(path, allow_pickle=False) as data:
                if str(np.asarray(data["model"]).reshape(())) != embed_id:
                    raise ValueError("identita' del modello diversa")
                chiavi = np.asarray(data["keys"]).astype("U16")
                for pos, (riga, _) in richieste.items():
                    if riga >= len(chiavi) or str(chiavi[riga]) != wanted[pos]:
                        raise ValueError("chiave di testo diversa")
                emb = np.asarray(data["emb"], dtype=np.float32)
                # La cache e' Content-addressed, non un contratto: una voce
                # scritta a meta' o da una versione con vettori avvelenati puo'
                # contenere NaN. Riusarla avrebbe propagato il NaN alla
                # similarita' senza che nessun guard lo vedesse (il controllo
                # esisteva solo nel percorso "lista esatta").
                if not np.isfinite(emb).all():
                    raise ValueError("vettori non finiti nella voce di cache")
        except (OSError, ValueError, KeyError):
            if _retry:
                invalida_indice_embedding()
                return _riuso_parziale(embed_id, texts, _retry=False)
            continue
        if emb.ndim != 2 or emb.shape[0] != len(chiavi):
            continue
        for pos, (riga, _) in richieste.items():
            trovati[pos] = emb[riga]
            if len(trovati) == len(texts):
                break
        if len(trovati) == len(texts):
            break
    mancanti = [pos for pos in range(len(texts)) if pos not in trovati]
    return trovati, mancanti


def _prune_embed_cache(cache_dir: Path | None = None) -> int:
    """Tiene la cache di embedding entro un tetto di BYTE e di ETA'.

    ``cache_dir``: la cartella della CACHE del progetto (quella che contiene
    ``embedding_cache/``). Default: quella del progetto. Chi lavora su
    un'altra cartella la indica qui: potare la cache globale significa
    cancellare le cose sbagliate.

    Ritorna quante voci ha rimosso: il conteggio lo fa chi pota, non un
    secondo ``glob`` del chiamante che puo' guardare un'altra cartella.

    Le cache sono content-addressed (si invalidano da sole quando l'input
    cambia), quindi non vanno cancellate: senza un tetto pero' crescono a ogni
    podcast nuovo.

    Il tetto e' in BYTE, non in numero di file: una voce da 386 testi (la
    trascrizione) e' 1,5 MB, una voce da 15 testi (le slide) 48 KB: con un
    tetto di file contati, la voce grande si potava per prima e costava 36s di
    embedding da rifare. Il tetto in byte e' quello che interessa: il disco.

    L'ETA' e' il secondo criterio: una voce non riusata da 30 giorni non
    serve piu' a nessuno (i testi che la richiederebbero non si ripresentano
    cosi' spesso).
    """
    base = _EMBED_CACHE_DIR if cache_dir is None else cache_dir / "embedding_cache"
    # I temporanei della scrittura atomica (emb_*.npz.<rand>.tmp) non sono
    # voci e non entrano nell'indice: se un processo muore tra mkstemp e
    # os.replace restano pero' per sempre. Un giorno e' piu' che sufficiente
    # per distinguerli da una scrittura in corso.
    limite_tmp = time.time() - 86400
    with contextlib.suppress(OSError):
        for tmp in base.glob("emb_*.npz.*.tmp"):
            if tmp.stat().st_mtime < limite_tmp:
                with contextlib.suppress(OSError):
                    tmp.unlink()
    voci: list[tuple[Path, float, int]] = []
    for p in base.glob("emb_*.npz"):
        try:
            info = p.stat()
        except OSError:
            # Sparito nel frattempo (o symlink rotto): non e' un motivo per
            # rinunciare a potare TUTTO il resto.
            continue
        voci.append((p, info.st_mtime, info.st_size))
    voci.sort(key=lambda v: v[1], reverse=True)  # dal piu' recente al piu' vecchio
    totale = 0
    rimosse = 0
    # Superato il tetto byte, si cancellano la voce corrente E TUTTE le
    # restanti (che sono piu' vecchie): tenere una vecchia piccola e aver
    # buttato una nuova piu' grande era l'effetto del vecchio ciclo, che
    # non aggiornava `totale` dopo un taglio e poi tornava a tenere voci.
    taglio_byte = False
    for path, mtime, size in voci:
        troppo_vecchia = (time.time() - mtime) > _EMBED_CACHE_MAX_ETA_GIORNI * 86400
        supera_tetto = totale + size > _EMBED_CACHE_MAX_BYTES
        if troppo_vecchia or supera_tetto or taglio_byte:
            with contextlib.suppress(OSError):
                path.unlink()
                rimosse += 1
            if supera_tetto:
                taglio_byte = True
            continue
        totale += size
    if rimosse:
        # L'indice punta a file cancellati: non si può limitare a togliere le
        # voci, perché l'ordine per mtime delle restanti resta valido, ma è
        # più semplice e sicuro ricostruirlo al prossimo riuso parziale.
        invalida_indice_embedding()
    return rimosse


def potatura_cache_embedding(cache_dir: Path | None = None) -> int:
    """Potatura esplicita della cache embedding (da chiamare a fine run).

    Non sta più dentro ogni salvataggio: `_salva_cache_voce` la scatena solo
    oltre `_EMBED_PRUNE_OGNI_SCRITTURE` nuove voci in questo processo. Chi ha
    una run lunga può chiamarla una volta alla fine, senza pagare un glob+stat
    per ogni singolo npz scritto.
    """
    global _EMBED_SCRITTURE_DALLA_POTATURA
    rimosse = _prune_embed_cache(cache_dir)
    _EMBED_SCRITTURE_DALLA_POTATURA = 0
    return rimosse


def _aggiorna_mtime_indice(path: Path) -> None:
    """Allinea l'indice quando una voce esistente viene toccata (LRU)."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        invalida_indice_embedding()
        return
    for voci in _EMBED_INDEX.values():
        for chiave, (file, riga, _) in list(voci.items()):
            if file == path:
                voci[chiave] = (file, riga, mtime)


def _embed_list_cached(
    embed_fn: EmbedFn,
    texts: Sequence[str],
    context: str,
) -> np.ndarray | None:
    """Embedding di una lista di testi dalla cache (memoria + disco), o None.

    La chiave è il contenuto (testi + identità del modello): se non cambia
    nulla, i vettori sono gli stessi e ricalcolarli è puro spreco. Senza
    identità del modello non si usa la cache: preferiamo ricalcolare piuttosto
    che rischiare vettori di un modello diverso. La cache è per-lista, quindi
    le slide restano riusabili anche da chi le embedda per conto suo
    (verifica ancore, raffinamento confini).
    """
    embed_id = str(getattr(embed_fn, "embed_id", "") or "")
    if not embed_id or not _EMBED_CACHE_ENABLED:
        return None

    key = _embed_cache_key(embed_id, texts)
    memo = _EMBED_MEMO.get(key)
    if memo is not None:
        arr, saved = memo
        log.debug("   [%s] Embedding dalla cache di processo (%.0fs già spesi).", context, saved)
        return arr

    path = _EMBED_CACHE_DIR / f"emb_{key}.npz"
    if path.exists():
        try:
            with np.load(path) as data:
                arr = np.asarray(data["emb"], dtype=np.float32)
                saved = float(np.asarray(data["seconds"]).reshape(()))
                # Il percorso ESATTO della cache deve avere le stesse garanzie
                # del riuso parziale: senza queste due letture un npz con la
                # forma giusta ma modello/chiavi diversi veniva accettato, e
                # vettori di un altro embedder entravano nella matrice sim.
                modello = str(np.asarray(data["model"]).reshape(()))
                chiavi = np.asarray(data["keys"]).astype("U16")
        except (OSError, ValueError, KeyError) as e:
            log.debug("   [%s] Cache embedding illeggibile (%s): ricalcolo.", context, e)
        else:
            attese = [_chiave_testo(t) for t in texts]
            identita_ok = modello == embed_id
            chiavi_ok = len(chiavi) == len(attese) and all(
                str(chiavi[i]) == attesa for i, attesa in enumerate(attese)
            )
            # Un vettore non finito non è un embedding: iniettarlo in `sim`
            # faceva dire ai guard-rail che l'allineamento era perfetto.
            finito_ok = bool(np.isfinite(arr).all()) and math.isfinite(saved)
            # La forma e' la verifica di integrita', identita' e chiavi quella
            # di provenienza: tutto cio' che non combacia porta al ricalcolo.
            if (
                arr.ndim == 2
                and arr.shape[0] == len(texts)
                and identita_ok
                and chiavi_ok
                and finito_ok
            ):
                _EMBED_MEMO[key] = (arr, saved)
                # La potatura è un LRU per mtime: senza questo tocco una voce
                # riusata a ogni run resta "vecchia" e viene eliminata prima di
                # quelle scritte una volta sola (i raffinamenti), che poi si
                # ricalcolano da zero senza motivo.
                with contextlib.suppress(OSError):
                    path.touch()
                    # Il touch cambia la mtime che l'indice usa per validare la
                    # voce: aggiornarla evita di rifare l'indice a ogni riuso.
                    _aggiorna_mtime_indice(path)
                log.info(
                    "   [%s] Embedding riusati dalla cache: ~%.0fs risparmiati "
                    "(stessi testi, stesso modello).",
                    context,
                    saved,
                )
                return arr
            log.debug("   [%s] Cache embedding con forma inattesa: ricalcolo.", context)
        with contextlib.suppress(OSError):
            path.unlink()
            invalida_indice_embedding()
    return None


def _embed_list_and_save(
    embed_fn: EmbedFn,
    texts: Sequence[str],
    context: str,
) -> np.ndarray:
    """Calcola l'embedding di una lista e lo salva in cache (memoria + disco)."""
    t0 = time.time()
    arr = np.asarray(embed_fn(texts), dtype=np.float32)
    saved = time.time() - t0

    embed_id = str(getattr(embed_fn, "embed_id", "") or "")
    if not embed_id or not _EMBED_CACHE_ENABLED:
        return arr
    # Un embed_fn iniettabile puo' restituire valori non finiti: non scriverli
    # in cache, altrimenti il riuso parziale li propagherebbe a run future.
    if not np.isfinite(arr).all():
        log.warning("   [%s] Embedding non finito: non lo metto in cache.", context)
        return arr
    _salva_cache_voce(embed_id, texts, arr, saved)
    return arr


def _salva_cache_voce(embed_id: str, texts: Sequence[str], arr: np.ndarray, saved: float) -> None:
    """Scrive una voce di cache: vettori, chiavi dei testi e identita' del modello.

    Le chiavi dei testi e l'identita' del modello servono al riuso PARZIALE:
    con esse una lista un po' diversa puo' riusare i vettori che gia' ci sono
    invece di ricalcolarli tutti.
    """
    if not embed_id or not _EMBED_CACHE_ENABLED:
        return
    key = _embed_cache_key(embed_id, texts)
    _EMBED_MEMO[key] = (arr, saved)
    global _EMBED_SCRITTURE_DALLA_POTATURA, _EMBED_INDEX_DIR_MTIME
    try:
        _EMBED_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _EMBED_CACHE_DIR / f"emb_{key}.npz"
        # La mtime VA letta PRIMA di scrivere: `np.savez` crea il file e cambia
        # la mtime della cartella, quindi leggerla dopo faceva sembrare l'indice
        # sempre disallineato e lo si ricostruiva intero a ogni voce nuova.
        try:
            mtime_cartella_prima = _EMBED_CACHE_DIR.stat().st_mtime
        except OSError:
            mtime_cartella_prima = None
        # Scrittura atomica come tutte le altre cache: `np.savez` diretto sul
        # nome finale lasciava un .npz troncato in caso di crash/disco pieno,
        # e un altro processo poteva leggerlo a meta'. Il readers self-heal,
        # ma la finestra non serve.
        fd_tmp, nome_tmp = tempfile.mkstemp(
            dir=_EMBED_CACHE_DIR, prefix=path.name + ".", suffix=".tmp"
        )
        tmp = Path(nome_tmp)
        try:
            with os.fdopen(fd_tmp, "wb") as fh:
                np.savez(
                    fh,
                    emb=arr,
                    seconds=np.float32(saved),
                    keys=np.array([_chiave_testo(t) for t in texts], dtype="U16"),
                    model=np.array(embed_id),
                )
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise
        # Indice aggiornato SENZA riaprire il file appena scritto: chiavi e
        # righe sono quelle che abbiamo sotto mano, la mtime si legge una volta.
        mtime = path.stat().st_mtime
        # Se l'indice era assente o disallineato PRIMA di scrivere lo si
        # ricostruisce una volta; per le voci nuove dentro una cartella gia'
        # indicizzata basta aggiungere le chiavi che abbiamo sotto mano.
        if mtime_cartella_prima is None or mtime_cartella_prima != _EMBED_INDEX_DIR_MTIME:
            _indice_embedding()
        per_modello = _EMBED_INDEX.setdefault(embed_id, {})
        for riga, testo in enumerate(texts):
            per_modello[_chiave_testo(testo)] = (path, riga, mtime)
        _EMBED_INDEX_DIR_MTIME = _EMBED_CACHE_DIR.stat().st_mtime
        _EMBED_SCRITTURE_DALLA_POTATURA += 1
        if _EMBED_SCRITTURE_DALLA_POTATURA >= _EMBED_PRUNE_OGNI_SCRITTURE:
            # Soglia, non ogni scrittura: una run ancorata scrive ~3 voci e una
            # senza ancore ~18, quindi nella pratica la potatura resta fuori
            # dal percorso caldo (o si chiama esplicitamente a fine run).
            potatura_cache_embedding()
    except OSError as e:
        # La cache è un'ottimizzazione: se il disco non collabora si prosegue.
        log.debug("   Cache embedding non salvata (%s).", e)


def _costo_testi_riusati(embed_id: str, posizioni: Collection[int], texts: Sequence[str]) -> float:
    """Quanto e' costato calcolare, la prima volta, i vettori riusati.

    Il campo ``seconds`` di una voce dice il costo REALE del suo calcolo da
    zero. Quando una lista nuova riusa parte di una voce vecchia, quel costo
    va portato nella voce nuova: altrimenti il riuso parziale scriveva
    ``seconds≈0`` e il riepilogo diceva "0s risparmiati" su una cache che
    aveva fatto risparmiare minuti (batch 15 aveva coperto solo il caso
    "tutto riusato", non questo).
    """
    indice = _indice_embedding().get(embed_id, {})
    per_file: dict[Path, int] = {}
    for pos in posizioni:
        voce = indice.get(_chiave_testo(texts[pos]))
        if voce is not None:
            per_file[voce[0]] = per_file.get(voce[0], 0) + 1
    totale = 0.0
    for path, quanti in per_file.items():
        try:
            with np.load(path) as data:
                secondi = float(np.asarray(data["seconds"]).reshape(()))
                n_testi = len(np.asarray(data["keys"]))
            if n_testi > 0:
                totale += secondi * quanti / n_testi
        except (OSError, ValueError, KeyError):
            continue
    return totale


def _embed_list(embed_fn: EmbedFn, texts: Sequence[str], context: str) -> np.ndarray:
    """Embedding di una lista di testi, dalla cache quando possibile.

    Tre strade, in ordine di costo:

    1. la lista e' identica a una gia' calcolata (memo o disco): zero embedding;
    2. la lista e' cambiata ma quasi tutti i testi esistono gia': si ricalcolano
       SOLO quelli mancanti (il caso reale: la trascrizione rifatta cambia poche
       parole, la lista dei blocchi e' un'altra ma i vettori sono gli stessi);
    3. lista nuova: si calcola tutto.

    Gli errori di ``embed_fn`` si propagano al chiamante (che li gestisce come
    prima): la cache e' solo un'accelerazione, non un cambio di semantica.
    """
    cached = _embed_list_cached(embed_fn, texts, context)
    if cached is not None:
        return cached

    embed_id = str(getattr(embed_fn, "embed_id", "") or "")
    if embed_id and _EMBED_CACHE_ENABLED and texts:
        riusati, mancanti = _riuso_parziale(embed_id, texts)
        if mancanti and isinstance(embed_fn, _EmbedFnPigro):
            # Da qui il modello serve davvero: si carica ORA, e l'identita'
            # DEFINITIVA puo' smentire quella prevista (nome normalizzato da
            # fastembed, oppure fallback sul modello alternativo). In quel
            # caso i vettori riusati appartengono a un'altra identita' e non
            # si mescolano a quelli nuovi: si riconsulta la cache con
            # l'identita' vera, e se non c'e' niente si ricalcola tutto.
            embed_fn.prepara()
            vera = str(getattr(embed_fn, "embed_id", "") or "")
            if vera != embed_id:
                embed_id = vera
                riusati, mancanti = _riuso_parziale(embed_id, texts)
        # Tutti i testi sono gia' in cache, ma NON come questa lista esatta
        # (altrimenti `_embed_list_cached` avrebbe gia' risposto): non
        # ricalcolare niente. Il vecchio branch richiedeva `mancanti` non
        # vuoto, quindi il caso "tutto riusato" finiva a embeddare di nuovo
        # tutti i testi, cio' che il riuso parziale doveva evitare.
        if riusati and not mancanti:
            dimensioni = {vec.shape[0] for vec in riusati.values()}
            if len(dimensioni) == 1:
                arr = np.stack([riusati[i] for i in range(len(texts))])
                if not np.isfinite(arr).all():
                    # Una voce avvelenata (NaN/inf) non puo' diventare il
                    # risultato della run: si butta e si ricalcola tutto.
                    # Il percorso "lista esatta" ha lo stesso guard.
                    log.warning(
                        "   [%s] Vettori non finiti riusati dalla cache: ricalcolo.", context
                    )
                else:
                    # Non riscrivere la voce con `saved=0`: azzererebbe il tempo
                    # misurato nelle voci da cui questi vettori vengono, e il
                    # riepilogo direbbe "0s risparmiati" su una cache che invece
                    # ha fatto risparmiare minuti. Solo memo di processo.
                    _EMBED_MEMO[_embed_cache_key(embed_id, texts)] = (arr, 0.0)
                    log.info(
                        "   [%s] Embedding riusato per tutti i %d testi (stessi testi, "
                        "stesso modello): nessun vettore ricalcolato.",
                        context,
                        len(texts),
                    )
                    return arr
        if riusati and mancanti and len(mancanti) < len(texts):
            t0 = time.time()
            try:
                nuovi = np.asarray(embed_fn([texts[i] for i in mancanti]), dtype=np.float32)
            except Exception as e:  # noqa: BLE001 - embed_fn e' iniettabile/esterno
                log.warning("   [%s] Embedding parziale non riuscito: %s", context, e)
                nuovi = None
            if nuovi is not None and nuovi.ndim == 2 and nuovi.shape[0] == len(mancanti):
                # I vettori riusati devono avere la stessa dimensione di quelli
                # nuovi: se non ce l'hanno (cache di un modello diverso, per
                # errore) il riuso si annulla e si ricalcola tutto.
                dimensioni_ok = all(vec.shape[0] == nuovi.shape[1] for vec in riusati.values())
                if dimensioni_ok:
                    arr = np.zeros((len(texts), nuovi.shape[1]), dtype=np.float32)
                    for k, pos in enumerate(mancanti):
                        arr[pos] = nuovi[k]
                    for pos, vec in riusati.items():
                        arr[pos] = vec
                    if not np.isfinite(arr).all():
                        log.warning(
                            "   [%s] Embedding parziale non finito: ricalcolo senza riuso.",
                            context,
                        )
                        return _embed_list_and_save(embed_fn, texts, context)
                    # Il tempo della voce nuova e' il costo dei vettori
                    # ricalcolati PIU' quello dei vettori riusati (che qualcuno
                    # ha gia' pagato): cosi' il prossimo riuso dice la verita'.
                    _salva_cache_voce(
                        embed_id,
                        texts,
                        arr,
                        _costo_testi_riusati(embed_id, riusati, texts) + (time.time() - t0),
                    )
                    log.info(
                        "   [%s] Embedding riusato per %d/%d testi (stessi testi, "
                        "stesso modello): ricalcolati solo i %d nuovi.",
                        context,
                        len(riusati),
                        len(texts),
                        len(mancanti),
                    )
                    return arr

    return _embed_list_and_save(embed_fn, texts, context)


# =====================================================================
# EMBEDDING + QUALITÀ SEGNALE (blocco condiviso tra i due flussi)
# =====================================================================
def _embed_and_report(
    slide_texts: Sequence[str],
    blocks: Sequence[dict[str, Any]],
    total_slides: int,
    embed_fn: EmbedFn,
    context: str,
) -> tuple[np.ndarray, dict[str, float]] | None:
    """Embedding slide+blocchi, cosine (B, N) e report di qualità del segnale.

    Blocco condiviso dal flusso ordinato: embeddare
    i testi e calcolare il report è identico nei due casi, cambia solo il
    prefisso dei log. Restituisce ``(sim, report)`` oppure None in caso di
    errore (il chiamante ripiega).
    """
    slide_clean = [_clean_slide_text(t) for t in slide_texts[:total_slides]]
    block_texts = [str(b["text"]) for b in blocks]

    try:
        slide_emb = _embed_list(embed_fn, slide_clean, context)
        block_emb = _embed_list(embed_fn, block_texts, context)
    except Exception as e:  # noqa: BLE001 - embed_fn è iniettabile/esterno
        log.warning("   [%s] Errore durante l'embedding: %s", context, e)
        return None

    if slide_emb.shape[0] != total_slides or block_emb.shape[0] != len(blocks):
        log.warning("   [%s] Dimensioni embedding inattese.", context)
        return None

    sim = block_emb @ slide_emb.T  # (B, N) cosine
    # Un embedding non finito (cache iniettata, output ONNX rotto) dava un
    # `sim` con NaN: `argmax` sceglieva il primo NaN e i guard-rail dichiaravano
    # concordanza 1.0 (allineamento perfetto) su un segnale inutilizzabile.
    if not np.isfinite(sim).all():
        log.warning("   [%s] Similarita' non finita: ripiego senza allineamento.", context)
        return None
    return sim, signal_quality_report(sim, slide_emb)


# =====================================================================
# NORMALIZZAZIONE PER-SLIDE (z-score sul proprio baseline)
# =====================================================================
def zscore_matrix(sim: np.ndarray) -> np.ndarray:
    """
    Standardizza ogni colonna (slide) rispetto al proprio andamento temporale.

    Trasforma la similarità assoluta in "quanto questo blocco è un picco per
    quella slide": una slide riassuntiva con similarità uniformemente alta su
    tutto l'audio (che "catturerebbe" metà narrazione) scende a ~0 e non
    domina più la DP. Colonna costante (std=0) → 0 (neutra).
    """
    m = np.array(sim, dtype=np.float64, copy=True)
    # Nessuna NaN/inf: `maschera=std<soglia` e' False per nan e `np.argmax`
    # sceglierebbe la slide NaN. Pulisci come `competition_matrix`.
    if not np.isfinite(m).all():
        np.copyto(m, 0.0, where=~np.isfinite(m))
    std = m.std(axis=0)
    # Soglia assoluta (non 1e-9): una colonna quasi-costante (segnaposto OCR,
    # OCR illeggibile) ha std dell'ordine di 1e-3 e la divisione gonfiava il
    # rumore. Una colonna con picchi reali ha std >= ~4e-3 e resta attiva.
    soglia = 2e-3
    maschera = std < soglia
    std_safe = np.where(maschera, 1.0, std)
    out = (m - m.mean(axis=0)) / std_safe
    out[:, maschera] = 0.0
    return cast(np.ndarray, out)


def _mean_pair_scores(
    sim: np.ndarray,
    sim_norm: np.ndarray,
    pairs: Sequence[tuple[int, int]],
) -> tuple[float, float]:
    """Media dei punteggi (cosine grezza, z-score) sui blocchi assegnati.

    Le due scale misurano cose diverse:

    - cosine grezza: ha una baseline altissima (~0.84 tra due testi italiani
      qualsiasi) e NON distingue un allineamento giusto da slide mescolate
      (misurato: 0.80-0.88 in entrambi i casi). Il valore assoluto non contiene
      informazione sull'allineamento.
    - z-score per-slide (la stessa matrice usata dal posizionamento): quanto
      ogni blocco è un PICCO per la slide a cui è stato assegnato. Sui dati
      reali separa 0.61-0.75 (ordine giusto) da <=0.43 (mescolate, invertite,
      non correlate) e 0.006 (slide quasi-duplicate).

    Returns:
        ``(avg_sim, avg_z)``; ``(0.0, 0.0)`` se non c'è alcuna coppia.
    """
    if not pairs:
        return 0.0, 0.0
    raw = sum(float(sim[blk, sld]) for blk, sld in pairs) / len(pairs)
    z = sum(float(sim_norm[blk, sld]) for blk, sld in pairs) / len(pairs)
    return raw, z


def segment_verdict(
    sim: np.ndarray,
    shown: Sequence[int] | None = None,
) -> list[dict[str, float | int]]:
    """Giudizio "best slide" per segmento, con la STESSA normalizzazione
    del pipeline (z-score per-slide), non la cosine grezza.

    Su una slide-riepilogo con similarita' uniformemente alta su tutto
    l'audio la cosine grezza la dichiarerebbe "best" per quasi ogni
    segmento (falso disallineamento), mentre lo z-score la rende neutra
    e lascia emergere i picchi locali delle slide reali.

    Args:
        sim: matrice (B, N) di similarita' coseno (righe = segmenti).
        shown: slide mostrata per ogni riga (1-based, opzionale): usata
            per calcolare `rank` della slide realmente a schermo.

    Returns:
        Lista (una per segmento) con:
            best:    slide piu' probabile per z-score
            best_z:  valore z del best
            shown_z: valore z della slide mostrata
            rank:    posizione della slide mostrata nella riga (1 = migliore)
    """
    z = zscore_matrix(sim)
    verdicts: list[dict[str, float | int]] = []
    for i, row in enumerate(z):
        best = int(np.argmax(row)) + 1
        best_z = float(row.max())
        try:
            shown_slide = int(shown[i]) if shown is not None else best
        except (TypeError, ValueError, IndexError):
            shown_slide = best
        # `shown` e' 1-based e puo' venire da un report sporco: 0 leggerebbe
        # l'ultima riga per errore e un numero fuori dal deck solleverebbe
        # IndexError, buttando via il verdetto dell'intero segmento.
        if not 1 <= shown_slide <= z.shape[1]:
            shown_slide = best
        shown_z = float(row[shown_slide - 1])
        rank = int((row > row[shown_slide - 1]).sum()) + 1
        verdicts.append({"best": best, "best_z": best_z, "shown_z": shown_z, "rank": rank})
    return verdicts


# =====================================================================
# COMPETIZIONE SOFTMAX TRA SLIDE (per blocco)
# =====================================================================
def competition_matrix(
    sim: np.ndarray,
    temperature: float = DEFAULT_SEMANTIC_TEMPERATURE,
) -> np.ndarray:
    """
    Normalizza la similarità riga per riga con una softmax sulle slide.

    Su un dato blocco, un valore pari a `sim[b, s]` conta quanto la slide `s`
    è migliore delle alternative in quel punto: così una slide-riepilogo con
    similarità uniformemente media su tutto l'audio non "cattura" metà della
    narrazione a scapito dei picchi locali delle altre slide.
    """
    m = np.array(sim, dtype=np.float64, copy=True)
    # Il vecchio guard azzerava solo il MASSIMO (mx), non la cella malata:
    # con un inf/NaN nella riga, `m - mx` dava NaN, `exp(NaN)` dava NaN e
    # l'intera riga diventava inutilizzabile. Si ripulisce la matrice, come
    # fa signal_quality_report prima di misurare il segnale.
    if not np.isfinite(m).all():
        np.copyto(m, 0.0, where=~np.isfinite(m))
    mx = m.max(axis=1, keepdims=True)
    # `max(nan, 1e-3)` restituisce nan in Python: la temperatura arrivava
    # dal .env e un valore non finito faceva esplodere la softmax.
    try:
        temp = float(temperature)
    except (TypeError, ValueError, OverflowError):
        temp = 1e-3
    temp = temp if math.isfinite(temp) and temp > 0 else 1e-3
    e = np.exp((m - mx) / temp)
    return cast(np.ndarray, e / e.sum(axis=1, keepdims=True))


# =====================================================================
# GUARD-RAILS: QUALITÀ DEL SEGNALE (rileva audio che non segue le slide)
# =====================================================================
def signal_quality_report(
    sim: np.ndarray,
    slide_emb: np.ndarray | None = None,
    duplicate_threshold: float = 0.6,
) -> dict[str, float]:
    """
    Misure di qualità del segnale per il guard-rail anti-disallineamento.

    - concordance: frazione di coppie di slide (i<j) il cui picco di
      similarità nel parlato arriva in ordine crescente. 1.0 = l'audio segue
      l'ordine delle slide (flusso slide-derivate); ~0.5 = ordine casuale
      (slide indipendenti dalla stessa fonte).
    - confusability: frazione di coppie di slide quasi-duplicati, indice di
      quanto il tema unico rende debole la discriminazione. Il confronto è
      fatto sugli embedding CENTRATI (vedi `_centered`): con la cosine grezza
      la misura non significa nulla.
    """
    _, N = sim.shape
    if not np.isfinite(sim).all():
        # Con un NaN, `argmax` lo sceglie come picco e ogni coppia risulta in
        # ordine: concordanza 1.0 su dati sporchi. Meglio dichiarare segnale
        # debole (0.0), così `weak_signal` avvisa invece di rassicurare.
        return {"concordance": 0.0, "confusability": 1.0}
    peaks = [int(np.argmax(sim[:, s])) for s in range(N)]
    concord = 0
    for i in range(N):
        for j in range(i + 1, N):
            if peaks[i] < peaks[j]:
                concord += 1
    total_pairs = N * (N - 1) / 2.0
    concordance = concord / total_pairs if total_pairs else 1.0

    return {
        "concordance": concordance,
        "confusability": confusability_slides(slide_emb, duplicate_threshold),
    }


def confusability_slides(
    slide_emb: np.ndarray | None, duplicate_threshold: float = 0.6
) -> float:
    """Frazione di coppie di slide quasi-duplicati (slide vs slide).

    Misura solo sulle slide: non serve l'audio, quindi si puo' calcolare anche
    quando i blocchi non sono stati embeddati (tutti i cambi di slide ancorati).
    """
    if slide_emb is None or slide_emb.ndim != 2:
        return 0.0
    if not np.isfinite(slide_emb).all():
        # Non fabbricare "0 duplicati" da vettori NaN: le norme non valgono
        # `_CENTRO_NULLO` e il confronto con la soglia e' sempre falso.
        return 1.0
    N = slide_emb.shape[0]
    if N < 2:
        return 0.0
    s2s, senza_direzione = _centered(slide_emb)
    coppie = N * (N - 1) // 2
    duplicati = sum(
        1
        for i in range(N)
        for j in range(i + 1, N)
        if senza_direzione[i]
        or senza_direzione[j]
        or float(s2s[i, j]) > duplicate_threshold
    )
    return duplicati / coppie if coppie else 0.0


# Sotto questa norma un embedding centrato è nullo: la slide coincide con la
# media delle altre, quindi non ha una direzione propria.
_CENTRO_NULLO = 1e-9


def _centered(vectors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Matrice di cosine sugli embedding CENTRATI, e flag delle slide senza direzione.

    Perché centrare. La cosine grezza di un modello come multilingual-e5-large
    ha un basale altissimo e costante: misurata sul deck reale (7 slide, un
    podcast di 24 minuti) due slide diverse stanno a 0.85-0.91, ma anche "Il
    gatto dorme sul divano" e "L'Illusione della Telepatia" stanno a 0.88-0.92.
    Su una scala del genere una soglia a 0.6 dichiara duplicate TUTTE le coppie
    di qualsiasi deck: `confusability` valeva 1.0 sempre, e la sua soglia in
    `weak_signal` non poteva mai dire "no". Non era una misura, era una
    costante — e il riepilogo la leggeva come "slide confondibili" e accusava
    il deck dell'utente.

    Centrando (togliendo la media, cioè la direzione "testo italiano
    generico") rimane quello che distingue davvero. Sullo stesso deck: da
    0.878 a -0.002 fra slide, con il testo fuori tema a -0.295, e zero coppie
    oltre la soglia. Le slide erano sempre state diverse.

    Le slide senza direzione propria (identiche alla media) restano duplicate
    di tutto, e vengono segnalate: sono il caso in cui il centro non cancella
    informazione ma la dice.

    Returns:
        (matrice di cosine NxN, booleani "slide senza direzione propria")
    """
    centered = vectors - vectors.mean(axis=0, keepdims=True)
    norms = np.linalg.norm(centered, axis=1)
    senza_direzione = norms <= _CENTRO_NULLO
    sicuri = np.where(senza_direzione, 1.0, norms)
    unit = centered / sicuri[:, None]
    return unit @ unit.T, senza_direzione


def weak_signal(
    report: dict[str, float],
    min_concordance: float = 0.5,
    max_confusability: float = 0.5,
) -> bool:
    """True se il segnale è debole: l'audio non segue l'ordine delle slide.

    Gate primario: la concordanza dei picchi (l'audio segue l'ordine). La
    confondibilità tra slide è solo un aggravante: slide tematicamente simili
    sono normali nel flusso buono (derivate dal podcast), quindi da sole non
    devono far scattare l'avviso.
    """
    low_concordance = report["concordance"] < min_concordance
    confusable = report["confusability"] > max_confusability
    moderate_concordance = report["concordance"] < MODERATE_CONCORDANCE_THRESHOLD
    return low_concordance or (confusable and moderate_concordance)


# =====================================================================
# CANDIDATI DI INIZIO PER SLIDE
# =====================================================================
def build_candidates(
    num_blocks: int,
    total_slides: int,
    min_gap: int,
    blocks: Sequence[dict[str, Any]] | None = None,
    anchors: dict[int, float] | None = None,
) -> list[list[int]] | None:
    """
    Calcola per ogni slide gli indici di blocco di inizio ammessi.

    Default: tutti i blocchi in [lo, hi] con lo/hi che riservano abbastanza
    blocchi per le slide successive (`min_gap`). La Slide 1 è sempre il blocco 0.

    Se è disponibile un'ancona esatta per una slide (timestamp reale trovato
    deterministicamente), i candidati vengono ristretti al blocco più vicino
    (±1) per rispettare i segnali reali.

    Fra due ancore consecutive le slide intermedie vengono richiuste nei blocchi
    strettamente compresi fra le due: senza questo vincolo la DP può infilare
    cinque slide in due blocchi (una durata di 0.5s) se il contenuto di quei
    blocchi somiglia di più a una di loro. Il vincolo si applica solo quando è
    fattibile: se non c'è spazio si lascia la decisione alla DP e al pavimento
    anti-flicker, che sanno ancora spostare un confine libero.
    """
    cands: list[list[int]] = []
    times: np.ndarray | None = None
    anchor_block: dict[int, int] = {}
    for s in range(1, total_slides + 1):
        lo = (s - 1) * min_gap
        hi = num_blocks - 1 - (total_slides - s) * min_gap
        if hi < lo:
            return None
        unconstrained = list(range(lo, hi + 1))
        chosen = unconstrained
        if blocks and anchors and s in anchors:
            if times is None:
                times = np.array([float(b["time"]) for b in blocks], dtype=np.float64)
            k = int(np.argmin(np.abs(times - anchors[s])))
            anchor_block[s] = k
            constrained = [i for i in (k - 1, k, k + 1) if lo <= i <= hi]
            # Se nessuno dei tre blocchi è fattibile (l'ancora cade fuori dalla
            # finestra [lo, hi] imposta da `min_gap`) si usa il blocco fattibile
            # PIÙ VICINO all'ancora. Prima si rinunciava al vincolo
            # (`chosen = unconstrained`) e la DP poteva piazzare la slide ovunque, salvo
            # poi essere scavalcata dalla riga `timeline[s] = anchors[s]`:
            # ancora "rispettata" nel tempo ma segmento non monotono, cioè
            # violazione silenziosa.
            chosen = (
                sorted(set(constrained))
                if constrained
                else [min(max(k, lo), hi)]
            )
        cands.append(chosen)
    if cands:
        cands[0] = [0]
    if len(anchor_block) >= 2:
        # Due ancore troppo vicine per le slide intermedie non sono
        # rispettabili: spostarle ai blocchi fattibili piu' vicini faceva
        # fallire la DP con un generico "nessuna segmentazione valida".
        # Segnalare l'incompatibilita' e' piu' utile di un errore opaco.
        coppie = sorted(anchor_block.items())
        for (s1, k1), (s2, k2) in pairwise(coppie):
            if (s2 - s1) * min_gap > (k2 - k1):
                log.warning(
                    "   [Semantico] Ancore slide %d/%d incompatibili con la durata "
                    "minima (%d blocchi per %d slide): il vincolo fra ancore non "
                    "verra' applicato.",
                    s1,
                    s2,
                    k2 - k1,
                    s2 - s1,
                )
    if len(anchor_block) >= 2:
        narrowed = _close_anchor_gaps(cands, anchor_block, min_gap)
        if narrowed:
            log.debug(
                "   [Semantico] Vincolo fra ancore: %d slide non ancorate richiuste "
                "fra le ancore vicine.",
                narrowed,
            )
    return cands


def _close_anchor_gaps(
    cands: list[list[int]],
    anchor_block: Mapping[int, int],
    min_gap: int,
) -> int:
    """Richiude le slide non ancorate fra due ancore consecutive nei blocchi compresi.

    Una transizione annunciata a 300s e la successiva a 340s con quattro slide
    non ancorate in mezzo non possono significare "quattro slide in quaranta
    secondi": senza questo vincolo la similarità può assegnare a tutte e quattro
    lo stesso blocco e produrre segmenti di mezzo secondo, con confini che il
    pavimento anti-flicker non può spostare (entrambi i vicini sono ancorati).

    Non applica il vincolo quando i due ancore non hanno abbastanza blocchi
    intermedi: in quel caso la segnaletica è semplicemente incompatibile e
    stringere i candidati lascerebbe la slide senza opzioni, cioè peggio.

    Returns:
        Il numero di slide i cui candidati sono stati ristretti.
    """
    ordered = sorted(anchor_block)
    narrowed = 0
    for left, right in pairwise(ordered):
        lo, hi = anchor_block[left], anchor_block[right]
        # Stessa condizione del warning in `build_candidates`: se non c'e'
        # spazio per le slide intermedie con la durata minima, il vincolo
        # NON va applicato. Prima si usava solo `right - left`, quindi il
        # messaggio diceva "non verra' applicato" mentre i candidati venivano
        # comunque ristretti.
        if hi - lo < (right - left) * min_gap:
            continue
        for s in range(left + 1, right):
            inside = [k for k in cands[s - 1] if lo < k < hi]
            if inside and len(inside) < len(cands[s - 1]):
                cands[s - 1] = inside
                narrowed += 1
    return narrowed


# =====================================================================
# PROGRAMMAZIONE DINAMICA A SEGMENTI MONOTONI
# =====================================================================
def monotonic_alignment(
    sim: np.ndarray,
    candidates: list[list[int]],
    min_gap: int = 1,
) -> list[int] | None:
    """
    Segmenta i blocchi in `N` segmenti monotoni (uno per slide) massimizzando
    la similarità totale, con l'accelerazione del massimo cumulativo (running
    maximum) → O(N·B).

    Args:
        sim: matrice (B, N) di similarità coseno blocco x slide.
        candidates: candidates[s] = indici di blocco di inizio ammessi per la
                    slide s (0-based). candidates[0] deve essere [0].
        min_gap: numero minimo di blocchi che separa due inizio consecutivi.

    Returns:
        Lista `starts` lunga N (indice blocco di inizio per slide 1..N),
        oppure None se non esiste una segmentazione valida.
    """
    B, N = sim.shape
    if len(candidates) != N or not candidates[0] or candidates[0][0] != 0:
        return None
    # two-pointer O(N·B) richiede `prev_cands`/`cur` ORDINATI crescenti:
    # `p` monotona salterebbe elementi su input non ordinato. Normalizza.
    candidates = [[0], *(sorted(set(candidates[s])) for s in range(1, N))]

    # prefix sums per slide: pref[s][x] = sum_{b<x} sim[b][s]
    pref = np.zeros((N, B + 1), dtype=np.float64)
    for s in range(N):
        pref[s, 1:] = np.cumsum(sim[:, s])

    dp: list[np.ndarray] = [np.array([0.0])]  # dp[s] parallelo a candidates[s]
    parents: list[list[int | None]] = [[None]]  # parents[s][j] = indice in candidates[s-1]

    for s in range(1, N):
        cur = candidates[s]
        if not cur:
            return None
        prev_cands = candidates[s - 1]
        prev_dp = dp[s - 1]
        pref_s = pref[s - 1]  # segmento della slide s viene valutato qui
        cur_dp = np.full(len(cur), -np.inf)
        cur_parent: list[int | None] = [None] * len(cur)

        best = -np.inf
        best_idx = -1
        p = 0
        for j, b in enumerate(cur):
            limit = b - min_gap
            while p < len(prev_cands) and prev_cands[p] <= limit:
                c = prev_cands[p]
                val = prev_dp[p] - pref_s[c]
                if val > best:
                    best = val
                    best_idx = p
                p += 1
            if best_idx != -1:
                cur_dp[j] = pref_s[b] + best
                cur_parent[j] = best_idx

        if not np.isfinite(cur_dp).any():
            return None
        dp.append(cur_dp)
        parents.append(cur_parent)

    # Segmento finale della slide N: [c, B)
    prev_cands = candidates[N - 1]
    prev_dp = dp[N - 1]
    prefN = pref[N - 1]
    best = -np.inf
    best_idx = -1
    for j, c in enumerate(prev_cands):
        val = prev_dp[j] + prefN[B] - prefN[c]
        if val > best:
            best = val
            best_idx = j
    if best_idx == -1:
        return None

    starts = [0] * N
    starts[N - 1] = prev_cands[best_idx]
    for s in range(N - 1, 0, -1):
        # `candidates[s]` e' ordinata e `starts[s]` viene da li': la ricerca
        # binaria evita di scorrerla tutta per N slide (era O(N·B)).
        j = bisect.bisect_left(candidates[s], starts[s])
        par = parents[s][j]
        if par is None:
            return None
        starts[s - 1] = candidates[s - 1][par]
    return starts


# =====================================================================
# TIMELINE SEMANTICA (pura: embedder iniettabile per i test)
# =====================================================================
def _min_gap_blocks(
    total_slides: int,
    n_blocks: int,
    min_slide_duration: float,
    window_seconds: float,
) -> int:
    """Numero minimo di blocchi per slide, con lo stesso metro in ogni catena.

    ``ceil`` e non ``int``: con una durata minima di 3s e finestre da 4s il
    rapporto è 0.75 e ``int`` lo tronca a 0 (poi corretto a 1 dalla ``max``),
    mentre il senso è "un blocco ogni tot secondi" e troncare un rapporto fra 0
    e 1 non dice nulla.

    Se il minimo dichiarato non entra nell'audio si scende al minimo
    rappresentabile (un blocco per slide): meglio una segmentazione grossolana
    che ``build_candidates`` a ``None`` con la diagnosi sbagliata ("mancano
    informazioni" invece di "il vincolo è più grande dell'audio"). I chiamanti
    hanno già verificato ``n_blocks >= total_slides``, quindi il risultato non
    scende sotto 1.

    La sincronizzazione vera e il confronto A/B fra trascrizioni devono usare
    questa stessa funzione: prima l'A/B usava ``int`` e un metro diverso,
    quindi con ``--semantic-min-duration`` non nullo confrontava due
    segmentazioni diverse (vedi ``TestBeamAbQuality``).
    """
    # `build_windows` clampa la finestra, ma i chiamanti potevano passare
    # l'opzione grezza (0 o NaN): qui faceva ZeroDivisionError/ValueError.
    if not math.isfinite(window_seconds) or window_seconds <= 0:
        window_seconds = 1.0
    # `min_slide_duration` non sanitizzato: math.ceil(NaN)->ValueError,
    # math.ceil(±inf)->OverflowError. Non finito/negativo -> 0.0 (no min-gap).
    if not math.isfinite(min_slide_duration) or min_slide_duration < 0:
        min_slide_duration = 0.0
    min_gap = max(1, math.ceil(min_slide_duration / window_seconds))
    if min_gap * total_slides > n_blocks:
        return max(1, n_blocks // total_slides)
    return min_gap


def _clamp_monotono(
    timeline: dict[int, float], anchor_slides: set[int], total_slides: int
) -> list[int]:
    """Clamp di monotonicita' + elenco delle ancore spostate dal clamp.

    Sposta in avanti i confini che non possono stare indietro (la monotonicita'
    e' obbligatoria) e dice QUALI ancore sono state spostate: un'ancora
    spostata in avanti dal clamp significa che la sua posizione e'
    incompatibile con quella delle slide precedenti, quindi il video non
    mostrera' la slide al timestamp pronunciato. Non e' silenzioso: va
    segnalato (analysis_sync.py ricontrolla la timeline).
    """
    # La slide 1 e' di norma a 0.0, ma un caller puo' passare una timeline
    # con un offset (override/analisi): partire da 0.0 permetterebbe alla
    # slide 2 di finire PRIMA della slide 1.
    prev_t = float(timeline.get(1, 0.0))
    displaced: list[int] = []
    for s in range(2, total_slides + 1):
        if s not in timeline:
            # timeline incompleta: ValueError pulito come `reconcile_timeline`,
            # non KeyError crudo. (`_clamp_monotono` e' chiamata prima.)
            raise ValueError(f"Slide {s} mancante dalla timeline. Timeline non valida.")
        cur = float(timeline[s])
        # `+0.5` SOLO se non-monotona; una slide gia' strettamente dopo non va
        # alzata (era `max(timeline[s], prev_t+0.5)` incondizionato).
        clamped = prev_t + 0.5 if cur <= prev_t else cur
        if s in anchor_slides and clamped > cur + 1e-6:
            displaced.append(s)
        timeline[s] = clamped
        prev_t = timeline[s]
    return displaced


def _timeline_solo_ancore(
    ancore: dict[int, float],
    total_slides: int,
    total_duration: float,
    embed_fn: EmbedFn,
    slide_texts: Sequence[str],
    min_avg_z: float,
) -> dict[int, float] | None:
    """Timeline quando OGNI cambio di slide e' annunciato a voce.

    La timeline e' la STESSA del percorso col motore embedding (le ancore
    sovrascrivono la DP), senza il costo di embeddare i blocchi: ~36s
    risparmiati su un podcast da 20 minuti, cioe' la voce che domina la
    sincronizzazione.

    Si perde la MISURA del segnale (picco medio, concordanza), non la
    sincronizzazione: il controllo che il parlato dopo l'annuncio parli
    davvero della slide annunciata resta (e' un'altra catena, molto piu'
    piccola: le slide e gli estratti).
    """
    timeline: dict[int, float] = {1: 0.0}
    for s in range(2, total_slides + 1):
        timeline[s] = float(ancore[s])
    displaced = _clamp_monotono(timeline, set(ancore), total_slides)
    if displaced:
        log.warning(
            "   [Semantico] Ancora/e spostata/e dal vincolo di monotonicita' "
            "(la slide non compare al timestamp pronunciato): %s. "
            "Verifica la timeline.",
            ", ".join(f"slide {s}" for s in displaced),
        )
    try:
        reconcile_timeline(timeline, total_slides, total_duration)
    except ValueError as e:
        log.warning("   [Semantico] Timeline non valida: %s", e)
        return None

    # La qualita' che si puo' ancora calcolare: solo fra slide (non serve
    # l'audio). Il picco medio e la concordanza chiedono i blocchi: senza
    # blocchi embeddati non esistono, e meglio dirlo che far finta.
    _LAST_QUALITY.clear()
    try:
        slide_emb = _embed_list(
            embed_fn,
            [_clean_slide_text(t) for t in slide_texts[:total_slides]],
            "Semantico",
        )
        _LAST_QUALITY.update(
            {"min_avg_z": min_avg_z, "confusability": confusability_slides(slide_emb)}
        )
    except Exception as e:  # noqa: BLE001 - embedding può fallire per molti motivi
        log.warning("   [Semantico] Embedding delle slide non riuscito: %s", e)

    log.info(
        "   [Semantico] Tutti i %d cambi di slide sono ancorati: i confini "
        "vengono dai tempi pronunciati (l'embedding dei blocchi non servirebbe).",
        total_slides - 1,
    )
    return timeline


def _ancore_valide(
    anchors: dict[int, float] | None,
    total_slides: int,
    total_duration: float,
) -> dict[int, float]:
    """Solo le ancore entro il deck e la durata dell'audio; avvisa gli scarti.

    Un "slide 15" su 14 pagine, o un tempo oltre la fine dell'audio, non e' un
    vincolo valido: romperebbe la riconciliazione (ValueError) con un
    messaggio fuorviante. L'avviso va dato SEMPRE, non solo nel ramo lento:
    prima esisteva solo li', quindi il percorso tutto-ancorato scartava le
    stesse ancore in silenzio.
    """
    if not anchors:
        return {}
    try:
        durata_valida = math.isfinite(float(total_duration)) and total_duration > 0
    except (TypeError, ValueError, OverflowError):
        durata_valida = False
    valide: dict[int, float] = {}
    for s, t in anchors.items():
        if isinstance(s, bool) or not isinstance(s, (int, float)):
            continue
        if isinstance(t, bool):
            continue
        try:
            s_f = float(s)
            t_f = float(t)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(s_f) or not math.isfinite(t_f):
            continue
        if int(s_f) != s_f:
            continue  # chiave slide non intera -> KeyError a valle
        slide = int(s_f)
        # `durata_valida` PRIMA del confronto: `t_f < total_duration` su una
        # durata non numerica solleva TypeError anche se durata_valida=False.
        if durata_valida and 2 <= slide <= total_slides and 0.0 <= t_f < float(total_duration):
            valide[slide] = t_f
    if len(valide) != len(anchors):
        log.warning(
            "   [Semantico] Scartate %d ancore fuori portata (indice slide fuori "
            "2..%d o tempo fuori [0, %.1fs)).",
            len(anchors) - len(valide),
            total_slides,
            total_duration if durata_valida else 0.0,
        )
    return valide


def _assigned_pairs(
    starts: Sequence[int],
    total_slides: int,
    num_blocks: int,
) -> list[tuple[int, int]]:
    """Coppie (blocco, slide) assegnate dalla DP, identiche nelle due catene.

    ``starts`` ha solo N elementi (indici 0..N-1): per s == total_slides il
    confine finale e' la fine dei blocchi, non ``starts[s]`` (che non esiste).
    """
    return [
        (blk, s - 1)
        for s in range(1, total_slides + 1)
        for blk in range(starts[s - 1], num_blocks if s == total_slides else starts[s])
    ]


def semantic_timeline_from_texts(
    slide_texts: Sequence[str],
    blocks: Sequence[dict[str, Any]],
    total_slides: int,
    total_duration: float,
    embed_fn: EmbedFn,
    options: SemanticOptions | None = None,
    anchors: dict[int, float] | None = None,
) -> dict[int, float] | None:
    """
    Costruisce la timeline semantica da slide e blocchi già pronti.

    Args:
        slide_texts: testi OCR delle slide.
        blocks: blocchi trascrizione con chiavi "time" e "text".
        total_slides: numero totale di slide.
        total_duration: durata audio in secondi.
        embed_fn: funzione testi -> matrice (N, dim) normalizzata.
        options: parametri di tuning (finestre, soglie, temperature); None = default.
        anchors: timestamp reali (slide -> sec) da rispettare.

    Returns:
        Timeline {slide: start_second} valida, oppure None.
    """
    opts = options or SemanticOptions()
    window_seconds = opts.window_seconds
    if not math.isfinite(window_seconds) or window_seconds <= 0:
        log.warning(
            "   [Semantico] Finestra %.1fs non valida: uso 1s (come build_windows).",
            window_seconds,
        )
        window_seconds = 1.0
    min_slide_duration = opts.min_slide_duration
    min_avg_z = opts.min_avg_z
    temperature = opts.temperature

    if total_slides < 2:
        log.warning("   [Semantico] Serve piu' di una slide per sincronizzare.")
        return None

    # Filtro unico, prima dei due rami (tutto ancorato / DP): cosi' l'avviso
    # sulle ancore fuori portata non dipende piu' da quale ramo venga preso.
    anchors = _ancore_valide(anchors, total_slides, total_duration)

    # --- Ancoraggio completo: i confini li dice il podcast, non il motore ---
    # Se OGNI cambio di slide e' annunciato a voce, la timeline la fa il
    # podcast: l'embed dei blocchi (300+ testi, ~36s misurati) non
    # posizionerebbe niente, perche' la timeline e' poi sovrascritta dalle
    # ancore. Il controllo che il parlato dopo l'annuncio parli davvero della
    # slide annunciata RESTA (e' un'altra catena, molto piu' piccola: le slide
    # e gli estratti). Non si rinuncia a nulla sulla timeline: e' la stessa,
    # costruita dagli stessi tempi.
    #
    # Questo ramo va PRIMA del controllo sui blocchi: con una trascrizione
    # breve i blocchi possono essere meno delle slide, ma se il relatore ha
    # annunciato OGNI transizione i tempi pronunciati bastano, e i blocchi non
    # servono (e' tutto cio' che `_timeline_solo_ancore` fa). Mettere il
    # controllo sui blocchi prima faceva fallire proprio il caso che il
    # percorso tutto-ancorato doveva risolvere.
    if anchors and len(anchors) == total_slides - 1:
        return _timeline_solo_ancore(
            anchors,
            total_slides,
            total_duration,
            embed_fn,
            slide_texts,
            min_avg_z,
        )

    if len(blocks) < total_slides:
        log.warning(
            "   [Semantico] %d blocchi < %d slide: segnale insufficiente.",
            len(blocks),
            total_slides,
        )
        return None

    embedded = _embed_and_report(slide_texts, blocks, total_slides, embed_fn, "Semantico")
    if embedded is None:
        return None
    sim, report = embedded

    # Guard-rail: segnale debole (es. slide generate dalla stessa fonte, non
    # dal podcast). Non blocca: avvisa che la sincronizzazione è inaffidabile
    # così l'utente può rigenerare la presentazione dal podcast.
    if weak_signal(report):
        _set_weak_signal()
        log.warning(
            "   [Semantico] AVVISO: segnale debole (concordanza picchi %.0f%%, "
            "slide confondibili %.0f%%). Il parlato potrebbe NON seguire "
            "l'ordine delle slide (es. slide generate dalla stessa fonte e non "
            "dal podcast): la sincronizzazione sarà inaffidabile. Rigenera la "
            "presentazione derivandola dal podcast per un allineamento 1:1.",
            report["concordance"] * 100,
            report["confusability"] * 100,
        )

    # Il minimo di durata per slide, in blocchi. Il calcolo (e il ripiego al
    # minimo rappresentabile) sta in `_min_gap_blocks`, condiviso con il
    # confronto A/B: due metri diversi renderebbero il confronto una misura
    # di un'altra segmentazione.
    _durata_min_nominale = min_slide_duration if math.isfinite(min_slide_duration) and min_slide_duration > 0 else 0.0
    _min_gap_nominale = max(1, math.ceil(_durata_min_nominale / window_seconds))
    min_gap = _min_gap_blocks(total_slides, len(blocks), min_slide_duration, window_seconds)
    if min_gap < _min_gap_nominale:
        log.warning(
            "   [Semantico] Minimo di durata %.1fs non compatibile con %d blocchi "
            "e %d slide: uso il minimo rappresentabile (1 blocco per slide).",
            min_slide_duration,
            len(blocks),
            total_slides,
        )

    candidates = build_candidates(
        len(blocks),
        total_slides,
        min_gap,
        blocks,
        anchors,
    )
    if candidates is None:
        log.warning("   [Semantico] Vincoli di segmentazione insoddisfacibili.")
        return None

    # Normalizzazione per-slide (z-score): la similarità assoluta di una slide
    # riassuntiva può essere uniformemente alta su tutto l'audio ("cattura"
    # metà narrazione). Lo z-score confronta ogni blocco col baseline della
    # propria slide: conta quanto il blocco è un PICCO per quella slide, non
    # la distanza assoluta. Le slide riassuntive uniformi scendono a ~0 e non
    # dominano più la DP.
    sim_norm = zscore_matrix(sim)

    # Competizione softmax per blocco: il posizionamento usa quanto ogni slide
    # è migliore delle alternative nel blocco, non la similarità assoluta.
    starts = monotonic_alignment(competition_matrix(sim_norm, temperature), candidates, min_gap)
    if starts is None:
        log.warning(
            "   [Semantico] Nessuna segmentazione valida trovata "
            "(sincronizzazione impossibile senza distribuzioni inventate)."
        )
        return None

    # --- Guardia di qualità: quanto i segmenti assegnati sono "picchi" ---
    # La cosine grezza non discrimina nulla (vedi _mean_pair_scores): si misura
    # la STESSA matrice normalizzata usata dal posizionamento. Una soglia sulla
    # scala grezza sarebbe qui un presidio finto: misurata su dati reali, anche
    # un testo senza senso dà 0.75 contro una slide e il parlato reale non scende
    # mai sotto 0.75, quindi una soglia a 0.10 non può mai scattare. Decide lo
    # z-score, che è libero da scala.
    # L'ultimo segmento conta quanto gli altri: ``starts`` ha solo N elementi
    # (indici 0..N-1), quindi per s == total_slides il confine finale e' la fine
    # dei blocchi, non ``starts[s]`` (che non esiste).
    pairs = _assigned_pairs(starts, total_slides, len(blocks))
    avg_sim, avg_z = _mean_pair_scores(sim, sim_norm, pairs)
    _LAST_QUALITY.clear()
    # `confusability` entra qui e non solo dentro il confronto A/B del beam:
    # è la CAUSA (quante slide si somigliano fra loro), mentre avg_z è solo il
    # sintomo. Senza questo campo un report senza beam automatico non aveva
    # modo di dire perché la fiducia era bassa, e la run da cui è nata la
    # modifica lo dimostra: quality con avg_z 0.36 e nessun accenno al 100% di
    # slide quasi duplicate.
    _LAST_QUALITY.update(
        {
            "avg_sim": avg_sim,
            "avg_z": avg_z,
            "min_avg_z": min_avg_z,
            "confusability": float(report.get("confusability", 0.0)),
            "concordance": float(report.get("concordance", 0.0)),
        }
    )

    if avg_z < min_avg_z:
        # Segnale, NON verdetto: un picco medio basso dice "allineamento
        # dubbio", non "allineamento assente". Fermarsi qui (come faceva la
        # guardia sulla scala grezza) scarterebbe timeline che ancore e
        # raffinamento possono ancora correggere; il valore alimenta invece
        # il gate --strict-sync e il riepilogo finale.
        _set_weak_signal()
        # Tre decimali, non due: la soglia e i valori che la sfiorano (0.445
        # contro 0.450, caso reale) stampati a due decimali diventano
        # "0.45 < 0.45", un avviso che si contraddice da solo. Il numero deve
        # essere leggibile proprio nel caso limite, che è quello che scatta.
        log.warning(
            "   [Semantico] AVVISO: allineamento a bassa fiducia (picco medio "
            "normalizzato %.3f < %.3f). Il parlato di alcuni segmenti somiglia "
            "poco alla propria slide: la timeline viene usata comunque, ma va "
            "verificata (i confini senza ancora sono stime).",
            avg_z,
            min_avg_z,
        )

    timeline: dict[int, float] = {1: 0.0}
    for s in range(2, total_slides + 1):
        block = blocks[starts[s - 1]]
        timeline[s] = float(block.get("first_time", block["time"]))

    # --- Refinamento a livello di parola ---
    # Il blocco di inizio è quantizzato a `window_seconds` secondi (es. 4s).
    # Senza ancora, la slide parte dal primo timestamp reale di parola del
    # blocco (non dall'inizio finestra). Se lo speaker ha detto esplicitamente
    # "slide N" al tempo T, la slide deve comparire esattamente in quel momento
    # (T è già verificato essere entro ±1 blocco dall'inizio scelto). La
    # monotonicità viene preservata con un piccolo margine di sicurezza.
    # Le ancore sono gia' state filtrate all'ingresso da `_ancore_valide`: qui
    # restano solo quelle applicabili alla timeline.
    if anchors:
        for s in anchors:
            if s > 1:
                timeline[s] = float(anchors[s])
    anchor_slides = set(anchors) if anchors else set()
    displaced = _clamp_monotono(timeline, anchor_slides, total_slides)
    if displaced:
        log.warning(
            "   [Semantico] Ancora/e spostata/e dal vincolo di monotonicità "
            "(la slide non compare al timestamp pronunciato): %s. "
            "Verifica la timeline.",
            ", ".join(f"slide {s}" for s in displaced),
        )

    try:
        reconcile_timeline(timeline, total_slides, total_duration)
    except ValueError as e:
        log.warning("   [Semantico] Timeline non valida: %s", e)
        return None

    log.info(
        "   [Semantico] Timeline semantica generata (picco medio normalizzato "
        "%.3f, cosine media %.3f, blocchi: %d).",
        avg_z,
        avg_sim,
        len(blocks),
    )
    return timeline


# =====================================================================
# ORCHESTRATORE (da main.py): parole Whisper -> timeline
# =====================================================================
def semantic_timeline_from_words(
    slide_texts: list[str],
    words_raw: list[Word],
    total_slides: int,
    total_duration: float,
    options: SemanticOptions | None = None,
    anchors: dict[int, float] | None = None,
) -> dict[int, float] | None:
    """
    Pipeline completa della sincronizzazione semantica:

      1. blocchi temporali dalla trascrizione raw
      2. caricamento modello fastembed (con cache locale e fallback automatico
         sul modello alternativo se il principale non si carica), PIGRO: se i
         vettori sono gia' tutti in cache il modello non viene aperto
      3. timeline semantica validata

    Se manca fastembed o nessun modello si carica (es. primo avvio senza rete)
    e la cache non basta, restituisce None senza interrompere: il chiamante
    interrompe con avviso.
    """
    opts = options or SemanticOptions()
    log.info("   Sincronizzazione semantica: embedding slide-trascrizione...")

    blocks = build_semantic_blocks(words_raw, total_duration, opts.window_seconds)
    # con OGNI transizione annunciata i blocchi non servono: la timeline viene
    # dai soli tempi delle ancore (vedi `_timeline_solo_ancore`). Non fermarsi
    # qui anche se la trascrizione e' troppo breve per riempire le slide.
    valide = _ancore_valide(anchors, total_slides, total_duration)
    tutto_ancorato = bool(valide) and len(valide) == total_slides - 1
    if not tutto_ancorato and len(blocks) < total_slides:
        log.warning(
            "   [Semantico] Blocchi trascrizione insufficienti (%d < %d slide).",
            len(blocks),
            total_slides,
        )
        return None

    # EmbedFn PIGRO: la sessione ONNX (2,1 GB, ~3,7 s) serve solo se qualche
    # vettore manca davvero dalla cache. Su un rilancio identico non ne manca
    # nessuno, e prima il modello si caricava lo stesso (vedi `_EmbedFnPigro`).
    embed_fn = _embed_fn_pigro(opts)
    return semantic_timeline_from_texts(
        slide_texts,
        blocks,
        total_slides,
        total_duration,
        embed_fn,
        options=opts,
        anchors=anchors,
    )


def alignment_quality_from_words(
    slide_texts: list[str],
    words_raw: list[Word],
    total_slides: int,
    total_duration: float,
    options: SemanticOptions | None = None,
    anchors: dict[int, float] | None = None,
    embed_fn: EmbedFn | None = None,
) -> dict[str, float] | None:
    """Qualità del segnale di allineamento per UNA trascrizione, senza effetti.

    Serve a confrontare due trascrizioni dello STESSO audio (es. decodifica
    veloce contro accurata): la qualità della pipeline è misurata sui blocchi
    che la DP ha assegnato alle slide, quindi le due trascrizioni vanno
    allineate entrambe allo stesso modo, altrimenti il confronto misurerebbe
    anche le differenze di segmentazione. Esegue quindi la stessa catena
    (blocchi -> embedding -> z-score per slide -> competizione -> DP -> media
    dei picchi) e restituisce le stesse voci di ``last_quality()``, più il
    contesto del segnale (``concordance``/``confusability``).

    A differenza di ``semantic_timeline_from_words`` NON tocca la timeline,
    il flag di segnale debole né ``last_quality()``: è una misura, non una
    decisione. L'uguaglianza col metro della sincronizzazione vera è fissata da
    un test (`test_sync.TestBeamAbQuality`), così le due catene non possono
    divergere in silenzio.

    Returns:
        ``{"avg_sim", "avg_z", "concordance", "confusability", "blocks"}``
        oppure None se il segnale non basta (blocchi insufficienti, modello
        non caricabile, nessuna segmentazione valida).
    """
    opts = options or SemanticOptions()
    blocks = build_semantic_blocks(words_raw, total_duration, opts.window_seconds)
    if len(blocks) < total_slides:
        return None

    if embed_fn is None:
        model = _load_embed_model(
            opts.model_name or DEFAULT_EMBEDDING_MODEL,
            opts.cache_dir or DEFAULT_EMBEDDING_CACHE_DIR,
            alternate_name=opts.alternate_model_name or DEFAULT_EMBEDDING_MODEL_ALTERNATE,
        )
        if model is None:
            return None
        embed_fn = _make_embed_fn(model)

    embedded = _embed_and_report(slide_texts, blocks, total_slides, embed_fn, "Confronto trascrizioni")
    if embedded is None:
        return None
    sim, report = embedded

    min_gap = _min_gap_blocks(
        total_slides, len(blocks), opts.min_slide_duration, opts.window_seconds
    )
    # Stesso filtro della sync vera: qui prima le ancore fuori portata entravano
    # in `build_candidates` senza avviso, e le due catene potevano dividersi.
    anchors = _ancore_valide(anchors, total_slides, total_duration)
    candidates = build_candidates(len(blocks), total_slides, min_gap, blocks, anchors)
    if candidates is None:
        return None
    sim_norm = zscore_matrix(sim)
    starts = monotonic_alignment(competition_matrix(sim_norm, opts.temperature), candidates, min_gap)
    if starts is None:
        return None

    # L'ultimo segmento conta quanto gli altri: ``starts`` ha solo N elementi
    # (indici 0..N-1), quindi per s == total_slides il confine finale e' la fine
    # dei blocchi, non ``starts[s]`` (che non esiste).
    pairs = _assigned_pairs(starts, total_slides, len(blocks))
    avg_sim, avg_z = _mean_pair_scores(sim, sim_norm, pairs)
    return {
        "avg_sim": avg_sim,
        "avg_z": avg_z,
        "concordance": float(report.get("concordance", 0.0)),
        "confusability": float(report.get("confusability", 0.0)),
        "blocks": float(len(blocks)),
    }


# =====================================================================
# VERIFICA DETERMINISTICA DEL MAPPING ANCORE (offset numerazione parlata)
# =====================================================================
def _lis_positions(values: Sequence[int]) -> list[int]:
    """Indici di una sotto-sequenza STRETTAMENTE crescente di ``values``
    (Longest Increasing Subsequence), in ordine di indice crescente.

    Usata per scartare gli outlier da una mappa "slide parlata -> slide del PDF"
    dedotta dal contenuto: un valore fuori sequenza (es. un'ancora di chiusura
    il cui parlato somiglia a più slide) rompe la monotonia e va escluso.
    """
    n = len(values)
    if n == 0:
        return []
    tails: list[int] = []
    tails_idx: list[int] = []
    prev = [-1] * n
    for i, v in enumerate(values):
        pos = bisect.bisect_left(tails, v)
        if pos > 0:
            prev[i] = tails_idx[pos - 1]
        if pos == len(tails):
            tails.append(v)
            tails_idx.append(i)
        else:
            tails[pos] = v
            tails_idx[pos] = i
    order: list[int] = []
    k = tails_idx[-1]
    while k != -1:
        order.append(k)
        k = prev[k]
    order.reverse()
    return order


# ---------------------------------------------------------------------
# Un'ancora è "non confermata" solo se il margine supera il rumore
# ---------------------------------------------------------------------
# Il confronto fra il parlato dopo "slide N" e le pagine è un argmax su
# similarità che, su un deck monotematico, stanno tutte nella stessa banda. Sul
# run del 17/10 le 12 slide stavano fra 0.840 e 0.888 e la pagina sbagliata
# batteva quella annunciata di 0.004: trattare quel margine come una
# contraddizione manda a rivedere un video che il frame check ha verificato
# 12/12, con le ancore pronunciate come unico vincolo (nessun tempo stimato).
#
# La soglia si misura sulla dispersione delle similarità della STESSA ancora
# (MAD x 1.4826, la stessa unità di REFINE_STABILITY_SIGMA), con un pavimento
# assoluto: senza pavimento un deck di pagine quasi identiche avrebbe
# dispersione ~0 e qualsiasi rumore passerebbe per segnale.
ANCHOR_CONFIRM_SIGMA = 1.5
ANCHOR_CONFIRM_MIN_MARGIN = 0.01


def _anchor_margin_threshold(sims: np.ndarray) -> float:
    """Quanto deve battere la pagina migliore per essere una contraddizione vera.

    ``sims`` sono le similarità della stessa finestra di parlato con TUTTE le
    slide: la loro dispersione è il rumore di quella decisione, non una
    costante presa altrove (stessa scelta di ``REFINE_STABILITY_SIGMA``).
    """
    median = float(np.median(sims))
    scatter = 1.4826 * float(np.median(np.abs(sims - median)))
    return max(ANCHOR_CONFIRM_MIN_MARGIN, ANCHOR_CONFIRM_SIGMA * scatter)


def verify_anchor_mapping_embedding(
    slide_texts: Sequence[str],
    words_raw: Sequence[Word],
    anchors: dict[int, float],
    total_slides: int,
    window_seconds: float = 40.0,
    options: SemanticOptions | None = None,
    embed_fn: EmbedFn | None = None,
    report: dict[str, Any] | None = None,
) -> dict[int, float] | None:
    """Corregge la numerazione parlata sistematicamente sfasata usando gli
    embeddings locali.

    ``report`` (opzionale): se fornito, riceve

    - ``{"suspicious": bool}`` — True quando l'euristica ha visto almeno un'ancora
      il cui contenuto NON conferma il numero parlato ma non può correggere in
      modo affidabile (offset misti senza run correggibile, offset uniforme fuori
      range, ...). Il chiamante lo riporta nel report e nel riepilogo (ancore
      sospette da controllare a mano).
    - ``{"unconfirmed": [{"slide", "time", "points_to"}]}`` — le ancore che il
      PARLATO non conferma: subito dopo l'annuncio il testo somiglia di più a
      un'altra slide del PDF. Non è un errore (il bridge verso la slide
      successiva è normale) ma è l'unico indizio per distinguere un numero
      parlato sbagliato da un semplice ponte: restava nei log, ora resta
      sull'artefatto e nel riepilogo. Un margine dentro il rumore NON finisce
      qui: è un near-miss, non una contraddizione (vedi ``weak_margin``).
    - ``{"weak_margin": [{"slide", "time", "points_to", "margin"}]}`` — ancore
      in cui la pagina "migliore" batte quella annunciata di meno della
      dispersione delle similarità della stessa finestra: la scelta è dentro il
      rumore del motore, quindi non è un dubbio e non entra nelle derive (un
      offset nato dal rumore non deve correggere la numerazione). Restano qui
      per l'ispezione.

    Se lo speaker numera le slide escludendo la copertina (dice "slide 1"
    mostrando la slide 2 del PDF), TUTTI i riferimenti sono sfasati dello
    stesso offset. Per ogni ancora "slide N" si legge il testo audio nella
    finestra successiva e si trova la slide del PDF semanticamente più vicina:
    se lo spostamento ``slide_dx - N`` è lo STESSO per tutte le ancore
    (offset coerente), lo si applica a tutte e si restituisce il mapping
    corretto. Se l'offset non è univoco o è zero, restituisce None (il
    chiamante ripiega sulle ancore originali).

    Gestisce anche l'offset PARZIALE (a gradino): se la numerazione è
    allineata per le prime ancore e poi slitta di una costante per le
    successive (es. il podcast salta una slide del PDF a metà narrazione e
    dice "slide 7" mostrando la slide 8), gli offset misti farebbero fallire
    la verifica uniforme: si corregge allora SOLO il tratto sfasato (run
    contigua di ancore con lo stesso offset non-zero, almeno 2 ancore),
    mantenendo intatte le ancore già allineate.

    Gestisce infine il DRIFT PROGRESSIVO: quando la numerazione parlata si
    allontana via via dal PDF (es. il podcast ha meno slide del PDF: "slide 3"
    mostra la 4, più avanti "slide 6" mostra la 9), gli offset non costanti
    formano più run e le regole precedenti rinunciano. Se ALMENO 2 ancore sono
    contraddette dal parlato si adotta allora la slide del PDF più simile
    ("best") di ogni ancora, tenendo la sola sotto-sequenza monotona crescente
    (LIS) per scartare gli outlier: correzione deterministica. Due
    ancore che il contenuto manda sulla STESSA slide senza salti all'indietro
    sono invece ambiguità reale, non drift: niente correzione.

    ``embed_fn`` è iniettabile (stessa convenzione di ``semantic_timeline_from_texts``):
    nei test si passa un embedder finto, in produzione arriva un `_EmbedFnPigro`,
    che carica il modello fastembed locale solo se qualche vettore manca dalla
    cache (un rilancio identico non apre il modello).

    Returns:
        Ancora corretta {slide_pdf: tempo} oppure None se non c'è un offset
        sistematico rilevabile in modo affidabile.
    """
    def _done(value: dict[int, float] | None, suspicious: bool) -> dict[int, float] | None:
        """Imposta il report (se fornito) e restituisce il valore."""
        if report is not None:
            report["suspicious"] = suspicious
            report["unconfirmed"] = list(unconfirmed)
            report["weak_margin"] = list(weak_margin)
            report["disaccordo"] = disaccordo
        return value

    unconfirmed: list[dict[str, Any]] = []
    # Near-miss: il margine c'era, ma dentro il rumore del motore. Non sono
    # dubbi e non sono derive: restano sull'artefatto per l'ispezione.
    weak_margin: list[dict[str, Any]] = []
    # Come il contenuto contraddice le ancore: "uniforme" (tutte dalla stessa
    # parte: la numerazione e' davvero sfalsata) oppure "mista" (alcune sì,
    # altre no: e' il motore che non distingue, non la numerazione che
    # sbaglia). Sul run del 05/10 era "mista" e il messaggio diceva che la
    # numerazione non era uniforme: bug di significato, non di misura.
    disaccordo = ""

    if not words_raw or len(anchors) < 2:
        return _done(None, False)

    opts = options or SemanticOptions()
    if embed_fn is None:
        # Pigro: se le slide e gli estratti sono gia' in cache (rilancio
        # identico) il modello non si carica affatto. Se manca un vettore,
        # `_embed_list` lo carica e - se non c'e' - solleva: il `try` qui
        # sotto degrada come prima ("embedding slide non riuscito").
        embed_fn = _embed_fn_pigro(opts)

    slide_clean = [_clean_slide_text(t) for t in slide_texts[:total_slides]]
    try:
        slide_emb = _embed_list(embed_fn, slide_clean, "Ancore")
    except Exception as e:  # noqa: BLE001 - embedding può fallire per molti motivi
        log.warning("   [Ancore] Embedding slide non riuscito: %s", e)
        return _done(None, False)

    # Le finestre di parlato si raccolgono PRIMA di embeddare: una sola
    # chiamata (con la cache content-addressed) invece di una per ancora, che
    # veniva rifatta a ogni run. Se il batch fallisce si ripiega sul vecchio
    # comportamento per-ancora: un estratto illeggibile non deve far perdere
    # gli altri.
    estratte: list[tuple[int, float, str]] = []
    # L'indice dei timestamp si costruisce UNA volta: senza, ogni ancora
    # ripercorreva tutte le parole per ricostruire la lista dei tempi.
    indice_parole = TimeIndex(words_raw)
    for s, t in sorted(anchors.items(), key=lambda kv: kv[1]):
        excerpt = words_text_in_window(words_raw, t, t + window_seconds, index=indice_parole)
        if not excerpt:
            continue
        estratte.append((s, t, excerpt))

    excerpt_embs: np.ndarray | None = None
    if estratte:
        try:
            excerpt_embs = _embed_list(embed_fn, [e for _, _, e in estratte], "Ancore")
        except Exception as e:  # noqa: BLE001 - embedding può fallire per molti motivi
            log.warning("   [Ancore] Embedding del parlato in blocco non riuscito: %s", e)
            excerpt_embs = None
        if excerpt_embs is not None and excerpt_embs.shape[0] != len(estratte):
            log.warning(
                "   [Ancore] Embedding del parlato con forma inattesa (%d su %d): "
                "ricalcolo ogni ancora.",
                excerpt_embs.shape[0],
                len(estratte),
            )
            excerpt_embs = None

    pairs: list[tuple[int, float, int]] = []  # (slide parlata, tempo, offset)
    for i, (s, t, excerpt) in enumerate(estratte):
        if excerpt_embs is not None:
            excerpt_emb = excerpt_embs[i]
        else:
            try:
                excerpt_emb = embed_fn([excerpt])[0]
            except Exception as e:  # noqa: BLE001
                log.warning("   [Ancore] Embedding del parlato a %.1fs non riuscito: %s", t, e)
                continue
        sims = slide_emb @ excerpt_emb
        # Un'ancora che non puo' essere VERIFICATA non deve influenzare
        # l'inferenza: `sims` ha una riga per slide EMBEDDATA, non per slide
        # dichiarata. Con slide_texts piu' corti di total_slides, un'ancora
        # oltre quella lunghezza produceva un offset sempre negativo (best e'
        # comunque <= righe embeddate) che finiva nei pairs, in `unconfirmed`
        # e nella stima del derive.
        if not (1 <= s <= sims.shape[0]):
            continue
        # Con vettori non finiti `argmax` sceglie l'indice 0 e il margine e'
        # NaN: l'ancora veniva dichiarata "non confermata" e il mapping
        # sospetto su dati che non potevano dare alcun parere. Le ancore sono
        # vincoli esatti: se il contenuto non e' leggibile non si fa finta di
        # averle verificate, e soprattutto non si avvisa l'utente a vuoto.
        if not np.isfinite(sims).all():
            log.info(
                "   [Ancore] Similarita' non finita a %.1fs: lascio l'ancora "
                "pronunciata senza verificarla dal contenuto.",
                t,
            )
            continue
        best = int(np.argmax(sims)) + 1  # 1-based: slide del PDF più simile
        off = best - s
        # Con similarita' tutte nulle l'argmax e' un caso, non un parere:
        # l'ancora resta nei pairs (per non cambiare il conteggio del segnale)
        # ma NON propone uno spostamento.
        if float(np.max(sims)) <= 0.0:
            off = 0
        if off != 0:
            # Il margine è la distanza fra la pagina annunciata e la migliore:
            # va confrontato col rumore della STESSA finestra, perché su un deck
            # monotematico tutte le similarità stanno nella stessa banda (run del
            # 17/10: 0.8879 contro 0.8836, dispersione 0.0105 -> 0.4sigma).
            margin = float(sims[best - 1] - sims[s - 1])
            soglia = _anchor_margin_threshold(sims)
            if margin < soglia:
                weak_margin.append(
                    {
                        "slide": s,
                        "time": round(t, 1),
                        "points_to": best,
                        "margin": round(margin, 4),
                    }
                )
                # Dentro il rumore non c'è una contraddizione da dichiarare, e
                # nemmeno un offset da usare per correggere: un derive nato dal
                # rumore sposterebbe la numerazione di TUTTE le ancore.
                off = 0
        pairs.append((s, t, off))

    if weak_margin:
        log.info(
            "   [Ancore] Margine dentro il rumore per %s: la pagina migliore "
            "batte quella annunciata di meno di quanto il motore si muova da "
            "solo, quindi non è una contraddizione (resta in "
            ".cache/sync_report.json, anchors.weak_margin).",
            ", ".join(f"slide {u['slide']}" for u in weak_margin),
        )

    offsets = [off for _, _, off in pairs]
    # Ancore che il parlato NON conferma: subito dopo "passiamo alla slide N" il
    # testo somiglia spesso di più alla slide N+1 (il bridge è normale), quindi
    # è un indizio e non un verdetto. Resta sull'artefatto perché con molte
    # ancore inchiodate la sola misura di qualità del motore non distingue una
    # numerazione parlata sbagliata da un allineamento perfetto.
    unconfirmed[:] = [
        {"slide": s, "time": round(t, 1), "points_to": s + off}
        for s, t, off in pairs
        if off != 0
    ]
    if len(offsets) < 2:
        # Troppo poco segnale per un giudizio: non sospetto (evita falsi
        # allarmi quando la verifica non può valutare nulla).
        return _done(None, False)

    if any(off != 0 for off in offsets):
        disaccordo = "uniforme" if len(set(offsets)) == 1 else "mista"

    # 1) Offset UNIFORME su tutte le ancore (es. copertina esclusa): un
    #    segnale forte, correzione globale.
    if len(set(offsets)) == 1:
        offset = offsets[0]
        if offset == 0:
            # Tutte le ancore confermate dal contenuto: mapping coerente.
            return _done(None, False)

        # Prudenza massima: l'offset si applica SOLO se porta tutte le ancore a
        # slide valide del PDF. Un mapping parziale (qualche ancora fuori range)
        # significherebbe che l'offset non è coerente con l'intero set: niente
        # correzione, il chiamante ripiega sulle ancore originali. Il contenuto
        # però NON conferma la numerazione: resta sospetto.
        for s in anchors:
            if not 1 <= s + offset <= total_slides:
                return _done(None, True)

        corrected = {s + offset: t for s, t in anchors.items()}

        log.info(
            "   [Ancore] Offset sistematico %+d rilevato dagli embeddings: "
            "correggo la numerazione parlata su %d ancore.",
            offset,
            len(corrected),
        )
        return _done(corrected, False)

    # 2) Offset PARZIALE (a gradino): le ancore sono valutate in ordine
    #    temporale; si raggruppano le run contigue con lo stesso offset
    #    non-zero (le ancore allineate, offset 0, spezzano le run). Se esiste
    #    UN'UNICA run sfasata con almeno 2 ancore, lo sfasamento è sistematico
    #    nel suo tratto: si corregge solo quello, lasciando intatta la parte
    #    già allineata (es. "slide 7" che mostra la slide 8 perché il podcast
    #    salta una slide del PDF a metà narrazione).
    #
    #    Offsets misti = almeno un'ancora NON confermata dal contenuto: se non
    #    c'è una run correggibile (una sola ancora sfasata, drift a
    #    intermittenza) il mapping è AMBIGUO ma SOSPETTO: resta il segnale per
    #    il report e il riepilogo (da controllare a mano).
    runs: list[tuple[int, list[tuple[int, float]]]] = []  # (offset, ancore)
    ultimo_off: int | None = None
    for s, t, off in pairs:
        if off == 0:
            # Un'ancora CONFERMATA dal contenuto spezza la run: due ancore
            # sfasate separate da una confermata NON sono uno spostamento
            # continuo, e correggerle come tale sposta slide sbagliate.
            ultimo_off = None
            continue
        if ultimo_off == off and runs:
            runs[-1][1].append((s, t))
        else:
            runs.append((off, [(s, t)]))
        ultimo_off = off
    shifted_runs = [r for r in runs if len(r[1]) >= 2]
    if len(shifted_runs) != 1:
        # 3) Mapping per CONTENUTO (drift progressivo): la numerazione parlata
        #    può allontanarsi via via dal PDF (es. il podcast ha meno slide del
        #    PDF: "slide 3" mostra la 4 e più avanti "slide 6" mostra la 9), per
        #    cui gli offset NON sono costanti e formano più run: le regole
        #    precedenti (offset uniforme / singola run) rinunciano e si prova la
        #    correzione per contenuto. Il contenuto però è spesso già univoco: se
        #    ALMENO 2 ancore sono contraddette dal parlato, si adotta la slide
        #    "best" di ogni ancora tenendo la sola sotto-sequenza monotona
        #    crescente (LIS), che scarta gli outlier (es. l'ancora di chiusura
        #    il cui parlato somiglia a più slide).
        #    Due ancore che il contenuto manda sulla STESSA slide senza alcun
        #    salto all'indietro sono invece ambiguità reale, non drift: niente
        #    correzione (resta il sospetto nel report).
        ordered = sorted(pairs, key=lambda p: p[1])
        if sum(1 for _, _, off in ordered if off != 0) >= 2:
            best_seq = [s + off for s, _, off in ordered]
            descends = any(best_seq[i] < best_seq[i - 1] for i in range(1, len(best_seq)))
            has_duplicates = len(set(best_seq)) != len(best_seq)
            if not (has_duplicates and not descends):
                kept = set(_lis_positions(best_seq))
                # Un'ancora CONFERMATA dal contenuto (off==0) e' un fatto: la
                # LIS non la butta via per far stare un rimappo isolato.
                kept.update(i for i, (_, _, off) in enumerate(ordered) if off == 0)
                kept_ordinati = sorted(kept)
                kept_pairs = [ordered[i] for i in kept_ordinati]
                remaps = [
                    (spoken, spoken + off) for spoken, _, off in kept_pairs if off != 0
                ]
                corrected = {spoken + off: time for spoken, time, off in kept_pairs}
                # Una correzione che PERDE ancore non è una correzione: è il
                # contenuto che contraddice i numeri pronunciati in un modo che
                # questo codice non sa risolvere, e la sua reazione non può
                # essere buttare via la prova. Il numero parlato è un fatto; il
                # giudizio sull'embedding è un parere, e su un deck con OCR
                # illeggibile è un parere fatto a caso.
                #
                # Caso reale (04/10): 10 ancore perfette, slides 2..11 dette in
                # ordine. L'OCR della slide 3 era illeggibile, gli offset sono
                # diventati rumore, la LIS ne ha tenute 6 e la timeline è stata
                # ricostruita su un segnale piatto: la slide 1 durava 4 secondi.
                # Con questa guardia le 10 ancore sopravvivono.
                #
                # Tolleranza 1: perdere un'ancora è un giudizio legittimo
                # (un numero pronunciato male) e lascia un confine che il
                # chiamante dichiarerà come stimato nel report. Perderne diverse
                # significa che il contenuto non è usable per il mapping.
                if len(kept) < len(ordered) - 1:
                    # Due situazioni diverse dietro gli stessi numeri, e
                    # vanno dette in modo diverso.
                    if disaccordo == "mista":
                        # Non e' la numerazione a essere sfasata: e' il motore
                        # che non distingue le slide (deck monotema, pagine
                        # simili fra loro). Le ancore pronunciate restano
                        # valide e i tempi non cambiano; dirlo come "verifica
                        # il video" spingerebbe a riguardare un video che puo'
                        # essere corretto, e insegnerebbe a ignorare gli
                        # avvisi veri.
                        log.warning(
                            "   [Ancore] Il confronto col contenuto non ha "
                            "confermato %d ancore su %d, ma in modo NON "
                            "uniforme: alcune puntano a un'altra pagina, "
                            "altre confermano la propria. E' il segnale che il "
                            "motore fatica su questo deck (pagine simili fra "
                            "loro), non che la numerazione sia sbagliata.\n"
                            "   Non correggo niente e tengo tutte le ancore "
                            "pronunciate: i tempi restano quelli dichiarati "
                            "nel podcast, che sono la misura piu' affidabile "
                            "che abbiamo.",
                            len(ordered) - len(kept),
                            len(ordered),
                        )
                    else:
                        log.warning(
                            "   [Ancore] Il contenuto contraddice %d ancore su "
                            "%d IN MODO UNIFORME: e' il segnale che la "
                            "numerazione parlata e' davvero sfalsata.\n"
                            "   Non correggo niente e tengo tutte le ancore "
                            "pronunciate, quindi se il problema e' reale le "
                            "ancore rimandano a pagine sbagliate: verifica il "
                            "video.",
                            len(ordered) - len(kept),
                            len(ordered),
                        )
                    return _done(None, True)
                # La stessa regola del percorso deterministico: un rimappo
                # isolato e' quasi sempre il contenuto della slide SUCCESSIVA,
                # non uno spostamento della numerazione. Senza questo filtro
                # due offset isolati e discordi bastavano a riscrivere ancore
                # che il contenuto aveva invece confermato.
                accettati, _scartati = filter_anchor_remaps(
                    anchors, dict(remaps)
                )
                corrected = {
                    accettati.get(s, s): t for s, t, _off in kept_pairs
                }
                remaps = [
                    (s, accettati[s])
                    for s, _ in remaps
                    if s in accettati
                ]
                if (
                    len(remaps) >= 2
                    and len(corrected) == len(kept)
                    and set(corrected) != set(anchors)
                    and all(1 <= s <= total_slides for s in corrected)
                ):
                    log.info(
                        "   [Ancore] Drift progressivo corretto dagli embeddings: "
                        "%d ancore rimappate sul contenuto (%s).",
                        len(remaps),
                        ", ".join(f"slide {a} -> {b}" for a, b in remaps),
                    )
                    return _done(corrected, False)
        return _done(None, True)
    offset, run = shifted_runs[0]

    # Validità del rimappo: tutte le slide corrette dentro 1..total_slides,
    # nessuna collisione con le ancore non corrette e ordine temporale
    # crescente preservato (le ancore esplicite restano vincoli esatti).
    run_slides = {s for s, _ in run}
    corrected = {}
    for s, t in anchors.items():
        if s in run_slides:
            # `1 <` non `1 <=`: la slide PDF 1 non e' un confine rimappabile.
            if not 1 < s + offset <= total_slides:
                return _done(None, True)
            corrected[s + offset] = t
        else:
            corrected[s] = t
    if len(corrected) != len(anchors):
        return _done(None, True)
    seq = sorted(corrected.items(), key=lambda kv: kv[1])
    if any(seq[i][0] >= seq[i + 1][0] for i in range(len(seq) - 1)):
        return _done(None, True)

    log.info(
        "   [Ancore] Offset parziale %+d rilevato dagli embeddings su %d ancore "
        "(%s): correggo solo il tratto sfasato.",
        offset,
        len(run),
        ", ".join(str(s) for s, _ in run),
    )
    return _done(corrected, False)


# ---------------------------------------------------------------------
# ROBUSTEZZA DEL RAFFINAMENTO: il margine va misurato in unità di rumore
# ---------------------------------------------------------------------
# Il raffinamento sposta un confine quando un candidato "batte" quello attuale
# di un margine fisso (0.01). Misurato sul caso reale del 14/10 (slide 10, il
# confine stimato 40s in ritardo), quel margine è una frazione del rumore: nello
# stesso intorno in cui il confine viene deciso, la curva del punteggio ha
# deviazione standard 0.013 (±30s) / 0.019 (±45s) e le due decisioni discusse
# in due run consecutive valevano 0.021-0.023 e 0.054, cioè 1.6sigma e 4.1sigma. Un
# margine assoluto non può distinguere "questo candidato è meglio" da "questo
# punteggio si muove così da solo".
#
# Quindi la soglia si esprime in unità della dispersione MISURATA nella stessa
# finestra: spostare richiede `REFINE_STABILITY_SIGMA` volte il rumore locale.
# È diverso (ed è il motivo per cui non si alza il margine a 0.05): la banda
# 0.05-0.10 documentata in config.py è misurata su un'altra scala (`avg_z`),
# mentre qui il rumore viene misurato sulla scala della decisione che si sta
# prendendo. Sul caso reale questo respinge i margini da 1.8sigma senza buttare via
# le correzioni vere (che sono grandi, non piccole).
#
# La dispersione è un MAD (mediana degli scarti assoluti, x 1.4826 per parlare
# la stessa unità della deviazione standard) e non una deviazione standard. Il
# motivo è misurato: un gruppo di candidati degeneri — parlato che non somiglia
# a nessuna delle due slide, punteggio ~0 — gonfia la deviazione standard e fa
# rifiutare correzioni vere. Sul caso sintetico dei quattro temi la correzione
# giusta (2.0 contro 1.0, confine al punto in cui cambia l'argomento) vale
# 1.60sigma con la deviazione standard e 2.78sigma col MAD. Sul caso reale i due numeri
# quasi coincidono (0.53sigma contro 0.47sigma), quindi il MAD non indebolisce la
# soglia: toglie solo l'effetto dei candidati che non c'entrano.
REFINE_STABILITY_SIGMA = 2.0

# Quanto si allarga la finestra di contesto nella prova di stabilità: il
# candidato vincente deve vincere anche guardando più parlato ai due lati.
REFINE_PERTURBATION_SCALE = 1.5

# Diagnostica dell'ultimo raffinamento: quello che il punteggio ha saputo dire
# su ogni confine (margine, rumore, decisione). La chiave del dizionario è la
# CHIAVE DI LAVORO: il numero della slide nel caso normale, l'indice del
# segmento con ``by_index`` (riparazione guidata dai frame), dove la stessa
# slide puo' comparire due volte con ``--skip-slides`` e le due occorrenze non
# devono sovrascriversi. Il numero di slide da mostrare resta nel campo
# ``slide`` della voce, quindi la diagnostica visiva e' invariata nel caso
# normale. Accumula fra le chiamate della stessa run tenendo l'ULTIMA decisione
# per chiave, che e' quella applicata.
_REFINE_DIAGNOSTICS: dict[tuple[str, int], dict[str, object]] = {}
# Prima occorrenza di ogni slide nelle decisioni guidate per INDICE: con
# --skip-slides lo stesso numero puo' comparire piu' volte, e solo la prima
# puo' sostituire la stima generica registrata per numero di slide.
_REFINE_PRIMI_INDICI: dict[int, int] = {}


def refine_diagnostics() -> list[dict[str, object]]:
    """Decisioni del raffinamento confini, una per chiave di lavoro (elenco ordinato).

    Il campo ``slide`` di ogni voce e' SEMPRE il numero della slide (quello del
    segmento indicizzato quando la chiave e' un indice): e' la conversione da
    chiave interna a numero slide, fatta al momento della registrazione perche'
    qui i segmenti non sono disponibili. Il caso normale (``by_index=False``)
    restituisce quindi esattamente le voci di prima.

    Risponde a una domanda che prima non aveva risposta: *quali* confini la
    misura sostiene e quali no. Il riepilogo finale la usa per non presentare
    come misurate le slide il cui confine è solo stimato (margine sotto il
    rumore locale) — è il difetto che il progetto combatte da sempre.
    """
    return [dict(_REFINE_DIAGNOSTICS[s]) for s in sorted(_REFINE_DIAGNOSTICS)]


def reset_refine_diagnostics() -> None:
    """Azzera la diagnostica del raffinamento.

    Non e' un gancio di test: `main.py` la chiama all'inizio della
    sincronizzazione, perche' due `main()` nello stesso processo non devono
    ereditare le decisioni sul raffinamento della run precedente. I test la
    chiamano fra un caso e l'altro per lo stesso motivo.
    """
    _REFINE_DIAGNOSTICS.clear()
    _REFINE_PRIMI_INDICI.clear()


def _record_refine(
    key: int, slide: int, *, by_index: bool = False, **fields: object
) -> None:
    """Registra la decisione su un confine nella voce indicizzata da `key`.

    `key` e' la chiave di lavoro (numero della slide, o indice del segmento con
    ``by_index``): con slide ripetute due occorrenze hanno lo stesso numero ma
    confini diversi e restano voci distinte. `slide` e' il numero della slide
    da mostrare in ``refine_diagnostics()``, che non cambia rispetto al caso
    normale.
    """
    # La chiave di lavoro (indice del segmento nel ripiego post-video) e
    # QUELLA DEL NUMERO SLIDE (nel raffinamento normale) collidevano: un
    # indice 3 sovrascriveva la voce della slide 3 con la decisione della
    # slide 4. Si indicizza SEMPRE per numero di slide, che e' cio' che il
    # report mostra, tenendo l'indice come campo informativo.
    if by_index:
        _REFINE_PRIMI_INDICI.setdefault(slide, key)
    voce: dict[str, object] = {"slide": slide, **fields}
    if by_index or key != slide:
        voce["indice"] = key
    # Due occorrenze della STESSA slide (--skip-slides) hanno indici diversi
    # e confini diversi: tenerle separate evita che la seconda decisione
    # cancelli la prima dal report. `by_index` e' esplicito: confrontare un
    # indice 0-based con un numero di slide 1-based (`key < slide`) era
    # un'euristica che, con le slide ripetute, cancellava la prima occorrenza.
    chiave_interna = ("idx", key) if (by_index or key != slide) else ("slide", slide)
    prima_occorrenza = by_index and _REFINE_PRIMI_INDICI.get(slide) == key
    # Le chiamate storiche senza `by_index` ma con key != slide mantengono la
    # vecchia euristica (usata dai test e dai percorsi non guidati).
    compat = not by_index and key != slide and key < slide
    if prima_occorrenza or compat:
        _REFINE_DIAGNOSTICS.pop(("slide", slide), None)
    _REFINE_DIAGNOSTICS[chiave_interna] = voce


def _refine_wins_under_perturbation(
    words: Sequence[Word],
    word_times: Sequence[float],
    prev_slide: int,
    next_slide: int,
    best_t: float,
    cur_t: float,
    slide_emb: np.ndarray,
    embed_fn: EmbedFn,
    context_seconds: float,
    *,
    index: TimeIndex | None = None,
) -> bool:
    """True se il candidato migliore vince ANCHE con la finestra allargata.

    Un picco che sparisce guardando un po' più di parlato non è un confine:
    è dove il rumore ha deciso. La prova costa quattro embedding e si paga solo
    quando il margine ha già superato la soglia sul rumore locale.

    Restituisce False (confine non spostato) anche quando la prova non è
    valutabile — finestre vuote ai bordi dell'audio, embedding fallito, forma
    inattesa: senza poter verificare la stabilità non si sposta, perché la
    fiducia nel punteggio è esattamente ciò che qui manca.
    """
    ctx = context_seconds * REFINE_PERTURBATION_SCALE
    texts: list[str] = []
    for t in (best_t, cur_t):
        before = _window_words(words, word_times, t - ctx, t, index=index)
        after = _window_words(words, word_times, t, t + ctx, index=index)
        if not before or not after:
            return False
        texts.extend((before, after))
    try:
        # Dalla cache come il resto del refine: la prova costa 4 embedding per
        # confine e senza cache ogni rerun li ripaga da capo.
        embs = np.asarray(_embed_list(embed_fn, texts, "Refine stabilità"), dtype=np.float32)
    except Exception as e:  # noqa: BLE001 - embed_fn è iniettabile/esterno
        log.debug("   [Refine] Prova di stabilità non calcolabile (%s).", e)
        return False
    if embs.ndim != 2 or embs.shape[0] != 4:
        return False
    embs = _normalizza_l2_in_place(embs)
    best_score = float(embs[0] @ slide_emb[prev_slide]) + float(embs[1] @ slide_emb[next_slide])
    cur_score = float(embs[2] @ slide_emb[prev_slide]) + float(embs[3] @ slide_emb[next_slide])
    return best_score > cur_score


def refine_segment_boundaries(
    segments: list[dict[str, Any]],
    words: list[Word],
    slide_texts: Sequence[str],
    embed_fn: EmbedFn,
    window_seconds: float = 30.0,
    min_segment_seconds: float = DEFAULT_MIN_SEGMENT_SECONDS,
    context_seconds: float = 10.0,
    margin: float = 0.01,
    stability_sigma: float = REFINE_STABILITY_SIGMA,
    refine_slides: Collection[int] | None = None,
    anchors: Mapping[int, float] | None = None,
    max_candidates: int = 48,
    search_window: Mapping[int, tuple[float, float]] | None = None,
    by_index: bool = False,
) -> list[dict[str, Any]]:
    """Rifinisce i confini dei segmenti a granularità di parola.

    Ogni confine (inizio di un segmento) viene spostato entro
    ``±window_seconds`` al timestamp di parola che massimizza la coerenza
    locale: similarità della finestra di parlato appena PRIMA del confine con
    la slide uscente + similarità della finestra appena DOPO con la slide
    entrante. Se lo spostamento non migliora di almeno ``margin`` rispetto al
    confine corrente, il confine resta dov'è.

    ``margin`` da solo non basta, perché è un numero assoluto mentre il
    punteggio si muove da solo: un candidato viene accettato solo se batte il
    confine attuale di almeno ``stability_sigma`` volte la dispersione ROBUSTA
    (MAD) dei punteggi dei candidati della stessa finestra (il rumore locale, misurato
    dove si sta decidendo — vedi ``REFINE_STABILITY_SIGMA``) **e** se vince
    ancora con la finestra di contesto allargata di
    ``REFINE_PERTURBATION_SCALE``. Un picco largo una frazione di sigma non è
    un confine: è dove il punteggio è passato per caso. Ogni decisione
    (spostato / tenuto e perché) resta in ``refine_diagnostics()``.

    ``max_candidates`` limita quanti timestamp-candidato vengono valutati per
    confine (campionamento uniforme con stride, confine corrente SEMPRE
    incluso): su finestre ampie evita di embeddere centinaia di finestre per
    confine, che è il collo principale del raffinamento. La risoluzione resta
    a livello di parola e la similarità è liscia attorno all'optimum, quindi
    la perdita di qualità è trascurabile.

    ``search_window`` (opzionale, ``{slide: (lo, hi)}``) SOSTITUISCE la
    finestra simmetrica ``±window_seconds`` per i confini indicati: serve alla
    riparazione guidata dalla verifica del video, dove la direzione dello
    spostamento è nota dall'evidenza (il video mostra la slide del segmento
    adiacente) e il confine può essere lontano più di ``window_seconds``. Il
    confine attuale è sempre incluso nella ricerca (base di confronto equa) e
    restano i limiti dei segmenti adiacenti.

    ``refine_slides`` (opzionale) limita il raffinamento ai SOLI confini di
    inizio delle slide indicate (numeri 1-based): i confini delle altre slide
    restano esattamente dove sono. Serve al flusso ordinato, dove le ancore
    ``"slide N"`` sono vincoli esatti e inviolabili e solo le slide senza
    ancora esplicita possono muoversi. Di default (None) tutti i confini sono
    candidati (nessuna ancora).

    ``by_index`` (opzionale) fa leggere ``refine_slides`` e ``search_window``
    come INDICI di segmento invece che come numeri di slide: serve alla
    riparazione guidata dai frame, dove una slide puo' comparire piu' volte
    nella sequenza mostrata (``--skip-slides``) e la finestra va applicata
    all'OCCORRENZA giusta, non a tutte le slide con lo stesso numero.

    Vincoli rispettati: monotonicità, durata minima ``min_segment_seconds``
    per i segmenti adiacenti e confini mai fuori dai limiti del segmento.

    Se l'embedding fallisce (modello iniettabile, errori di rete) i segmenti
    vengono restituiti invariati.

    Returns:
        Nuova lista di segmenti (l'originale è intatta).
    """
    if len(segments) < 2 or not words:
        return segments
    try:
        slide_emb = _embed_list(
            embed_fn, [_clean_slide_text(t) for t in slide_texts], "Refine"
        )
    except Exception as e:  # noqa: BLE001 - embed_fn è iniettabile/esterno
        log.warning("   [Refine] Embedding slide non disponibile: confini invariati (%s).", e)
        return segments
    if slide_emb.ndim != 2 or slide_emb.shape[0] < 1:
        return segments
    slide_emb = _normalizza_l2_in_place(slide_emb)

    # Sanitize una volta: una sola parola con start sporco faceva esplodere
    # il refine (e la verifica delle ancore) dopo minuti di trascrizione.
    parole_valide: list[Word] = []
    word_times: list[float] = []
    for w in words:
        try:
            t = float(w["start"])
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(t):
            parole_valide.append(w)
            word_times.append(t)
    words = parole_valide
    # Un indice solo per TUTTE le finestre del raffinamento: `_window_words`
    # controllava l'ordine a ogni chiamata (O(parole) per 2 * candidati).
    indice_parole = TimeIndex(words)
    out = [dict(s) for s in segments]
    moved = 0
    for i in range(1, len(out)):
        prev_slide = int(out[i - 1]["slide"]) - 1
        next_slide = int(out[i]["slide"]) - 1
        if prev_slide == next_slide:
            continue
        # Flusso ordinato: i confini delle slide con ancora esplicita sono
        # vincoli esatti (timestamp reali del parlato) e non vanno toccati.
        # `key` e' il numero della slide (default) o l'indice del segmento
        # (riparazione guidata: con slide ripetute conta la posizione).
        key = i if by_index else int(out[i]["slide"])
        if refine_slides is not None and key not in refine_slides:
            continue
        if not (0 <= prev_slide < slide_emb.shape[0]) or not (0 <= next_slide < slide_emb.shape[0]):
            continue
        t_current = float(out[i]["start"])
        lo = max(float(out[i - 1]["start"]) + min_segment_seconds, t_current - window_seconds)
        hi = min(float(out[i]["end"]) - min_segment_seconds, t_current + window_seconds)
        # Un confine la cui posizione è GUIDATA dall'esterno (verifica del
        # video) non ha bisogno delle soglie sul punteggio per sapere che va
        # spostato: l'evidenza dice che il video mostrava un'altra slide, quindi
        # il confine è sbagliato per forza, e il punteggio serve solo a scegliere
        # DOVE metterlo dentro la finestra che l'evidenza consente. Le due prove
        # di robustezza valgono quindi per il raffinamento libero (dove è il
        # punteggio a decidere se e dove muovere), non per la riparazione.
        window = search_window.get(key) if search_window is not None else None
        guided = window is not None
        if window is not None:
            # Finestra imposta dall'esterno (verifica del video): il confine
            # può uscire dalla finestra simmetrica di default, ma mai dai
            # limiti dei segmenti adiacenti né dall'inclusione del confine
            # attuale (serve come termine di confronto).
            wlo, whi = window
            # `wlo` e' il limite INFERIORE evidenziato dal frame: prenderne il
            # minimo con `t_current` lo annullava quando il frame era dopo il
            # confine, e la "riparazione" lasciava il video sbagliato al frame.
            # `t_current` resta comunque candidato (vedi sotto).
            lo = max(float(out[i - 1]["start"]) + min_segment_seconds, float(wlo))
            # `whi` e' il limite superiore EVIDENZIATO dai frame: estenderlo
            # fino a `t_current` faceva scegliere un confine AFTER il frame
            # che lo contraddice, e la riparazione non risolveva niente.
            hi = min(float(out[i]["end"]) - min_segment_seconds, float(whi))
        if hi <= lo:
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index,
                from_slide=prev_slide + 1,
                current=round(t_current, 2),
                decision="non valutabile: nessun punto dove spostare il confine",
            )
            continue
        if indice_parole.ordered:
            # Tempi ordinati: la finestra si ritaglia con due ricerche binarie
            # invece di scorrere tutte le parole per ogni confine.
            da = bisect.bisect_left(indice_parole.times, lo)
            a = bisect.bisect_right(indice_parole.times, hi)
            in_finestra: Sequence[float] = indice_parole.times[da:a]
        else:
            in_finestra = [t for t in word_times if lo <= t <= hi]
        candidates = sorted({t_current, *in_finestra})
        # Campionamento con stride: oltre max_candidates timestamp, valuta un
        # sottoinsieme uniforme (il confine corrente è sempre mantenuto). Su
        # finestre ampie questo evita centinaia di embedding per confine.
        if len(candidates) > max_candidates > 1:
            step = -(-len(candidates) // (max_candidates - 1))  # ceil-div
            sampled = set(candidates[::step])
            sampled.add(t_current)
            candidates = sorted(sampled)
        if len(candidates) < 2:
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index,
                from_slide=prev_slide + 1,
                current=round(t_current, 2),
                decision="non valutabile: un solo timestamp candidato",
            )
            continue

        # Finestre locali per ogni candidato. I candidati con una finestra
        # VUOTA (bordi dell'audio o silenzi) vengono scartati PRIMA
        # dell'embedding: una stringa "" può far fallire fastembed o produrre
        # vettori degeneri, e senza confronto col confine attuale il confine
        # verrebbe saltato del tutto.
        cand_pairs: list[tuple[float, str, str]] = []
        for t in candidates:
            before = _window_words(words, word_times, t - context_seconds, t, index=indice_parole)
            after = _window_words(words, word_times, t, t + context_seconds, index=indice_parole)
            if not before or not after:
                continue
            cand_pairs.append((t, before, after))
        if len(cand_pairs) < 2:
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index,
                from_slide=prev_slide + 1,
                current=round(t_current, 2),
                decision="non valutabile: finestre di parlato vuote (silenzi)",
            )
            continue
        cur_pair = next((p for p in cand_pairs if p[0] == t_current), None)
        if cur_pair is None:
            # finestre vuote anche sul confine attuale: niente confronto equo
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index,
                from_slide=prev_slide + 1,
                current=round(t_current, 2),
                decision="non valutabile: nessun confronto equo col confine attuale",
            )
            continue

        # Testi deduplicati (un solo batch di embedding).
        texts: list[str] = []
        seen: dict[str, int] = {}
        indexed: list[tuple[float, int, int]] = []
        for t, before, after in cand_pairs:
            pair: list[int] = []
            for txt in (before, after):
                if txt not in seen:
                    seen[txt] = len(texts)
                    texts.append(txt)
                pair.append(seen[txt])
            indexed.append((t, pair[0], pair[1]))
        try:
            # `_embed_list` invece di `embed_fn` diretto: è la stessa lista di
            # testi a ogni rerun sullo stesso audio, quindi la cache
            # content-addressed evita di ripagare ~290s di embedding. Il run a
            # freddo non cambia (prima chiamata = cache miss).
            embs = np.asarray(_embed_list(embed_fn, texts, "Refine finestre"), dtype=np.float32)
            if embs.ndim != 2 or embs.shape[0] != len(texts):
                _record_refine(
                    key, int(out[i]["slide"]), by_index=by_index,
                    from_slide=prev_slide + 1,
                    current=round(t_current, 2),
                    decision="non valutabile: embedding delle finestre con forma inattesa",
                )
                continue
            embs = _normalizza_l2_in_place(embs)
        except Exception as e:  # noqa: BLE001 - embed_fn è iniettabile/esterno
            log.warning("   [Refine] Embedding finestre non disponibile: confini invariati (%s).", e)
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index,
                from_slide=prev_slide + 1,
                current=round(t_current, 2),
                decision="non valutabile: embedding delle finestre fallito",
            )
            continue

        # Un solo prodotto matriciale al posto di ~2·N dotted scalari: stessi
        # punteggi (float32), meno chiamate numpy per confine.
        idx_before = np.fromiter((p[1] for p in indexed), dtype=np.intp, count=len(indexed))
        idx_after = np.fromiter((p[2] for p in indexed), dtype=np.intp, count=len(indexed))
        punteggi = embs[idx_before] @ slide_emb[prev_slide] + embs[idx_after] @ slide_emb[next_slide]
        scores = [float(s) for s in punteggi]
        best_idx = int(np.argmax(scores))
        cur_idx = next(i for i, p in enumerate(indexed) if p[0] == t_current)
        delta = float(scores[best_idx] - scores[cur_idx])
        # Rumore locale: la dispersione dei punteggi dei candidati nella STESSA
        # finestra in cui si sta decidendo. Non è una costante presa altrove: è
        # quanto questo punteggio si muove da solo su questo materiale. È un
        # MAD (vedi REFINE_STABILITY_SIGMA): robusto ai candidati degeneri.
        median_score = float(np.median(scores))
        scatter = 1.4826 * float(np.median([abs(s - median_score) for s in scores]))
        needed = max(margin, stability_sigma * scatter)
        record: dict[str, object] = {
            "from_slide": prev_slide + 1,
            "current": round(t_current, 2),
            "best": round(indexed[best_idx][0], 2),
            "margin": round(delta, 4),
            "scatter": round(scatter, 4),
            "sigma": round(delta / scatter, 2) if scatter > 0 else None,
        }
        if best_idx == cur_idx:
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index, **record, decision="tenuto: nessun candidato migliore"
            )
            continue
        record["guided"] = guided
        if not guided:
            # Picco sul BORDO della finestra: il candidato migliore e' il primo o
            # l'ultimo punto guardato, quindi la finestra lo taglia. Non e' un
            # confine, e' il punteggio che sale verso qualcosa fuori dalla zona
            # esplorata. Nella run del 27/12 questo sposto' la slide 10 di 29.7s
            # (bordo sinistro di ±30s). La riparazione guidata non passa di qui:
            # li' a scegliere il confine sono i frame del video, non il punteggio.
            if best_idx in (0, len(indexed) - 1):
                _record_refine(
                    key, int(out[i]["slide"]), by_index=by_index, **record,
                    decision="tenuto: il candidato migliore e' al bordo della finestra",
                )
                log.info(
                    "   [Refine] Confine TENUTO a %.1fs: il candidato migliore (%.1fs) "
                    "e' al bordo della finestra di ricerca (%.1f-%.1fs), quindi il "
                    "picco puo' essere tagliato.",
                    t_current,
                    indexed[best_idx][0],
                    indexed[0][0],
                    indexed[-1][0],
                )
                continue
            if delta < needed:
                _record_refine(
                    key, int(out[i]["slide"]), by_index=by_index, **record, decision="tenuto: margine dentro il rumore"
                )
                log.info(
                    "   [Refine] Confine TENUTO a %.1fs: il candidato migliore (%.1fs) "
                    "batte di %.3f, sotto %.3f = %.1fx il rumore locale %.4f (margine %.1fsigma).",
                    t_current,
                    indexed[best_idx][0],
                    delta,
                    needed,
                    stability_sigma,
                    scatter,
                    (delta / scatter) if scatter > 0 else 0.0,
                )
                continue
            # Il raffinamento libero cerca un confine VICINO a quello attuale:
            # oltre meta' finestra il candidato non e' piu' una rifinitura, e' un
            #'altra ipotesi sulla timeline (spesso una pagina mai discussa, dove
            # il punteggio non ha un picco vero). Nella run del 27/12 lo
            # spostamento massimo ammesso era quasi tutta la finestra.
            if abs(indexed[best_idx][0] - t_current) > window_seconds / 2.0:
                _record_refine(
                    key, int(out[i]["slide"]), by_index=by_index, **record,
                    decision="tenuto: sposterebbe oltre meta' finestra",
                )
                log.info(
                    "   [Refine] Confine TENUTO a %.1fs: il candidato migliore (%.1fs) "
                    "sposterebbe di oltre %.1fs (meta' della finestra di ricerca).",
                    t_current,
                    indexed[best_idx][0],
                    window_seconds / 2.0,
                )
                continue
        best_t = indexed[best_idx][0]
        # Vincolo ancore: il nuovo confine non deve violare la monotonia
        # con le ancore esplicita (es. non posizionare slide 4 prima
        # dell'ancora slide 3 a 758.4s).
        if anchors:
            violates = False
            for a_slide, a_time in anchors.items():
                # Il confine (start di next_slide) deve essere DOPO l'ancora
                # se l'ancora e' la slide che termina o precede questo confine.
                if a_slide <= prev_slide + 1 and best_t < a_time - 0.1:
                    violates = True
                    break
                # Il confine deve essere PRIMA dell'ancora se l'ancora e' la
                # slide che inizia o segue questo confine.
                if a_slide >= next_slide + 1 and best_t > a_time + 0.1:
                    violates = True
                    break
            if violates:
                _record_refine(
                    key, int(out[i]["slide"]), by_index=by_index, **record, decision="tenuto: violerebbe un'ancora"
                )
                continue
        # Prova di stabilità: il vincitore deve vincere anche guardando più
        # parlato ai due lati del confine. Un picco che sparisce lì non è un
        # confine.
        if not guided and not _refine_wins_under_perturbation(
            words,
            word_times,
            prev_slide,
            next_slide,
            best_t,
            t_current,
            slide_emb,
            embed_fn,
            context_seconds,
            index=indice_parole,
        ):
            _record_refine(
                key, int(out[i]["slide"]), by_index=by_index, **record, decision="tenuto: vince solo a finestra stretta"
            )
            log.info(
                "   [Refine] Confine TENUTO a %.1fs: il candidato %.1fs vince con la "
                "finestra di %.0fs ma non con quella allargata a %.0fs (margine %.1fsigma).",
                t_current,
                best_t,
                context_seconds,
                context_seconds * REFINE_PERTURBATION_SCALE,
                (delta / scatter) if scatter > 0 else 0.0,
            )
            continue
        out[i]["start"] = best_t
        out[i - 1]["end"] = best_t
        moved += 1
        _record_refine(
            key, int(out[i]["slide"]), by_index=by_index,
            **record,
            decision="spostato (guidato dall'evidenza)" if guided else "spostato",
        )
        log.info(
            "   [Refine] Confine spostato a %.1fs (era %.1fs): slide %d -> %d "
            "(score %.3f vs %.3f, margine %.1fsigma sul rumore locale %.4f).",
            best_t,
            t_current,
            prev_slide + 1,
            next_slide + 1,
            scores[best_idx],
            scores[cur_idx],
            (delta / scatter) if scatter > 0 else 0.0,
            scatter,
        )
    if moved:
        log.info("   [Refine] %d confine/i raffinato/i a livello di parola.", moved)
    return out


def _window_words(
    words: Sequence[Word],
    word_times: Sequence[float],
    start: float,
    end: float,
    *,
    index: TimeIndex | None = None,
) -> str:
    """Testo parlato nell'intervallo [start, end), via bisect.

    `TimeIndex` in chunks.py verifica l'ordine e ripiega su scansione lineare:
    qui prima si dava per ordinato, e un solo timestamp fuori posto (puo'
    succedere dopo correzioni ASR) faceva finire parole sbagliate in ogni
    finestra di raffinamento, falsando la scelta del confine.

    ``index`` (facoltativo) e' il ``TimeIndex`` delle STESSE parole, costruito
    una volta sola da chi chiede molte finestre: il controllo sull'ordine costa
    O(parole) e rifarlo a ogni chiamata (2 per candidato, fino a ~50 candidati
    per confine) erano decine di milioni di confronti per una singola run.
    """
    if index is not None:
        return " ".join(index.window(start, end))
    if any(word_times[k] > word_times[k + 1] for k in range(len(word_times) - 1)):
        return " ".join(
            w["word"] for w, t in zip(words, word_times, strict=False) if start <= float(t) < end
        )
    lo_i = bisect.bisect_left(word_times, start)
    hi_i = bisect.bisect_left(word_times, end)
    return " ".join(words[k]["word"] for k in range(lo_i, hi_i))


# =====================================================================
# POST-ELABORAZIONE TIMELINE ORDINATA (flusso slide-audio/audio-slide)
# =====================================================================
# Nel flusso ordinato le slide senza ancora esplicita vengono posizionate
# dal motore embedding: i loro confini di inizio restano quantizzati al
# blocco (es. 30s) e possono cadere a metà parola o nel mezzo di un discorso
# ancora dedicato alla slide precedente. Queste due funzioni raffinano SOLO
# quei confini a livello di parola; le ancore esatte (``"slide N"``) non
# vengono MAI toccate.
def refine_ordered_timeline(
    timeline: dict[int, float],
    anchors: dict[int, float],
    words: list[Word],
    slide_texts: Sequence[str],
    total_duration: float,
    embed_fn: EmbedFn,
    window_seconds: float = 30.0,
    min_segment_seconds: float = DEFAULT_MIN_SEGMENT_SECONDS,
) -> dict[int, float]:
    """Rifinisce i confini della timeline ordinata a granularità di parola.

    Converte la timeline ``{slide: start}`` in segmenti e delega a
    ``refine_segment_boundaries`` limitando i candidati alle sole slide
    SENZA ancora (``refine_slides``): le ancore restano al timestamp esatto
    pronunciato nel parlato. La timeline in uscita rispetta la monotonicità
    (garantita dai vincoli del refine) ed è quindi riconciliabile.

    Se il modello embedding fallisce (embed_fn iniettabile/esterno) la
    timeline viene restituita invariata.

    Returns:
        Nuova timeline {slide: start}; quella in ingresso è intatta.
    """
    total_slides = len(slide_texts)
    refine_slides = {s for s in range(2, total_slides + 1) if s not in anchors}
    if not refine_slides or len(timeline) < 2:
        return timeline
    ordered = sorted(timeline)
    segments: list[dict[str, Any]] = []
    for i, s in enumerate(ordered):
        nxt = ordered[i + 1] if i + 1 < len(ordered) else None
        segments.append(
            {
                "slide": int(s),
                "start": float(timeline[s]),
                "end": float(timeline[nxt]) if nxt is not None else float(total_duration),
            }
        )
    refined = refine_segment_boundaries(
        segments,
        words,
        slide_texts,
        embed_fn,
        window_seconds=window_seconds,
        min_segment_seconds=min_segment_seconds,
        refine_slides=refine_slides,
        anchors=anchors,
    )
    return {int(seg["slide"]): float(seg["start"]) for seg in refined}


def refine_timeline_from_words(
    timeline: dict[int, float],
    anchors: dict[int, float],
    words_raw: list[Word],
    slide_texts: list[str],
    total_duration: float,
    options: SemanticOptions | None = None,
    window_seconds: float = 30.0,
) -> dict[int, float]:
    """Refinamento della timeline ordinata con il modello embedding reale.

    Come ``refine_ordered_timeline`` ma carica il modello fastembed (con
    fallback sul modello alternativo) e delega a essa. Se il modello non è
    disponibile la timeline viene restituita invariata (nessuna interruzione).
    """
    opts = options or SemanticOptions()
    total_slides = len(slide_texts)
    # No-op veloce: senza slide da raffinare (tutte ancorate o timeline troppo
    # corta) la timeline torna invariata senza caricare il modello embedding.
    if len(timeline) < 2 or not {s for s in range(2, total_slides + 1) if s not in anchors}:
        return timeline
    model = _load_embed_model(
        opts.model_name or DEFAULT_EMBEDDING_MODEL,
        opts.cache_dir or DEFAULT_EMBEDDING_CACHE_DIR,
        alternate_name=opts.alternate_model_name or DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    )
    if model is None:
        return timeline
    embed_fn = _make_embed_fn(model)
    return refine_ordered_timeline(
        timeline,
        anchors,
        words_raw,
        slide_texts,
        total_duration,
        embed_fn,
        window_seconds=window_seconds,
        min_segment_seconds=max(5.0, opts.min_slide_duration),
    )


# =====================================================================
# RIPARAZIONE GUIDATA DALLA VERIFICA DEL VIDEO
# =====================================================================
def _segment_index_at(segments: Sequence[Mapping[str, Any]], time: float) -> int | None:
    """Indice del segmento che contiene ``time``, o None se fuori da tutti."""
    for idx, seg in enumerate(segments):
        if float(seg["start"]) <= time < float(seg["end"]):
            return idx
    return None


def repair_segments_from_frame_mismatches(
    segments: Sequence[Mapping[str, Any]],
    mismatches: Sequence[Mapping[str, Any]],
    words: Sequence[Word],
    slide_texts: Sequence[str],
    embed_fn: EmbedFn,
    min_segment_seconds: float = DEFAULT_MIN_SEGMENT_SECONDS,
    context_seconds: float = 12.0,
    max_shift_seconds: float = 180.0,
    anchors: Mapping[int, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Sposta i confini che la verifica del video ha trovato sbagliati.

    Ogni mismatch dice DOVE il video mostra una slide diversa da quella
    dichiarata dalla timeline. Se la slide mostrata è quella di un segmento
    ADIACENTE, il confine tra i due è fuori posto e la direzione dell'errore è
    nota: il video mostra la slide successiva → il confine è in ritardo e va
    anticipato (e viceversa). Il nuovo confine non viene indovinato: viene
    cercato dal motore embedding nella SOLA direzione indicata dall'evidenza,
    massimizzando la coerenza tra parlato prima/dopo e le due slide (stessa
    logica del raffinamento dei confini).

    Non cambia la sequenza delle slide mostrate, solo QUANDO ognuna entra in
    scena: la riparazione è quindi sempre applicabile a un video già montato,
    basta rigenerarlo con le nuove durate.

    Un mismatch NON riparabile (slide mostrata non adiacente = probabile
    problema di rendering, o frame poco riconoscibile perché la slide è quella
    dichiarata) viene segnalato e ignorato: meglio nessuna correzione che una
    inventata.

    Returns:
        ``(segmenti, spostamenti)``: i segmenti aggiornati (l'input è intatto)
        e l'elenco degli spostamenti applicati, ognuno con ``slide``, ``shown``,
        ``frame_time``, ``old_start``, ``new_start``. Senza nulla da spostare
        torna la lista originale con spostamenti vuoti (nessun re-render).
    """
    out = [dict(s) for s in segments]
    if len(out) < 2 or not words or not mismatches:
        return [dict(s) for s in segments], []

    # Chiavi = INDICI dei segmenti il cui inizio va spostato (`target`), non
    # numeri di slide: con --skip-slides la stessa slide puo' comparire piu'
    # volte e due mismatch distinti non devono confluire nella stessa finestra.
    ranges: dict[int, tuple[float, float]] = {}
    evidence: dict[int, dict[str, Any]] = {}
    for m in mismatches:
        try:
            time = float(m["time"])
            shown = int(m["shown"])
        except (KeyError, TypeError, ValueError):
            continue
        idx = _segment_index_at(out, time)
        if idx is None:
            continue
        declared = int(out[idx]["slide"])
        if shown == declared:
            log.warning(
                "   [Riparazione] A %.1fs la slide %s è quella dichiarata ma il "
                "frame non è riconoscibile (similarità %.2f): probabile frame "
                "di transizione, nessuno spostamento.",
                time,
                declared,
                float(m.get("similarity") or 0.0),
            )
            continue
        target: int | None = None
        if idx + 1 < len(out) and int(out[idx + 1]["slide"]) == shown:
            target = idx + 1  # confine in ritardo: va anticipato
        elif idx - 1 >= 0 and int(out[idx - 1]["slide"]) == shown:
            target = idx  # confine in anticipo: va posticipato
        if target is None:
            log.warning(
                "   [Riparazione] A %.1fs il video mostra la slide %s nel "
                "segmento della slide %s: non è un confine adiacente spostato "
                "(probabile problema di rendering). Nessuna correzione "
                "automatica: verifica le slide renderizzate.",
                time,
                shown,
                declared,
            )
            continue

        current = float(out[target]["start"])
        if target == idx + 1:
            # La slide `shown` è già a schermo a `time`: il confine deve stare
            # a `time` o prima, mai oltre (l'evidenza è più forte del modello).
            lo = max(
                float(out[idx]["start"]) + min_segment_seconds,
                current - max_shift_seconds,
            )
            hi = min(time, current)
        else:
            # La slide precedente è ancora a schermo a `time`: il confine deve
            # stare a `time` o dopo.
            lo = max(time, current)
            hi = min(float(out[idx]["end"]) - min_segment_seconds, current + max_shift_seconds)
        if target in ranges:
            rlo, rhi = ranges[target]
            # PIU' frame che contraddicono lo stesso confine restringono la
            # finestra, non l'allargano: prendere il massimo dei limiti
            # superiori perdeva il frame piu' vincolante e la riparazione
            # continuava a sbagliare.
            ranges[target] = (max(rlo, lo), min(rhi, hi))
        else:
            ranges[target] = (lo, hi)
            evidence[target] = {"shown": shown, "frame_time": round(time, 1)}

    if not ranges:
        return [dict(s) for s in segments], []

    refined = refine_segment_boundaries(
        out,
        list(words),
        slide_texts,
        embed_fn,
        window_seconds=max_shift_seconds,
        min_segment_seconds=min_segment_seconds,
        context_seconds=context_seconds,
        refine_slides=set(ranges),
        search_window=ranges,
        by_index=True,
        # Le ancore pronunciate sono vincoli: la riparazione guidata dai frame
        # non puo' spostare un confine che lo speaker ha misurato a voce.
        anchors=anchors,
    )

    applied: list[dict[str, Any]] = []
    for i, seg in enumerate(refined):
        if i >= len(out) or i not in ranges:
            continue
        old = float(out[i]["start"])
        new = float(seg["start"])
        if abs(new - old) < 0.5:
            continue
        applied.append(
            {
                "slide": int(seg["slide"]),
                "shown": evidence.get(i, {}).get("shown"),
                "frame_time": evidence.get(i, {}).get("frame_time"),
                "old_start": round(old, 3),
                "new_start": round(new, 3),
            }
        )
    if not applied:
        log.warning(
            "   [Riparazione] Il controllo del video ha segnalato %d segmenti ma "
            "il parlato non offre una posizione migliore per i confini: "
            "timeline invariata.",
            len(mismatches),
        )
        return [dict(s) for s in segments], []

    for rep in applied:
        log.info(
            "   [Riparazione] Slide %s: inizio spostato da %.1fs a %.1fs (%+.1fs).",
            rep["slide"],
            float(rep["old_start"]),
            float(rep["new_start"]),
            float(rep["new_start"]) - float(rep["old_start"]),
        )
    return refined, applied


def repair_segments_from_frames_from_words(
    segments: Sequence[Mapping[str, Any]],
    mismatches: Sequence[Mapping[str, Any]],
    words_raw: list[Word],
    slide_texts: list[str],
    options: SemanticOptions | None = None,
    context_seconds: float = 12.0,
    max_shift_seconds: float = 180.0,
    anchors: Mapping[int, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Come ``repair_segments_from_frame_mismatches`` col modello embedding reale.

    Carica fastembed (con fallback sul modello alternativo) esattamente come
    ``refine_timeline_from_words``. Se il modello non è disponibile i
    segmenti tornano invariati: la riparazione è un'opportunità, non un
    requisito della pipeline (nessuna interruzione).

    La durata totale non e' un parametro (c'era, marcata "non usata"): la
    riparazione sposta gli INIZI dei segmenti e le durate si ricavano dai
    confini, quindi il totale non entra in nessun calcolo. Chi la conosce la
    usa per decidere se accettare il risultato, e lo fa nel proprio codice.
    """
    opts = options or SemanticOptions()
    if len(segments) < 2 or not words_raw:
        return [dict(s) for s in segments], []
    model = _load_embed_model(
        opts.model_name or DEFAULT_EMBEDDING_MODEL,
        opts.cache_dir or DEFAULT_EMBEDDING_CACHE_DIR,
        alternate_name=opts.alternate_model_name or DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    )
    if model is None:
        log.warning(
            "   [Riparazione] Modello embedding non disponibile: nessuna correzione automatica."
        )
        return [dict(s) for s in segments], []
    return repair_segments_from_frame_mismatches(
        segments,
        mismatches,
        words_raw,
        slide_texts,
        _make_embed_fn(model),
        min_segment_seconds=max(5.0, opts.min_slide_duration),
        context_seconds=context_seconds,
        max_shift_seconds=max_shift_seconds,
        anchors=anchors,
    )
