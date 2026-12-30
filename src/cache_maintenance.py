#!/usr/bin/env python3
"""
Gestione cache del progetto (P1: policy e pulizia sicura).

Raccoglie in un punto solo:
- misura del peso della cache (``--cache-du``),
- pulizia sicura di orfani + embedding LRU + frame di verifica
  (``--clean-cache``), senza mai toccare i modelli pesanti
  (``embedding_model/``, ``whisper_openvino_*``) né le chiavi
  housekeeping (machine_setup, updates_check, fastembed_ab, sync_report).

I modelli si riscaricano SOLO con ``--clean-cache --include-models``
(esplicito, con conferma salvo ``--yes``).
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

# Cartelle con i pesi ML: cancellarle costa GB di re-download. Si scoprono
# nella cache invece di stare in un elenco fisso: con l'elenco fisso un modello
# aggiunto dopo (es. whisper_openvino_tiny) non veniva mai rimosso, nemmeno con
# --clean-cache --include-models.
EMBEDDING_MODEL_DIR = "embedding_model"
OPENVINO_MODEL_PREFIX = "whisper_openvino_"
# I parziali di una trascrizione interrotta (transcription.percorso_parziale)
# stanno in una SOTTOCARTELLA: la pulizia degli orfani guarda i .json in radice
# e non li vede, quindi senza questa regola resterebbero per sempre.
PARZIALI_DIR = "parziali"
PARZIALI_MAX_GIORNI = 7
# Le chiavi housekeeping (machine_setup, updates_check, sync_report...) NON
# hanno un elenco qui: la pulizia passa da `pipeline_cache.clean_orphan_cache`,
# che usa `KEEP_CACHE_STEMS`. Tenerne una copia in questo modulo voleva dire
# due elenchi da allineare a mano, letti solo dal test di equivalenza.


# Cartelle di pesi ML: rifarle costa un re-download di GB. `embedding_model` e'
# il modello di fastembed, `huggingface` quello di faster-whisper (hub),
# `whisper_openvino_*` i modelli OpenVINO. Una regola sola per chi le tiene in
# piedi (`svuota_cache`, pulisci.bat) e per chi le rimuove su richiesta
# (`--clean-cache --include-models`): due elenchi diversi facevano dire ai due
# comandi cose diverse proprio su huggingface.
_MODELLI_TENUTI = frozenset({"embedding_model", "huggingface"})

# Suffissi dei download incompiuti (stessa lista di config._DOWNLOAD_INCOMPLETI):
# Hugging Face e i downloader lasciano questi file quando il download muore a
# meta'. Tenere la cartella dei pesi per non riscaricare i GB non deve voler
# dire tenere anche questi residui.
PARZIALI_MODELLO = (".incomplete", ".part", ".tmp", ".download")


def _voce_e_modello(nome: str) -> bool:
    return nome in _MODELLI_TENUTI or nome.startswith(OPENVINO_MODEL_PREFIX)


def _file_incompleti(cartella: Path) -> tuple[list[Path], int]:
    """Percorsi dei download incompiuti sotto ``cartella`` ed errori di lettura.

    Non segue symlink ne' giunzioni. Ogni voce illeggibile conta come errore.
    """
    trovati: list[Path] = []
    errori = 0
    pila = [cartella]
    while pila:
        corrente = pila.pop()
        try:
            with os.scandir(corrente) as voci:
                figli = list(voci)
        except OSError:
            errori += 1
            continue
        for voce in figli:
            percorso = Path(voce.path)
            try:
                if voce.is_symlink() or (
                    os.name == "nt"
                    and voce.is_dir(follow_symlinks=False)
                    and _e_link(percorso)
                ):
                    continue
                if voce.is_dir(follow_symlinks=False):
                    pila.append(percorso)
                elif voce.is_file(follow_symlinks=False) and voce.name.lower().endswith(
                    PARZIALI_MODELLO
                ):
                    trovati.append(percorso)
            except OSError:
                errori += 1
    return trovati, errori


def _rimuovi_parziali_modello(cartella: Path) -> tuple[int, int]:
    """Elimina i file di download incompiuti sotto ``cartella``.

    Ritorna ``(rimossi, errori)``.
    """
    trovati, errori = _file_incompleti(cartella)
    rimossi = 0
    for percorso in trovati:
        try:
            percorso.unlink()
            rimossi += 1
        except OSError:
            errori += 1
    return rimossi, errori


def _peso_parziali_sotto(cartella: Path) -> int:
    """Byte dei file di download incompiuti sotto ``cartella`` (senza link)."""
    trovati, _ = _file_incompleti(cartella)
    totale = 0
    for percorso in trovati:
        with contextlib.suppress(OSError):
            totale += percorso.lstat().st_size
    return totale


def parziali_modelli_bytes(cache_dir: Path) -> int:
    """Byte dei download incompleti dei modelli tenuti in ``cache_dir``.

    Sono proprio i file che ``svuota_cache`` toglie mentre tiene i pesi ML:
    ``--cache-du`` senza questa voce non mostrava dove finiva quello spazio.
    """
    return sum(_peso_parziali_sotto(cache_dir / nome) for nome in _model_dirs(cache_dir))


def _e_link(voce: Path) -> bool:
    """True se ``voce`` e' un symlink o una giunzione NTFS (reparse point).

    Su Windows ``Path.is_symlink()`` e' False per le giunzioni: senza questo
    controllo ``shutil.rmtree`` falliva lasciando il link nella cache, e
    ``_dir_size`` seguiva il link contando byte che non sono della cache.
    """
    if voce.is_symlink():
        return True
    if os.name != "nt":
        return False
    try:
        st = voce.lstat()
    except OSError:
        return False
    attributi = getattr(st, "st_file_attributes", 0)
    return bool(attributi & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)) and stat.S_ISDIR(st.st_mode)


def _rimuovi_link(voce: Path) -> None:
    """Rimuove il link (symlink o giunzione) senza toccare il bersaglio."""
    try:
        voce.unlink()
    except OSError:
        # Su Windows unlink su una directory symlink fallisce: rmdir elimina
        # il link senza seguirlo.
        voce.rmdir()


def _model_dirs(cache_dir: Path) -> list[str]:
    """Cartelle dei modelli pesanti presenti in ``cache_dir``.

    ``embedding_model`` resta prima (ordine storico dei messaggi), poi
    ``huggingface`` e le ``whisper_openvino_*`` in ordine alfabetico. La
    scoperta e' dinamica (``_voce_e_modello``) per coprire anche i modelli non
    ancora noti al momento della scrittura di questo modulo.
    """
    trovati: list[str] = []
    with contextlib.suppress(OSError):
        embedding = cache_dir / EMBEDDING_MODEL_DIR
        if embedding.is_dir() and not embedding.is_symlink():
            trovati.append(EMBEDDING_MODEL_DIR)
    with contextlib.suppress(OSError):
        trovati.extend(
            sorted(
                p.name
                for p in cache_dir.iterdir()
                if p.is_dir()
                and not p.is_symlink()
                and _voce_e_modello(p.name)
                and p.name not in trovati
            )
        )
    return trovati


def _dir_size_e_parziali(cartella: Path, *, conta_parziali: bool = False) -> tuple[int, int]:
    """Somma i byte dei file sotto ``cartella`` e, se richiesto, dei parziali.

    ``os.scandir`` in pila invece di ``cartella.rglob("*")``: sui GB di
    ``embedding_model`` (migliaia di file) evita di costruire un ``Path`` per
    ogni voce e riusa lo ``stat`` che l'entry ha gia' fatto. Gli ``OSError``
    (ACL negate, sottocartelle sparite durante la visita) lasciano la somma
    parziale gia' calcolata invece di far fallire ``--cache-du``.

    Con ``conta_parziali`` il secondo valore sono i byte dei download modello
    incompiuti (``PARZIALI_MODELLO``): si contano nella stessa passata del
    peso, invece di rileggere le cartelle dei modelli una seconda volta.
    """
    totale = 0
    parziali = 0
    pila = [cartella]
    while pila:
        corrente = pila.pop()
        try:
            with os.scandir(corrente) as voci:
                for voce in voci:
                    try:
                        # Un symlink o una giunzione punta fuori dalla cache:
                        # contarlo (o seguirlo) farebbe dire a --cache-du un
                        # peso che non e' suo.
                        if voce.is_symlink() or (os.name == "nt" and _e_link(Path(voce.path))):
                            continue
                        if voce.is_dir(follow_symlinks=False):
                            pila.append(Path(voce.path))
                        elif voce.is_file(follow_symlinks=False):
                            peso = voce.stat(follow_symlinks=False).st_size
                            totale += peso
                            if conta_parziali and voce.name.lower().endswith(PARZIALI_MODELLO):
                                parziali += peso
                    except OSError:
                        continue
        except OSError:
            continue
    return totale, parziali


def _dir_size(cartella: Path) -> int:
    """Somma i byte dei file sotto una cartella (ignora errori di lettura)."""
    return _dir_size_e_parziali(cartella)[0]


def cache_disk_usage_completo(cache_dir: Path) -> tuple[list[tuple[str, int]], int]:
    """Peso per voce di primo livello E byte dei download incompleti.

    Una scansione sola: ``print_timing``, ``--cache-du`` e la diagnostica
    chiedevano entrambi i dati con due chiamate separate, e le cartelle dei
    modelli (GB, migliaia di file) venivano rilette due volte.
    """
    righe: list[tuple[str, int]] = []
    incompleti = 0
    if not cache_dir.exists():
        return righe, incompleti
    try:
        voci = sorted(cache_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        # La misura della cache e' un'informazione, non una run: una cartella
        # con ACL negate non deve far fallire il comando con un traceback.
        return righe, incompleti
    for voce in voci:
        with contextlib.suppress(OSError):
            if voce.is_dir() and not voce.is_symlink():
                peso, parziali = _dir_size_e_parziali(
                    voce, conta_parziali=_voce_e_modello(voce.name)
                )
                righe.append((voce.name + "/", peso))
                incompleti += parziali
            else:
                # lstat: per un symlink conta il link, non il file puntato.
                righe.append((voce.name, voce.lstat().st_size))
    righe.sort(key=lambda r: r[1], reverse=True)
    return righe, incompleti


def cache_disk_usage(cache_dir: Path) -> list[tuple[str, int]]:
    """Peso in byte di ogni voce di primo livello della cache, dal più pesante."""
    return cache_disk_usage_completo(cache_dir)[0]


def lezioni_cache_dirs(base_dir: Path) -> list[tuple[str, Path]]:
    """Nome e cache di ogni lezione che ne ha una (``lezioni/<nome>/.cache``)."""
    radice = Path(base_dir) / "lezioni"
    try:
        voci = sorted(radice.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    cache_delle_lezioni: list[tuple[str, Path]] = []
    for voce in voci:
        # Stesse regole di `lezioni.elenca`: niente cartelle nascoste ne'
        # collegamenti. La cache della lezione non deve essere un link (seguirlo
        # farebbe misurare o pulire una cartella che non e' sua).
        if voce.name.startswith("."):
            continue
        # `is_dir`/`is_symlink` non sollevano: su un errore rispondono False.
        if voce.is_symlink() or not voce.is_dir():
            continue
        cache = voce / ".cache"
        if cache.is_dir() and not _e_link(cache):
            cache_delle_lezioni.append((voce.name, cache))
    return cache_delle_lezioni


def lezioni_disk_usage(base_dir: Path) -> list[tuple[str, int]]:
    """Peso della cache di ogni lezione in ``lezioni/<nome>/.cache``.

    ``--cache-du`` misurava solo la cache del progetto: con ``--lezione`` il
    lavoro di ogni lezione (trascrizione, OCR, parziali) vive in una cache
    separata e il comando non la mostrava. Una lezione senza cache non
    compare. Dal più pesante, come ``cache_disk_usage``.
    """
    righe = [
        (nome, _dir_size(cache)) for nome, cache in lezioni_cache_dirs(base_dir)
    ]
    righe.sort(key=lambda r: r[1], reverse=True)
    return righe


def spazio_recuperabile(cache_dir: Path) -> int:
    """Byte che ``--clean-cache`` libera senza rifare lavoro (stima per difetto).

    Conta i frame di verifica e i parziali di trascrizione vecchi. NON conta i
    JSON orfani (dipendono dai materiali della cartella) ne' i modelli (si
    rimuovono solo con ``--include-models``), quindi il vero recupero puo'
    essere maggiore.
    """
    def _byte(voce: Path, scadenza: float | None = None) -> int:
        """Dimensione di un file regolare; 0 per link, cartelle ed errori."""
        try:
            st = voce.lstat()
        except OSError:
            return 0
        if not stat.S_ISREG(st.st_mode):
            return 0
        if scadenza is not None and st.st_mtime >= scadenza:
            return 0
        return st.st_size

    totale = 0
    with contextlib.suppress(OSError):
        totale += sum(_byte(f) for f in (cache_dir / "verify_frames").glob("*.png"))
    scadenza = time.time() - PARZIALI_MAX_GIORNI * 86400
    with contextlib.suppress(OSError):
        totale += sum(_byte(f, scadenza) for f in (cache_dir / PARZIALI_DIR).glob("*"))
    return totale


# Elenchi condivisi con pulisci.bat: `test_bat.py` confronta questi valori con
# il sorgente del launcher, cosi' i due non possono divergere in silenzio.
# Prodotti in radice: elenco chiuso del `for %%F in (...)`, storici compresi.
_PRODOTTI_PULITA = (
    "video_finale.mp4",
    "video_finale.srt",
    "video_finale.vtt",
    "video_finale.capitoli.txt",
    "video_finale.anteprime.png",
    "riepilogo.html",
    "riepilogo_condiviso.html",
    "riepilogo.json",
    "riepilogo.md",
    "transcript_raw.txt",
    "temp_vosk_audio.wav",
)
# Cartelle temporanee in radice cancellate con rd /s /q.
_CARTELLE_PULITA = (
    ".mypy_cache",
    ".ruff_cache",
    "src/.mypy_cache",
    "strumenti/.ruff_cache",
    "__pycache__",
    "temp_slides",
    ".analysis_frames",
    ".analysis_refs",
)
# Pattern di file in radice cancellati con del. I .log.1-.log.3 sono le copie
# ruotate da --log-file (config.LOG_FILE_BACKUP_COUNT = 3).
_PATTERN_RADICE_PULITA = (
    "*.tmp.mp4",
    "*.log",
    "*.log.1",
    "*.log.2",
    "*.log.3",
    "diagnostica-*.zip",
)


def spazio_pulibile(base_dir: Path, cache_dir: Path, *, tieni_modelli: bool = True) -> int:
    """Byte che ``pulisci.bat`` libererebbe da ``base_dir`` (stima).

    Rispecchia i pattern del launcher: cache senza modelli (con i soli
    download incompleti), temporanei, prodotti della run, cartelle delle
    lezioni. Serve a mostrare quanto spazio si libera PRIMA di confermare.
    Ignora link e cartelle illeggibili.
    """

    def _voce(percorso: Path) -> int:
        try:
            if not percorso.exists() or _e_link(percorso):
                return 0
            if percorso.is_dir():
                return _dir_size(percorso)
            return percorso.lstat().st_size
        except OSError:
            return 0

    def _glob(percorso: Path, pattern: str) -> int:
        try:
            return sum(_voce(p) for p in percorso.glob(pattern))
        except OSError:
            return 0

    totale = 0
    if cache_dir.is_dir():
        try:
            voci_cache = list(cache_dir.iterdir())
        except OSError:
            voci_cache = []
        for voce in voci_cache:
            if tieni_modelli and voce.is_dir() and _voce_e_modello(voce.name):
                totale += _peso_parziali_sotto(voce)
            else:
                totale += _voce(voce)
    for nome in _CARTELLE_PULITA:
        totale += _voce(base_dir / nome)
    src = base_dir / "src"
    if src.is_dir():
        for corrente, cartelle, file_src in os.walk(src, followlinks=False):
            for nome_dir in list(cartelle):
                if nome_dir == "__pycache__":
                    totale += _voce(Path(corrente) / nome_dir)
                    cartelle.remove(nome_dir)
            for nome_file in file_src:
                if nome_file.endswith(".pyc"):
                    totale += _voce(Path(corrente) / nome_file)
    for nome in _PRODOTTI_PULITA:
        totale += _voce(base_dir / nome)
    for pattern in _PATTERN_RADICE_PULITA:
        totale += _glob(base_dir, pattern)
    try:
        for p in base_dir.glob("diagnostica-*"):
            if p.is_dir():
                totale += _voce(p)
    except OSError:
        pass
    try:
        cartelle_lezioni = list((base_dir / "lezioni").iterdir())
    except OSError:
        cartelle_lezioni = []
    for lezione in cartelle_lezioni:
        try:
            if (
                lezione.name.startswith(".")
                or lezione.is_symlink()
                or not lezione.is_dir()
            ):
                continue
        except OSError:
            continue
        totale += _voce(lezione / "temp_slides")
        totale += _voce(lezione / ".cache" / "verify_frames")
        totale += _glob(lezione, "*.tmp.mp4")
        for cartella in (lezione / ".cache", lezione / ".cache" / "ppt_pdf"):
            totale += _glob(cartella, "*.tmp")
    return totale


def format_bytes(num: int) -> str:
    """12345678 -> '11.8 MB'."""
    valore = float(num)
    for unita in ("B", "KB", "MB", "GB", "TB"):
        if valore < 1024.0 or unita == "TB":
            return f"{valore:.1f} {unita}" if unita != "B" else f"{int(valore)} B"
        valore /= 1024.0
    return f"{valore:.1f} TB"


def descrizione_pulizia_cache(esito: Mapping[str, int]) -> str:
    """Riga di log della pulizia, COMPRESI i parziali vecchi rimossi.

    `clean_cache` restituisce da sempre `esito["parziali"]`, ma il messaggio di
    `main.py` lo ometteva: sembrava che la quarta voce non fosse stata toccata.
    Questa funzione e' il testo unico da usare nel log (una sola formulazione,
    con i conteggi forniti da `clean_cache`).
    """
    modelli = (
        f", modelli rimossi ({format_bytes(esito.get('model_bytes', 0))})"
        if esito.get("model_bytes", 0)
        else ""
    )
    # Lo spazio davvero liberato: i conteggi dicono COSA e' stato rimosso,
    # non quanto pesava. Senza, dopo una pulizia non si sapeva se il disco
    # avesse guadagnato 2 MB o 2 GB.
    liberati = (
        f", {format_bytes(esito['bytes'])} liberati" if esito.get("bytes", 0) else ""
    )
    return (
        f"Cache pulita: {esito.get('orphan_json', 0)} JSON orfani, "
        f"{esito.get('embed_npz', 0)} embedding oltre il tetto, "
        f"{esito.get('verify_frames', 0)} frame di verifica, "
        f"{esito.get('parziali', 0)} parziali vecchi{modelli}{liberati}."
    )


def clean_cache(
    cache_dir: Path,
    *,
    include_models: bool = False,
    clean_verify_frames: bool = True,
    active_keys: set[str] | None = None,
    extra_model_dirs: Sequence[Path] = (),
    clean_orphans: bool = True,
) -> dict[str, int]:
    """Pulizia sicura. Ritorna conteggi {'orphan_json': n, 'embed_npz': n,
    'verify_frames': n, 'parziali': n, 'model_bytes': b}.

    Non tocca mai: chiavi housekeeping (`pipeline_cache.KEEP_CACHE_STEMS`),
    modelli pesanti (salvo include_models=True), parziali di trascrizione
    recenti (la ripresa li usa).

    ``clean_orphans=False`` salta il passo 1 (JSON orfani). Serve alle cache
    delle lezioni: li' i materiali non sono nella cartella del progetto, quindi
    ``active_keys`` sarebbe vuoto e la pulizia cancellerebbe trascrizione e
    OCR di ogni lezione (minuti da rifare).
    """
    from pipeline_cache import clean_orphan_cache as _clean_orphan_cache
    from pipeline_cache import load_sync_report as _load_sync_report
    from pipeline_cache import save_sync_report as _save_sync_report
    from semantic_sync import _prune_embed_cache  # import locale: evita cicli

    esito: dict[str, int] = {
        "orphan_json": 0,
        "embed_npz": 0,
        "verify_frames": 0,
        "parziali": 0,
        "model_bytes": 0,
        "bytes": 0,
    }
    if not cache_dir.exists():
        return esito
    # Peso prima della pulizia: la differenza alla fine e' lo spazio liberato.
    # Costa una scansione in piu', ma `--clean-cache` e' manutenzione rara e
    # senza questo il log non diceva quanto si era guadagnato.
    prima = _dir_size(cache_dir)
    # 1. JSON orfani (slide/trascrizioni di run precedenti): con chiavi attive
    # rimuove solo ciò che non è housekeeping NE' di un input corrente.
    # ``active_keys`` e' il punto: lanciata da sola, la pulizia non conosce i
    # materiali della cartella e senza questo elenco cancellava anche le cache
    # di trascrizione e slide di QUESTA coppia (misurato: la run successiva
    # rifaceva OCR e Whisper da zero, minuti buttati).
    if clean_orphans:
        esito["orphan_json"] = _clean_orphan_cache(set(active_keys or ()), cache_dir=cache_dir)
    # 2. embedding content-addressed oltre il tetto (300 MB e 30 giorni).
    # La potatura dice quante voci ha rimosso: un secondo glob qui avrebbe
    # potuto guardare una cartella diversa da quella potata (era il difetto).
    # La cache è un'ottimizzazione: mai far fallire la pulizia per un prune.
    with contextlib.suppress(Exception):
        esito["embed_npz"] = _prune_embed_cache(cache_dir)
    # 3. frame di verifica del video precedente (rigenerati a ogni run).
    if clean_verify_frames:
        vf = cache_dir / "verify_frames"
        if vf.exists():
            try:
                frames = list(vf.glob("*.png"))
            except OSError:
                frames = []
            for f in frames:
                # Conta solo cio' che e' stato davvero rimosso: un file bloccato
                # (antivirus, ACL, share) resta sul disco, e dire "N frame
                # rimossi" quando N=0 faceva credere che lo spazio fosse libero.
                with contextlib.suppress(OSError):
                    f.unlink()
                    esito["verify_frames"] += 1
        # Il report dell'ultima run cita quei frame nei mismatches (tempo + slide):
        # cancellati i file, il riferimento resterebbe appeso a un file inesistente.
        # Azzeriamo il campo SOLO se abbiamo davvero rimosso qualcosa: il
        # verificatore conserva i PNG dei SOLI segmenti sbagliati, quindi una
        # verifica riuscita lascia la cartella vuota. Senza questo, --clean-cache
        # cancellava l'unica prova che il video era stato controllato.
        # Anche questa scrittura e' manutenzione: se il disco non collabora
        # non deve interrompere i passi 4 e 5 (parziali e modelli).
        if esito["verify_frames"]:
            # `_load_sync_report` puo' sollevare ValueError (JSON con byte
            # non UTF-8): sopprimere solo OSError faceva saltare i passi 4-5
            # dopo aver gia' cancellato i frame.
            with contextlib.suppress(OSError, ValueError):
                report = _load_sync_report(cache_dir=cache_dir)
                if report and report.get("frame_check") is not None:
                    report["frame_check"] = None
                    _save_sync_report(report, cache_dir=cache_dir)
    # 4. parziali di trascrizioni interrotte, vecchi: dopo una settimana non
    #    servono piu' a nessuno (se l'audio non e' stato rifatto, la run e'
    #    finita comunque). I recenti RESTANO: sono il punto della ripresa.
    parziali = cache_dir / PARZIALI_DIR
    if parziali.exists():
        scadenza = time.time() - PARZIALI_MAX_GIORNI * 86400
        try:
            voci_parziali = list(parziali.glob("*"))
        except OSError:
            voci_parziali = []
        for f in voci_parziali:
            with contextlib.suppress(OSError):
                if f.is_file() and f.stat().st_mtime < scadenza:
                    f.unlink()
                    # Ogni parziale e' una coppia .json + _resto.flac: contare
                    # tutti i file faceva dire "2 parziali" per UNA trascrizione
                    # interrotta (e "1" quando il flac mancava).
                    if f.suffix.lower() == ".json":
                        esito["parziali"] += 1
    # 5. modelli pesanti SOLO su richiesta esplicita.
    if include_models:
        cartelle_modelli = [cache_dir / nome for nome in _model_dirs(cache_dir)]
        # I modelli possono stare FUORI dalla cache della run (.env):
        # EMBEDDING_CACHE_DIR e OPENVINO_MODEL_DIR sono override supportati.
        # Quelle cartelle PERO' possono contenere anche file dell'utente: si
        # rimuovono solo le sotto-cartelle riconosciute come modelli, mai
        # la cartella generica.
        for esterna in extra_model_dirs:
            if not esterna.is_dir() or esterna.resolve() == cache_dir.resolve():
                continue
            # main.py passa DIRETTAMENTE i percorsi configurati, che di default
            # SONO gia' le cartelle modello (`.../.cache/embedding_model`,
            # `.../whisper_openvino_small`): guardare solo le sotto-cartelle
            # lasciava i GB sul disco. La cartella generica resta protetta.
            if (
                not esterna.is_symlink()
                and (
                    esterna.name == EMBEDDING_MODEL_DIR
                    or esterna.name.startswith(OPENVINO_MODEL_PREFIX)
                )
            ):
                cartelle_modelli.append(esterna)
            # ACL negate / share di rete: la cache e' un'ottimizzazione, una
            # cartella illeggibile non deve far fallire la pulizia.
            try:
                sotto = list(esterna.iterdir())
            except OSError:
                sotto = []
            cartelle_modelli.extend(
                p
                for p in sotto
                if p.is_dir() and not p.is_symlink()
                and (p.name == EMBEDDING_MODEL_DIR or p.name.startswith(OPENVINO_MODEL_PREFIX))
            )
        for cartella in dict.fromkeys(cartelle_modelli):
            if cartella.exists():
                try:
                    peso = sum(
                        f.stat().st_size
                        for f in cartella.rglob("*")
                        if f.is_file() and not f.is_symlink()
                    )
                except OSError:
                    peso = 0
                shutil.rmtree(cartella, ignore_errors=True)
                # `ignore_errors=True` non dice se ha funzionato: con una
                # cartella in sola lettura i byte venivano conteggiati come
                # recuperati pur essendo ancora li'.
                if not cartella.exists():
                    esito["model_bytes"] += peso
    esito["bytes"] = max(0, prima - _dir_size(cache_dir))
    return esito


def svuota_cache(cache_dir: Path, *, tieni_modelli: bool = True) -> dict[str, int]:
    """Svuota la cache di run, tenendo i modelli ML (default): pulisci.bat.

    Prima ``pulisci.bat`` faceva ``rd /s /q`` su tutta la cache: un doppio clic
    cancellava anche i 2,6 GB di modelli e la run dopo ci metteva decine di
    minuti a riscaricarli. Qui si rimuove tutto il resto (JSON, embedding
    content-addressed, parziali, frame di verifica, report) e si saltano solo
    le cartelle dei pesi ML, salvo ``tieni_modelli=False`` (``--modelli``).

    Ritorna ``{'rimossi': n, 'tenuti': m, 'errori': k}``: voci di primo
    livello cancellate, modelli preservati, voci che il sistema non ha
    lasciato eliminare (ACL, file aperto, antivirus).
    """
    esito = {"rimossi": 0, "tenuti": 0, "errori": 0}
    parziali_totali = 0
    if not cache_dir.is_dir():
        return esito
    try:
        voci = sorted(cache_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        # Cache illeggibile: si segnala, non si finge che sia vuota.
        esito["errori"] += 1
        return esito
    for voce in voci:
        # Un symlink non si segue mai: si elimina il link, non il bersaglio.
        if (
            tieni_modelli
            and voce.is_dir()
            and not _e_link(voce)
            and _voce_e_modello(voce.name)
        ):
            esito["tenuti"] += 1
            rimossi_parziali, errori_parziali = _rimuovi_parziali_modello(voce)
            parziali_totali += rimossi_parziali
            esito["errori"] += errori_parziali
            continue
        try:
            if _e_link(voce):
                _rimuovi_link(voce)
            elif voce.is_dir():
                shutil.rmtree(voce)
            else:
                voce.unlink()
        except OSError:
            esito["errori"] += 1
            continue
        esito["rimossi"] += 1
    if parziali_totali:
        esito["parziali"] = parziali_totali
    return esito


def riepilogo_svuotamento(esito: Mapping[str, int]) -> str:
    """Riga di log di ``svuota_cache`` (la stampa pulisci.bat)."""
    testo = (
        f"rimossi {int(esito.get('rimossi', 0))} elementi, "
        f"errori {int(esito.get('errori', 0))}"
    )
    tenuti = int(esito.get("tenuti", 0))
    if tenuti:
        testo += f", {tenuti} modelli ML tenuti (si rimuovono con --modelli)"
    parziali = int(esito.get("parziali", 0))
    if parziali:
        testo += f", {parziali} file di modello incompleti rimossi"
    return testo
