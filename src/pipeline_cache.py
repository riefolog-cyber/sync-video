#!/usr/bin/env python3
"""Cache JSON della pipeline (P2: estrazione da main.py, shim-compatibile).

Primitive di cache content-addressed: hash file, lettura/scrittura JSON,
pulizia cache orfane. ``main.py`` le re-esporta tali e quali, quindi
``from main import X`` (forma usata dai test) continua a funzionare.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path

from config import CACHE_DIR, atomic_write_text, log
from numeri_json import numero_finito

# Chiavi "housekeeping" che NON sono cache di contenuto: vanno conservate
# (updates_check = TTL PyPI, fastembed_ab = report A/B, sync_report =
# report ultima run, timeline_finale = timeline validata dell'ultima run
# letta da analysis_sync.py, machine_setup = fatti hardware, hardware = profilo
# hardware + encoder ffmpeg di questa macchina, openvino_attempt = tentativo
# GPU incompiuto: cancellarlo alla pulizia di avvio disattiverebbe per sempre
# il ripiego automatico su CPU dopo un crash nativo).
KEEP_CACHE_STEMS = frozenset(
    {
        "machine_setup",
        "updates_check",
        "fastembed_ab",
        "sync_report",
        "sync_report_precedente",
        "timeline_finale",
        "hardware",
        "openvino_attempt",
        # pin_overrides e' uno stato VIVO: config lo legge a import per
        # applicare il pin approvato da un A/B. Cancellarlo come orfano
        # faceva tornare il vecchio pin e disinstallare l'aggiornamento.
        "pin_overrides",
        # Stato del monitor modelli embedding (scripts/check_embedding_models.py):
        # cancellarlo a ogni run faceva ripartire da zero la cronologia dei
        # candidati gia' valutati, con lo stesso allarme a ogni avvio.
        "embedding_model_check",
        # Checkpoint di avanzamento della run (pipeline_progress): dice dove
        # si e' fermata la run precedente e non e' una cache orfana.
        "run_progress",
        # Anteprime delle slide (data URI) per il riepilogo: le riusa
        # --solo-riepilogo per riscrivere la pagina con le miniature.
        "anteprime_slide",
    }
)


def clean_orphan_cache(active_keys: set[str], cache_dir: Path | None = None) -> int:
    """Rimuove i .json che non matchano le chiavi attive. Mai housekeeping.

    ``cache_dir``: cartella da pulire (default: la cache del progetto). I test
    la passano esplicita indirizzando il wrapper in main, che inietta la
    propria CACHE_DIR patchabile.
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    if not cd.exists():
        return 0
    try:
        # Anche l'ITERAZIONE di ``glob`` puo' sollevare OSError (cartella con
        # ACL negate o share sparita): la pulizia e' housekeeping e non deve
        # far fallire l'avvio con un traceback.
        file_cache = list(cd.glob("*.json"))
    except OSError:
        return 0
    removed = 0
    for cache_file in file_cache:
        key = cache_file.stem
        if key in KEEP_CACHE_STEMS:
            continue
        if key not in active_keys:
            try:
                cache_file.unlink()
            except OSError as e:
                # La pulizia è housekeeping: un file bloccato (antivirus,
                # editor) non deve abortire l'avvio.
                log.debug("   🧹 Cache orfana non rimossa (%s): %s", cache_file.name, e)
                continue
            removed += 1
            log.debug("   🧹 Cache orfana rimossa: %s", cache_file.name)
    return removed


def save_final_timeline(
    timeline: dict[int, float],
    total_duration: float,
    cache_dir: Path | None = None,
    *,
    sequence: Sequence[tuple[int, float]] | None = None,
) -> None:
    """Persiste la timeline finale come timeline_finale.json (per analysis_sync.py).

    Se la scrittura fallisce il file precedente viene RIMOSSO: la scrittura
    atomica lo lascerebbe intatto, e ``analysis_sync.py`` lo leggerebbe come la
    timeline di QUESTA run, riportando falsi mismatch su un video che non ha
    usato quei confini. Meglio nessun file (la verifica si ferma e lo dice) che
    un file sbagliato.
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    path = cd / "timeline_finale.json"
    try:
        cd.mkdir(parents=True, exist_ok=True)
        if not math.isfinite(float(total_duration)):
            raise ValueError(f"total_duration non finita: {total_duration!r}")
        entries: list[dict[str, float]] = []
        if sequence is not None:
            # Sequenza MOSTRATA: puo' contenere lo stesso numero di slide piu'
            # volte (--skip-slides), che un dict per numero non rappresenta.
            # Va ordinata per tempo: intervalli negativi altrimenti prodotti.
            ordinata = sorted(sequence, key=lambda voce: float(voce[1]))
            starts = [float(t) for _, t in ordinata]
            for i, (s, t) in enumerate(ordinata):
                end = starts[i + 1] if i + 1 < len(starts) else total_duration
                entries.append(
                    {"slide": int(s), "start": round(float(t), 3), "end": round(float(end), 3)}
                )
        else:
            # Ordinare per TEMPO di inizio, non per numero di slide: una
            # timeline non monotonica produrrebbe `end < start`.
            ordered = sorted(timeline, key=lambda s: float(timeline[s]))
            for i, s in enumerate(ordered):
                end = (
                    float(timeline[ordered[i + 1]]) if i + 1 < len(ordered) else total_duration
                )
                entries.append({"slide": s, "start": round(float(timeline[s]), 3), "end": round(float(end), 3)})
        atomic_write_text(path, json.dumps(entries, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, TypeError, OverflowError) as e:
        # Contratto: se la scrittura fallisce il file precedente viene RIMOSSO,
        # e i dati non validi restano un errore OSError per i chiamanti.
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
        if isinstance(e, OSError):
            raise
        raise OSError(f"timeline non valida: {e}") from e
    log.info("   Timeline finale salvata in cache per la verifica (timeline_finale.json).")


def _sanitizza_str(s: str) -> str:
    """Rimuove surrogati Unicode isolati (U+D800): `json.dumps(ensure_ascii=False)`
    + scrittura UTF-8 altrimenti solleverebbe `UnicodeEncodeError`."""
    return s.encode("utf-8", "replace").decode("utf-8")


def _json_sanitizzato(obj: object, _in_corso: set[int] | None = None) -> object:
    """Copia `obj` sostituendo float non finiti (NaN/Infinity) con 0.0, ricorrente
    in dict/list/tuple; pulisce stringhe e CHIAVI; rifiuta cicli e collisioni."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0.0
    if isinstance(obj, str):
        return _sanitizza_str(obj)
    if isinstance(obj, (dict, list, tuple)):
        in_corso = _in_corso if _in_corso is not None else set()
        oid = id(obj)
        if oid in in_corso:
            raise ValueError("riferimento ciclico")
        in_corso.add(oid)
        try:
            if isinstance(obj, dict):
                result: dict[str, object] = {}
                for k, v in obj.items():
                    key = _sanitizza_str(k if isinstance(k, str) else str(k))
                    if key in result:
                        raise ValueError(f"collisione chiave JSON: {key!r}")
                    result[key] = _json_sanitizzato(v, in_corso)
                return result
            return [_json_sanitizzato(v, in_corso) for v in obj]
        finally:
            in_corso.discard(oid)
    return obj


# Cartelle di cache per cui in QUESTA run e' gia' stato conservato il report
# della run precedente: la prima scrittura di `save_sync_report` copia
# `sync_report.json` in `sync_report_precedente.json`, le successive no
# (altrimenti dry-run/riparazioni sposterebbero il riferimento su un report
# parziale della run nuova). La chiave e' la cartella, non un flag unico:
# due cache diverse nello stesso processo (test, piu' main() in fila) non si
# scambiano lo stato. `resetta_snapshot_report()` riarma tutto a inizio run.
_REPORT_PRECEDENTE_SALVATO: set[str] = set()


def resetta_snapshot_report() -> None:
    """Riarma lo snapshot del report precedente (all'inizio di ogni run)."""
    _REPORT_PRECEDENTE_SALVATO.clear()


def _chiave_cache(cd: Path) -> str:
    try:
        return str(cd.resolve())
    except OSError:
        return str(cd)


def save_sync_report(report: dict[str, object], cache_dir: Path | None = None) -> bool:
    """Scrive sync_report.json in cache. True solo se la scrittura e' riuscita.

    Il valore di ritorno serve a `main._save_sync_report`: segnare la run come
    "report generato" anche quando la scrittura e' fallita faceva conservare,
    ad un abort successivo, i segmenti del run PRECEDENTE rimasti sul disco.
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    chiave = _chiave_cache(cd)
    if chiave not in _REPORT_PRECEDENTE_SALVATO:
        _REPORT_PRECEDENTE_SALVATO.add(chiave)
        try:
            vecchio = cd / "sync_report.json"
            if vecchio.exists():
                # Atomico come il report vero: un crash a meta' non lascia uno
                # snapshot troncato che il riepilogo leggerebbe come "precedente".
                atomic_write_text(
                    cd / "sync_report_precedente.json",
                    vecchio.read_text(encoding="utf-8"),
                )
        except OSError:
            pass
    try:
        atomic_write_text(
            cd / "sync_report.json",
            json.dumps(_json_sanitizzato(report), ensure_ascii=False, indent=2, allow_nan=False),
        )
        log.debug("   Report di sincronizzazione salvato in cache (sync_report.json).")
        return True
    except OSError:
        log.debug("   Impossibile salvare il report di sincronizzazione (ignorato).")
        return False
    except (TypeError, ValueError, OverflowError, RecursionError):
        # `json.dumps` puo' sollevare per oggetti non serializzabili, riferimenti
        # ciclici o strutture troppo annidate: un report incoerente non deve
        # uccidere la pipeline. `allow_nan=False` rifiuta NaN/Infinity (JSON invalido).
        log.debug("   Report di sincronizzazione non serializzabile (ignorato).")
        return False


def load_sync_report(cache_dir: Path | None = None) -> dict[str, object] | None:
    """Legge ``sync_report.json`` dalla cache (None se assente o illeggibile).

    È l'artefatto che descrive cosa è finito a schermo: rileggerlo deve costare
    un file, non una pipeline (vedi la revisione dei confini in main.py).
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    path = cd / "sync_report.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def audio_duration_from_report(report: Mapping[str, object]) -> float | None:
    """Durata audio dichiarata dalla run nel report, o None se non e' valida.

    E' la durata su cui la timeline e il video sono stati COSTRUITI. Preferirla
    a una nuova decodifica del file (``analysis_sync``) evita di ridecodificare
    minuti di audio e, soprattutto, verifica il video contro l'audio di QUELLA
    run invece che contro un file che nel frattempo puo' essere stato
    sostituito (a run finita l'utente rifà il podcast: il video vecchio resta
    montato sul primo).

    Un valore non numerico, booleano, non finito o <= 0 vale come assente: e'
    un report scritto da una versione che non lo garantiva, o corrotto.
    """
    durata = numero_finito(report.get("audio_duration"))
    if durata is None or durata <= 0:
        return None
    return durata


def audio_duration_drift(
    run_seconds: float, file_seconds: float | None, *, tolerance: float = 1.0
) -> float | None:
    """Scarto fra la durata della run e quella del file audio, se conta.

    ``None`` quando il file non e' misurabile (ffmpeg assente, file sparito) o
    lo scarto sta nella tolleranza. La tolleranza e' 1s: i muxer arrotondano al
    frame e un video corretto non deve far gridare al lupo, mentre un audio
    sostituito sbaglia di decine di secondi.
    """
    if file_seconds is None:
        return None
    scarto = abs(float(file_seconds) - float(run_seconds))
    return scarto if scarto > tolerance else None


def _mtime_o_zero(path: Path) -> float:
    """mtime del file, o 0.0 se e' sparito/irraggiungibile.

    Un file puo' sparire fra glob e stat (antivirus, pulizia concorrente): la
    cache non deve mai uccidere --review o --solo-accessori per una corsa cosi'.
    """
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def latest_transcript_words(cache_dir: Path | None = None, preferred_key: str | None = None) -> list[dict]:
    """Parole della trascrizione più recente in cache (vuota se non c'è).

    Serve alla revisione dei report scritti prima del controllo incrociato: lì
    ``mentions_off`` non esiste e va ricalcolato dalle parole. Il nome del file
    contiene la chiave della cache (modello, lingua, beam): la più recente è
    quella coerente col report che le sta accanto.

    ``preferred_key`` (se presente) ha la precedenza: è la chiave che la run
    ha effettivamente usato, quindi le sue parole sono quelle giuste anche se
    un'altra trascrizione è più recente. Si prova prima la variante con le zone
    ricucite (``_gap``), poi la base.
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    if not isinstance(preferred_key, str):
        preferred_key = None
    if preferred_key:
        for suffix in ("_gap", ""):
            path = cd / f"{preferred_key}{suffix}.json"
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                log.debug("   Trascrizione in cache illeggibile (%s): %s", path, e)
                continue
            words = data.get("words_raw") if isinstance(data, dict) else None
            if isinstance(words, list) and words:
                return [w for w in words if isinstance(w, dict)]

    try:
        candidati = sorted(cd.glob("transcript_*.json"), key=_mtime_o_zero, reverse=True)
    except OSError as e:
        # ACL negate o share sparita: `clean_orphan_cache` gia' protegge
        # l'iterazione, `--review` no e moriva con un traceback.
        log.debug("   Trascrizioni in cache non elencabili (%s): %s", cd, e)
        return []
    for path in candidati:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.debug("   Trascrizione in cache illeggibile (%s): %s", path, e)
            continue
        words = data.get("words_raw") if isinstance(data, dict) else None
        if isinstance(words, list) and words:
            return [w for w in words if isinstance(w, dict)]
    return []


def latest_slides_cache(cache_dir: Path | None = None) -> tuple[list[str], list[str]]:
    """(slide_files, slide_texts) dalla cache slide più recente, o vuoti.

    Serve a ``--solo-accessori``: senza rifare OCR si riprendono le slide già
    renderizzate per rigenerare capitoli e foglio anteprime. Tra più cache
    (PDF diversi) si prende la più recente i cui file immagine esistono ancora;
    una cache illeggibile o parziale si salta.
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    try:
        candidati = sorted(cd.glob("slides_*.json"), key=_mtime_o_zero, reverse=True)
    except OSError as e:
        log.debug("   Cache slide non elencabili (%s): %s", cd, e)
        return [], []
    for path in candidati:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.debug("   Cache slide illeggibile (%s): %s", path, e)
            continue
        if not isinstance(data, dict):
            continue
        files = data.get("slide_files")
        texts = data.get("slide_texts")
        if not (isinstance(files, list) and isinstance(texts, list) and files):
            continue
        if not all(isinstance(f, str) and Path(f).is_file() for f in files):
            continue
        return [str(f) for f in files], [str(t) for t in texts]
    return [], []


# Memo in-process degli hash di file: (percorso, byte, mtime_ns) -> md5.
# Una run hashava lo STESSO audio 3-5 volte (all'avvio, a ogni verifica
# "audio cambiato durante la run", per la chiave di riuso): su un podcast da
# due ore sono ~150 MB riletti ogni volta. Se il file cambia, dimensione o
# mtime cambiano e l'hash viene ricalcolato: il controllo resta efficace.
# Un file riscritto mantenendo ESATTAMENTE dimensione e mtime (stesso istante
# a 100ns) resta fuori dalla garanzia, come gia' per il riuso del video.
_HASH_CACHE: dict[tuple[str, int, int], str] = {}
_HASH_CACHE_MAX = 32


def file_hash(path: Path) -> str:
    """MD5 streaming del contenuto di un file (memoizzato per stat)."""
    try:
        stat = path.stat()
        chiave: tuple[str, int, int] | None = (str(path), stat.st_size, stat.st_mtime_ns)
    except OSError:
        chiave = None
    if chiave is not None:
        noto = _HASH_CACHE.get(chiave)
        if noto is not None:
            # Un accesso riporta la voce in fondo (pop + set: in un dict
            # ordinato riassegnare una chiave esistente non la sposta).
            del _HASH_CACHE[chiave]
            _HASH_CACHE[chiave] = noto
            return noto
    md5 = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            md5.update(block)
    digest = md5.hexdigest()
    if chiave is not None:
        if len(_HASH_CACHE) >= _HASH_CACHE_MAX:
            # Si butta via la voce PIU' VECCHIA (un dict tiene l'ordine di
            # inserimento), non tutte: svuotare la cache a ogni tetto faceva
            # ricalcolare anche gli hash appena messi. Un accesso riporta la
            # voce in fondo, cosi' e' una LRU vera.
            _HASH_CACHE.pop(next(iter(_HASH_CACHE)))
        _HASH_CACHE[chiave] = digest
    return digest


def cache_path(key: str, cache_dir: Path | None = None, *, create: bool = True) -> Path:
    """Percorso del file di cache per una data chiave.

    ``create=False`` non crea la cartella: la LETTURA di una cache non deve
    scrivere nulla su disco (una syscall di `mkdir` a ogni lettura, e una
    cartella che spunta per un file che non c'e').
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    if create:
        cd.mkdir(parents=True, exist_ok=True)
    return cd / f"{key}.json"


def load_cache(key: str, cache_dir: Path | None = None) -> dict | None:
    """Carica dati dalla cache, o None se non presente/corrotto."""
    path = cache_path(key, cache_dir, create=False)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        # Un file assente (FileNotFoundError) e' un OSError come gli altri:
        # niente stat previa, che era una syscall in piu' e una corsa aperta
        # fra il controllo e la lettura.
        log.debug("   Cache corrotta (%s), ignoro: %s", key, e)
        return None
    return data if isinstance(data, dict) else None


def save_cache(key: str, data: dict, cache_dir: Path | None = None) -> None:
    """Salva dati nella cache (errore di scrittura ignorato: è un'ottimizzazione).

    La cache non deve mai uccidere una run che ha già il risultato in mano:
    disco pieno, ACL o share di rete in sola lettura costano un ricalcolo alla
    prossima esecuzione, non la run corrente.
    """
    try:
        atomic_write_text(
            cache_path(key, cache_dir),
            json.dumps(_json_sanitizzato(data), ensure_ascii=False, indent=2, allow_nan=False),
        )
        log.debug("   Cache salvata: %s", key)
    except (OSError, TypeError, ValueError, OverflowError, RecursionError) as e:
        # La cache e' un'ottimizzazione: un dato non serializzabile non deve
        # uccidere una run che ha gia' il risultato in mano.
        log.debug("   Cache non salvata (%s): %s", key, e)
