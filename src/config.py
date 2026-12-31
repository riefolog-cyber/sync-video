#!/usr/bin/env python3
"""
Configurazione centralizzata per il pipeline slide-audio.
Costanti, argparse, logging e setup automatico dipendenze.
"""

import argparse
import atexit
import contextlib
import json
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import ui
from hardware import PYTHON_MAX as _PYTHON_MAX
from hardware import PYTHON_MIN as _PYTHON_MIN
from hardware import VIDEO_ENCODER_CHOICES, disk_free_bytes, memory_tier, project_root, ram_total_bytes

# stdout/stderr in UTF-8 con fallback 'replace': evita UnicodeEncodeError
# (codice cp1252 di Windows) quando il bootstrap stampa emoji (es. ⏳ 🔧).
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        with contextlib.suppress(ValueError, OSError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


# LOGGING (setup minimo prima del bootstrap): definito QUI, prima della
# lettura del .env che avviene durante l'import. Se un .env rotto facesse
# scattare un avviso quando `log` non esiste ancora, l'NameError ucciderebbe
# l'import e con lui --version, --help e verifica_pc.
FORMATO_LOG = "%(levelname)-5s | %(message)s"
_COLORE_LIVELLO = {
    logging.DEBUG: ui.GRIGIO,
    logging.INFO: ui.CIANO,
    logging.WARNING: ui.GIALLO,
    logging.ERROR: ui.ROSSO,
    logging.CRITICAL: ui.ROSSO,
}


class _LivelloColorato(logging.Formatter):
    """Colora il LIVELLO nel log, solo su un terminale vero.

    Il colore lo decide `ui.colora()`, che non emette niente quando l'output
    e' rediretto (file, pipe, suite di test) o con `NO_COLOR`: un log su disco
    non deve contenere ESC. Il file handler ha il suo Formatter, quindi resta
    pulito comunque.
    """

    def format(self, record: logging.LogRecord) -> str:
        originale = record.levelname
        colore = _COLORE_LIVELLO.get(record.levelno)
        if colore:
            record.levelname = ui.colora(originale, colore)
        try:
            return super().format(record)
        finally:
            # Il record e' condiviso con gli altri handler (file): va lasciato
            # com'era, altrimenti anche il file si prenderebbe i codici ANSI.
            record.levelname = originale


logging.basicConfig(level=logging.INFO, format=FORMATO_LOG)
for _handler in logging.getLogger().handlers:
    _handler.setFormatter(_LivelloColorato(FORMATO_LOG))
log = logging.getLogger("slide2video")


def _load_env_file(path: Path) -> None:
    """Carica un file .env nell'ambiente (senza sovrascrivere variabili esistenti).

    Gestisce:
    - Commenti inline: ``KEY=value # commento``
    - Prefisso ``export``: ``export KEY=value``
    - BOM all'inizio del file
    - Virgolette singole/doppie attorno al valore

    Un file non leggibile o non UTF-8, e una chiave con caratteri strani,
    non devono uccidere l'import: si avvisa e si prosegue senza quelle
    variabili (altrimenti morivano anche --version, --help e verifica_pc).
    """
    if not path.exists():
        return
    # Rimuovi BOM se presente (utf-8-sig gestisce automaticamente)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as e:
        log.warning("   ⚠️  Impossibile leggere il .env '%s' (%s): variabili non caricate.", path, e)
        return
    for raw_line in content.splitlines():
        line = raw_line.strip()
        # Salta righe vuote e commenti completi
        if not line or line.startswith("#"):
            continue
        # Rimuovi prefisso "export " se presente (stile bash)
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        # os.environ accetta solo identificatori: una chiave con spazi,
        # trattini o che inizia con un numero faceva sollevare ValueError
        # qui, durante l'import del modulo. Meglio saltarla con un avviso
        # che nomina il file e la riga colpevole.
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            log.warning(
                "   ⚠️  Chiave non valida nel .env '%s': %r (servono lettere, cifre o '_', "
                "primo carattere non numerico); riga ignorata.",
                path,
                key,
            )
            continue
        # Rimuovi commenti inline (solo se non dentro virgolette)
        value = value.strip()
        if value.startswith(('"', "'")):
            quote = value[0]
            # Cerca la chiusura della virgoletta (prima di un eventuale commento)
            end_quote = value.find(quote, 1)
            # Virgoletta di apertura SENZA chiusura: il valore è malformato. Prima
            # si entrava nell'else e si tagliava al '#', restituendo anche
            # l'apostrofo (`T_A="ciao # nota` -> `"ciao`): la variabile risultava
            # valorizzata con spazi e virgolette, che un _env_int/_env_float
            # rifiutava con un avviso fuorviante ("non numerica") invece di
            # segnalare il .env rotto. Meglio togliere il commento come nel caso
            # senza virgolette e lasciare che l'errore emerga sul valore, che è
            # il vero contenuto scritto dall'utente.
            value = (
                value[1:end_quote]
                if end_quote != -1
                else value.split("#", 1)[0].strip().strip(quote)
            )
        else:
            value = value.split("#")[0].strip()
        if key and key not in os.environ:
            os.environ[key] = value


def _env_path() -> Path:
    """Percorso del .env del progetto: la radice, non la cartella di config.py.

    Il file sta in radice, accanto alla cartella del codice. Cercarlo vicino a questo modulo
    (che puo' stare in `src/`, o dentro lo ZIP) lo rendeva invisibile: le
    impostazioni scritte li' non venivano mai lette, senza alcun avviso.
    """
    return project_root() / ".env"


# Carica .env se presente (prima di argparse)
_load_env_file(_env_path())


def _env_int(name: str, default: int) -> int:
    """Legge una variabile d'ambiente come intero, con fallback al default."""
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    # Python accetta "1_000" come 1000: una variabile d'ambiente sporca non
    # deve essere silenziosamente interpretata come un valore valido.
    if not re.fullmatch(r"[+-]?[0-9]+", value.strip()):
        log.warning("   Variabile %s non numerica ('%s'), uso default %d.", name, value, default)
        return default
    try:
        return int(value)
    except ValueError:
        log.warning("   Variabile %s non numerica ('%s'), uso default %d.", name, value, default)
        return default


def _env_int_positivo(name: str, default: int) -> int:
    """Come `_env_int`, ma scarta zero e negativi con un messaggio azionabile."""
    valore = _env_int(name, default)
    if valore <= 0:
        log.warning(
            "   Variabile %s non valida ('%s'): deve essere un intero positivo "
            "(es. %s=300); uso default %d.",
            name,
            os.environ.get(name),
            name,
            default,
        )
        return default
    return valore


def _env_int_non_negativo(name: str, default: int) -> int:
    """Come `_env_int`, ma scarta i negativi (lo zero e' ammesso)."""
    valore = _env_int(name, default)
    if valore < 0:
        log.warning(
            "   Variabile %s non valida ('%s'): deve essere un intero >= 0 "
            "(es. %s=%d); uso default %d.",
            name,
            os.environ.get(name),
            name,
            default,
            default,
        )
        return default
    return valore


# Classe di memoria della macchina: 'basso' (< 6 GB), 'medio' (< 12 GB),
# 'alto', 'ignoto'. Governa i batch size (whisper ed embedding), che sono
# memoria di picco: il modello di embedding da solo tiene ~4,3 GB residenti.
#
# Si usa la RAM TOTALE e non quella disponibile perche' questi valori finiscono
# anche dentro le chiavi di cache (vedi DEFAULT_EMBED_BATCH): un default che
# oscilla a ogni run invaliderebbe la cache a ogni run.
_RAM_TIER = memory_tier(ram_total_bytes())


def _env_float(name: str, default: float) -> float:
    """Legge una variabile d'ambiente come float, con fallback al default."""
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    if not re.fullmatch(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", value.strip()):
        log.warning("   Variabile %s non numerica ('%s'), uso default %s.", name, value, default)
        return default
    try:
        numero = float(value)
    except ValueError:
        log.warning("   Variabile %s non numerica ('%s'), uso default %s.", name, value, default)
        return default
    if not math.isfinite(numero):
        log.warning("   Variabile %s non finita ('%s'), uso default %s.", name, value, default)
        return default
    return numero


def _env_float_con_minimo(
    name: str, default: float, minimo: float, incluso: bool = True
) -> float:
    """Come `_env_float`, ma applica lo stesso range della CLI.

    I flag semantici della CLI rifiutano i valori fuori range con un errore che
    nomina il flag; i corrispondenti valori del .env li accettavano in silenzio
    (min_z negativo disattivava l'avviso, temperature negativa diventava un
    argmax). .env e CLI non possono divergere sullo stesso parametro.
    """
    valore = _env_float(name, default)
    valido = valore >= minimo if incluso else valore > minimo
    if not valido:
        log.warning(
            "   Variabile %s non valida ('%s'): deve essere %s %s; uso default %s.",
            name,
            os.environ.get(name),
            ">=" if incluso else ">",
            minimo,
            default,
        )
        return default
    return valore


def _env_frazione(name: str, default: float, minimo: float = 0.0, massimo: float = 1.0) -> float:
    """Come `_env_float`, ma richiede un valore dentro [minimo, massimo].

    `argparse` applica il `type` ai default che sono stringhe ma non il
    controllo sui valori numerici: `MIN_ANCHOR_COVERAGE=2` nel .env faceva
    scattare il gate su OGNI run, mentre lo stesso valore in CLI dava exit 2.
    """
    valore = _env_float(name, default)
    if not minimo <= valore <= massimo:
        log.warning(
            "   Variabile %s non valida ('%s'): deve stare tra %s e %s; uso default %s.",
            name,
            os.environ.get(name),
            minimo,
            massimo,
            default,
        )
        return default
    return valore


def _env_float_positivo(name: str, default: float) -> float:
    """Come `_env_float`, ma scarta zero e negativi (serve a SEMANTIC_WINDOW)."""
    valore = _env_float(name, default)
    if valore <= 0:
        log.warning(
            "   Variabile %s non valida ('%s'): deve essere > 0; uso default %s.",
            name,
            os.environ.get(name),
            default,
        )
        return default
    return valore


def _logical_cpus() -> int:
    """CPU logiche viste dal sistema (fallback 4 se non rilevabili)."""
    return os.cpu_count() or 4


def _physical_cpus() -> int | None:
    """Core fisici, o None se non rilevabili.

    Catena di probe, dal piu' affidabile al piu' grezzo. Tutti falliscono
    in modo difensivo (stessa natura di machine_setup.py): una macchina
    senza psutil e senza wmic deve comunque restare usabile.

    Attenzione: se questo restituisce None, ``auto_thread_budget`` ripiega
    sui core LOGICI, e su una CPU con SMT (es. i7-12700H: 14 fisici, 20
    logici) i thread si agganciano ai fratelli hyperthreading invece che
    ai core veri: piu' thread, non piu' velocita'. E' il motivo per cui i
    tetti 12 di embed/video esistono.
    """
    # 1. psutil, se presente.
    try:
        import psutil

        fisici = psutil.cpu_count(logical=False)
        if fisici:
            return int(fisici)
    except Exception:
        pass
    # 2. Windows senza dipendenze: conta le coppie (core, gruppo) che
    #    GetLogicalProcessorInformationEx(RelationProcessorCore) espone.
    #    Sopra i 64 processori logici servirebbe aggregare i gruppi: in
    #    quel caso si rimane a None e si ripiega sui logici.
    if sys.platform == "win32":
        try:
            return _physical_cpus_win32()
        except Exception:
            pass
        # 3. wmic: rimosso da Windows 11 24H2+, tenuto per Windows vecchi.
        try:
            import subprocess

            out = subprocess.run(
                ["wmic", "cpu", "get", "NumberOfCores", "/value"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            nuclei = [int(line.split("=", 1)[1]) for line in out.splitlines() if "NumberOfCores" in line]
            if nuclei:
                return sum(nuclei)
        except Exception:
            pass
    # 4. Linux senza dipendenze: /proc/cpuinfo espone "physical id" (socket)
    #    e "core id"; i core fisici sono le coppie distinte dei due.
    elif sys.platform.startswith("linux"):
        try:
            import pathlib

            socket_e_core: set[tuple[str, str]] = set()
            socket = core = ""
            def fine_blocco() -> None:
                nonlocal socket, core
                if socket and core:
                    socket_e_core.add((socket, core))
                    socket = core = ""

            for riga in pathlib.Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if ":" not in riga:
                    fine_blocco()  # fine del blocco con riga vuota (formato usuale)
                    continue
                chiave, _, valore = riga.partition(":")
                chiave = chiave.strip().lower()
                valore = valore.strip()
                if chiave == "processor" and (socket or core):
                    # Alcune varianti di /proc/cpuinfo non separano i blocchi
                    # con righe vuote: senza questo, la coppia (socket, core)
                    # del processore precedente veniva sovrascritta e il
                    # conteggio dei core fisici restava basso.
                    fine_blocco()
                if chiave == "physical id":
                    socket = valore
                elif chiave == "core id":
                    core = valore
            if socket and core:
                socket_e_core.add((socket, core))
            if socket_e_core:
                return len(socket_e_core)
        except Exception:
            pass
    # 5. macOS: hw.physicalcpu e' il numero di core fisici.
    elif sys.platform == "darwin":
        try:
            import subprocess

            out = subprocess.run(
                ["sysctl", "-n", "hw.physicalcpu"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
            if out.isascii() and out.isdigit():
                numero = int(out)
                if numero > 0:
                    return numero
        except Exception:
            pass
    return None


def _physical_cpus_win32() -> int | None:
    """Core fisici su Windows via ctypes, senza dipendenze.

    Ogni record restituito da GetLogicalProcessorInformationEx con
    RelationProcessorCore descrive UN core fisico (con i suoi gruppi e la
    maschera dei fratelli SMT dentro). Basta quindi contare i record: non
    serve interpretare i campi della union.

    None se l'API non e' disponibile, se il processore supera i 64 thread
    logici (l'informazione e' divisa in gruppi e va aggregata: non lo
    gestiamo, si ripiega sui logici) o se il buffer non e' leggibile.
    """
    import ctypes
    import struct
    from ctypes import wintypes

    relation_processor_core = 0
    # typeshed dichiara `windll` solo per Windows: passando da una variabile
    # `Any` la riga passa su tutte e tre le piattaforme senza un `type: ignore`
    # che, proprio su win32, non mascherebbe niente (warn_unused_ignores).
    ctypes_any: Any = ctypes
    kernel32 = ctypes_any.windll.kernel32
    kernel32.GetLogicalProcessorInformationEx.argtypes = [
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetLogicalProcessorInformationEx.restype = wintypes.BOOL

    logici = os.cpu_count() or 0
    if logici > 64:
        return None  # serve aggregare i gruppi: fuori portata, si usa il logico

    # Prima chiamata con buffer nullo: torna solo la dimensione in byte.
    dimensione = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(relation_processor_core, None, ctypes.byref(dimensione))
    if dimensione.value == 0:
        return None

    buffer = (ctypes.c_byte * dimensione.value)()
    if not kernel32.GetLogicalProcessorInformationEx(
        relation_processor_core, ctypes.cast(buffer, ctypes.c_void_p), ctypes.byref(dimensione)
    ):
        return None

    # Solo i primi 8 byte di ogni record servono: Relationship + Size.
    # unpack_from evita di dover materializzare la union, che ha grandezza
    # variabile e nell'ultimo record può essere più corta della struct.
    grezzo = bytes(buffer)
    core = 0
    offset = 0
    while offset + 8 <= dimensione.value:
        relazione, size = struct.unpack_from("<iI", grezzo, offset)
        if size == 0:  # difesa: uno Size 0 farebbe girare all'infinito
            break
        if relazione == relation_processor_core:
            core += 1
        offset += size
    return core or None


def auto_thread_budget(kind: str = "generic") -> int:
    """Default adattivo dei thread per OGNI sistema (P1: auto-tuning hardware).

    Niente benchmark costosi (minuti di trascrizione extra): si basa sui fatti
    hardware + le misure documentate nel repo:

    - Base = core FISICI se noti, altrimenti logici (è la metrica che conta
      per ONNX/Whisper/ffmpeg; lo Snapdragon X satura oltre 8 per banda
      memoria, l'i7-12700H con 14 fisici regge 14).
    - ``embed``/``video``: tetto 12 contro la saturazione di banda misurata
      a 16+ (su CPU con 16+ core, 12 evita il peggioramento).
    - ``whisper``: segue i fisici senza tetto rigido, mai oltre i logici
      (misure: 8 lo sweet spot su Snapdragon, 14 meglio su desktop).
    - ``ocr`` (Tesseract per pagina, I/O + CPU): 4-6 bastano ovunque.

    L'override esplicito via env (WHISPER_THREADS / EMBED_THREADS /
    VIDEO_THREADS / OCR_WORKERS) ha SEMPRE precedenza: qui si calcola solo
    il default quando l'env non è impostato. Ritorna sempre >= 1.
    """

    def _da_env(nome: str) -> int | None:
        valore = os.environ.get(nome, "").strip()
        if not valore:
            return None
        # `int()` nudo accetta `1_000`, `+N`, spazi, cifre Unicode, e qui
        # bypassava i tetti. Stessa durezza di `_env_int`.
        if not re.fullmatch(r"[+-]?[0-9]+", valore):
            log.warning("   Variabile %s non numerica ('%s'), la ignoro.", nome, valore)
            return None
        try:
            numero = int(valore)
        except ValueError:
            log.warning("   Variabile %s non numerica ('%s'), la ignoro.", nome, valore)
            return None
        if numero < 1:
            log.warning("   Variabile %s non valida ('%s'), la ignoro.", nome, valore)
            return None
        return numero

    env_name = {
        "whisper": "WHISPER_THREADS",
        "embed": "EMBED_THREADS",
        "video": "VIDEO_THREADS",
        "ocr": "OCR_WORKERS",
    }.get(kind, "")
    if env_name:
        esplicito = _da_env(env_name)
        if esplicito is not None:
            # Stessi tetti che i default rispettano: una variabile "sporca" non
            # puo' alzare i limiti oltre quanto il progetto garantisce.
            if kind == "ocr":
                return min(esplicito, 6)
            return esplicito
    logici = _logical_cpus()
    fisici = _physical_cpus() or logici
    if kind == "ocr":
        return max(1, min(6, fisici, logici))
    if kind == "whisper":
        return max(1, min(fisici, logici))
    return max(1, min(12, fisici, logici))


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Scrive testo in modo atomico (file temporaneo + os.replace).

    Una scrittura interrotta (crash, Ctrl+C, disco pieno) non lascia mai
    un file di cache corrotto: il .tmp viene ignorato dai lettori e il
    file definitivo resta nella versione precedente.

    Il nome del temporaneo è univoco (``mkstemp``) e non fisso: due run sulla
    stessa cartella scrivevano lo stesso ``.tmp`` e su Windows il secondo
    troncava il file del primo oppure ``os.replace`` falliva con
    ``PermissionError``. In caso di errore il temporaneo viene rimosso.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def ultime_righe(path: Path, quante: int, *, max_byte: int = 256 * 1024) -> list[str]:
    """Le ultime ``quante`` righe di un file di testo, leggendo solo la coda.

    Serve ai file che crescono a ogni run (``timing_history.jsonl``): chi
    vuole le ultime righe non deve decodificare l'intero storico a ogni
    avvio. Legge a blocchi dalla fine, al massimo ``max_byte`` byte: oltre
    quel limite (o se una singola riga e' piu' lunga del tetto) il primo
    pezzo tagliato a meta' viene scartato, non interpretato.

    Il testo e' decodificato con ``errors="replace"``: una riga vecchia con
    byte non UTF-8 non deve rendere illeggibili le righe valide in coda (i
    chiamanti scartano comunque le righe che non sono JSON).
    """
    if quante <= 0:
        return []
    blocchi: list[bytes] = []
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        fine = handle.tell()
        pos = fine
        a_capo = 0
        while pos > 0 and a_capo <= quante and fine - pos < max_byte:
            passo = min(65536, pos, max_byte - (fine - pos))
            if passo <= 0:
                break
            pos -= passo
            handle.seek(pos)
            blocco = handle.read(passo)
            blocchi.append(blocco)
            a_capo += blocco.count(b"\n")
    dati = b"".join(reversed(blocchi))
    if pos > 0:
        # Il primo pezzo e' una riga tagliata a meta' (o una riga piu' lunga
        # del tetto): si scarta fino al primo newline utile.
        taglio = dati.find(b"\n")
        if taglio == -1:
            return []
        dati = dati[taglio + 1 :]
    righe = dati.decode("utf-8", errors="replace").splitlines()
    return righe[-quante:]


# =====================================================================
# PATH DI BASE
# =====================================================================
# La radice la decide hardware.project_root(), che risale fino a trovare i
# segni del progetto. Non piu' `Path(__file__).parent`: quello funziona solo
# finche' questo file sta in radice, e se i moduli si spostassero in `src/`
# la cache, il PDF e l'audio verrebbero cercati dentro `src/` SENZA alcun
# errore — il sintomo sarebbe "non trovo il tuo podcast".
BASE_DIR = project_root()
# Nomi di dispositivo riservati da Windows: il controllo di --lezione li
# rifiuta prima che mkdir fallisca o crei una cartella con un altro nome.
_NOMI_RISERVATI_WINDOWS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
def _cache_della_run() -> Path:
    """Cartella cache all'avvio del processo.

    ``SYNC_VIDEO_CACHE_DIR`` vince sempre: la usano il test end-to-end e la CI
    per non toccare la cache della macchina.

    Senza quella variabile, se il processo e' una suite di test (`unittest`
    gia' caricato) si usa una cartella temporanea, poi cancellata. Serve anche
    a una suite PARZIALE (`python -m unittest test_qualcosa`): li'
    `test_00_isolamento_suite` non viene importato, e senza questo un test che
    scrive nella cache finiva in quella vera dell'utente.
    """
    richiesta = os.environ.get("SYNC_VIDEO_CACHE_DIR", "").strip()
    if richiesta:
        return Path(richiesta).expanduser()
    if "unittest" not in sys.modules:
        return BASE_DIR / ".cache"
    # Se la cartella temporanea di sistema non e' utilizzabile, `tempfile`
    # ripiega sulla cartella di lavoro (che qui e' `src/`): si usa `tmp-suite/`
    # in radice, gia' ignorata da git, invece di lasciare cartelle in `src/`.
    madre = Path(tempfile.gettempdir()).resolve()
    if madre.is_relative_to(BASE_DIR):
        madre = BASE_DIR / "tmp-suite"
        madre.mkdir(exist_ok=True)
    temporanea = Path(tempfile.mkdtemp(prefix="sync-video-suite-cache-", dir=madre))
    # I test che lanciano `src/main.py` come sottoprocesso devono trovare la
    # STESSA cartella: l'ambiente e' il canale che passa ai figli.
    os.environ["SYNC_VIDEO_CACHE_DIR"] = str(temporanea)
    atexit.register(shutil.rmtree, str(temporanea), ignore_errors=True)
    return temporanea


CACHE_DIR = _cache_della_run()

# `hardware` e' importato piu' sopra e tiene una sua copia di CACHE_DIR (non
# puo' importare questo modulo: ciclo). Se la cache e' stata deviata (suite di
# test), va deviata anche la sua: senza, `hardware.json` restava nella cache
# vera mentre il resto della suite scriveva in quella temporanea.
_hardware = sys.modules.get("hardware")
if _hardware is not None and getattr(_hardware, "CACHE_DIR", None) != CACHE_DIR:
    vars(_hardware)["CACHE_DIR"] = CACHE_DIR
    vars(_hardware)["HARDWARE_CACHE"] = CACHE_DIR / "hardware.json"


def sposta_cache_dir(nuova: Path) -> Path:
    """Sposta la cache della run (usata da ``--lezione``) e restituisce il path.

    I moduli che hanno fatto ``from config import CACHE_DIR`` tengono una copia
    del riferimento: vanno aggiornati anche loro, altrimenti la pipeline
    scriverebbe il report nella cartella della lezione e la trascrizione
    nella cache vecchia. ``config.CACHE_DIR`` resta invece la cache condivisa
    del progetto: i modelli pesanti (embedding, Whisper, OpenVINO) e il pin
    approvato sono uguali per ogni lezione, e non vanno riscaricati.
    """
    nuova = Path(nuova)
    for nome_modulo in (
        "pipeline_cache",
        "transcription",
        "updates",
        "video_riuso",
        "diagnostica",
        "main",
    ):
        modulo = sys.modules.get(nome_modulo)
        if modulo is not None and hasattr(modulo, "CACHE_DIR"):
            vars(modulo)["CACHE_DIR"] = nuova
    return nuova


def cache_dir_per_modulo() -> dict[str, object]:
    """Fotografia di ``CACHE_DIR`` per ogni modulo che ne ha uno.

    NON CHIAMARE DA `main.py`: gancio usato dai test per tornare indietro dopo
    :func:`sposta_cache_dir`, che cambia la cache
    di piu' moduli (``main``, ``pipeline_cache``, ``transcription``,
    ``updates``, ``video_riuso``, ``diagnostica``). Ripristinarne solo alcuni
    lasciava gli altri puntati a una cartella temporanea: il primo `mkdir` la
    faceva ricomparire, e la suite lasciava `tmp.../lezioni/NOME/.cache` nel
    progetto.
    """
    foto: dict[str, object] = {}
    for nome, modulo in list(sys.modules.items()):
        if modulo is not None and "CACHE_DIR" in vars(modulo):
            foto[nome] = vars(modulo)["CACHE_DIR"]
    return foto


def ripristina_cache_dir(foto: Mapping[str, object]) -> None:
    """Rimette i ``CACHE_DIR`` come li ha trovati :func:`cache_dir_per_modulo`.

    NON CHIAMARE DA `main.py`: e' usato dai test. I moduli spariti nel frattempo
    si saltano, non c'e' niente da ripristinare.
    """
    for nome, valore in foto.items():
        modulo = sys.modules.get(nome)
        if modulo is not None:
            vars(modulo)["CACHE_DIR"] = valore

# Nome del file con la versione quando il programma gira da ZIP (niente .git):
# lo scrive la CI impacchettando (data + sha del commit).
VERSIONE_FILE = "VERSIONE.txt"


def versione_programma() -> str:
    """Versione del programma, da mostrare in log/report/--version.

    Ordine: VERSIONE.txt nella cartella (ZIP impacchettato dalla CI) prima di
    tutto, poi `git describe` (clone di sviluppo), poi "sconosciuta". Senza
    quest'ordine, dagli screenshot non si capisce mai quale copia gira.
    """
    try:
        testo = (BASE_DIR / VERSIONE_FILE).read_text(encoding="utf-8-sig").strip()
        if testo:
            return testo
    except (OSError, UnicodeError):
        # `--version` deve funzionare anche su un pacchetto con VERSIONE.txt
        # scritto male: UnicodeDecodeError e' ValueError, non OSError.
        pass
    if (BASE_DIR / ".git").exists():
        try:
            out = subprocess.run(
                ["git", "describe", "--tags", "--always", "--dirty"],
                cwd=BASE_DIR,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout.strip()
            if out:
                return out
        except (OSError, subprocess.TimeoutExpired):
            pass
    return "sconosciuta"


# Tetto del file di log: oltre questa dimensione diventa .1, .2, ... (max 3
# copie). Senza, un --log-file usato a ogni run cresce all'infinito.
LOG_FILE_MAX_BYTES = 5_000_000
LOG_FILE_BACKUP_COUNT = 3


def _rimuovi_handler_log_file(path: Path | None = None) -> None:
    """Rimuove gli handler su file installati da `parse_args`.

    Senza questo, due `main()` nello stesso processo lasciavano il primo
    handler attivo: il file della run 1 continuava a ricevere i messaggi della
    run 2 (e della 3), senza avviso. Solo gli handler marcati da questa
    funzione, o quelli sullo stesso percorso, vengono toccati: un handler
    attaccato da un test o da un'altra libreria resta dove e'.
    """
    assoluto = os.path.abspath(path) if path is not None else None
    for logger in (log, logging.getLogger()):
        for vecchio in list(logger.handlers):
            if not isinstance(vecchio, logging.FileHandler):
                continue
            if getattr(vecchio, "_slide2video_log_file", False) or (
                assoluto is not None and vecchio.baseFilename == assoluto
            ):
                logger.removeHandler(vecchio)
                vecchio.close()


def _log_file_una_volta(record: logging.LogRecord) -> bool:
    """Filtro anti-duplicati per l'handler su file.

    L'handler viene attaccato sia a `log` sia al root: poiche' `log` propaga
    i record al root, senza questo filtro ogni sua riga finirebbe nel file
    due volte (una per ogni passaggio dello stesso record).
    """
    if getattr(record, "_s2v_log_file_visto", False):
        return False
    record._s2v_log_file_visto = True
    return True


def setup_debug_logging() -> None:
    """Attiva il livello DEBUG per diagnostica dettagliata."""
    log.setLevel(logging.DEBUG)
    log.debug("Logging DEBUG attivato.")


# ---------------------------------------------------------------------------
# tqdm: barra di progresso con fallback testuale
# ---------------------------------------------------------------------------
def _tqdm_fallback(iterable: Any, desc: str = "", **kwargs: Any) -> Any:
    """Fallback se tqdm non è installato.
    Supporta total/unit/unit_scale per mostrare progresso reale."""
    total = kwargs.get("total")
    unit = kwargs.get("unit", "it")

    if total is None:
        log.info("   %s...", desc)
        return iterable

    # Mostra progresso ogni 10% se iterable è un generatore
    log.info("   %s (totale: %d %s)...", desc, total, unit)
    last_pct = -1
    for i, item in enumerate(iterable):
        if total > 0:
            pct = int(i * 100 / total)
            if pct != last_pct and pct % 10 == 0:
                log.info("   %s: %d%% (%d/%d %s)", desc, pct, i, total, unit)
                last_pct = pct
        yield item
    log.info("   %s: 100%% (%d/%d %s)", desc, total, total, unit)


def tqdm(iterable: Any, desc: str = "", **kwargs: Any) -> Any:
    """Barra di progresso: tqdm se installato, altrimenti il fallback testuale.

    Import pigro: `from tqdm import tqdm` in cima a config costava ~80 ms a
    OGNI avvio (tqdm.version tira dentro importlib.metadata, con la scansione
    di sys.path), compreso `--version` che di barre non ne usa nessuna.
    """
    try:
        from tqdm import tqdm as _tqdm_reale
    except ImportError:
        return _tqdm_fallback(iterable, desc=desc, **kwargs)
    return _tqdm_reale(iterable, desc=desc, **kwargs)


# =====================================================================
# BOOTSTRAP — Controlla e installa automaticamente le dipendenze
# =====================================================================
# Requisiti dei pacchetti: nome di import -> requisito pip (con eventuale
# versione minima). La versione minima serve perché un pacchetto troppo
# vecchio può far fallire l'import di un ALTRO pacchetto, e senza il controllo
# il messaggio sarebbe quello sbagliato ("X manca") invece di quello giusto
# ("X è troppo vecchio").
_REQUIRED_PACKAGES = {
    # I minimi rispecchiano requirements.txt: il bootstrap è il percorso che
    # usano gli utenti, e senza i vincoli un pacchetto vecchio ma importabile
    # non verrebbe mai aggiornato (il guasto arriverebbe dopo, da un altro
    # modulo). `test_pin_dipendenze` confronta le specifiche delle due fonti.
    "pymupdf": "pymupdf>=1.23.0",
    # Tetto esplicito: fastembed 0.5.1 richiede pillow<11. Finche' il pin su
    # fastembed c'e', il resolver lo imporrebbe comunque, ma il bootstrap
    # installava "pillow" senza versione: una major nuova passava se qualcosa
    # nell'ambiente non tirava il vincolo. Qui e' dichiarato dove il pacchetto
    # viene installato davvero, non solo in requirements.txt.
    "PIL": "pillow>=10.0.0,<11",
    "pytesseract": "pytesseract>=0.3.10",
    "pydub": "pydub>=0.25.0",
    "moviepy": "moviepy>=2.0.0",
    # Soglia imposta da pandas (dipendenza di pytesseract) e da moviepy 2.x.
    # Con numpy 1.24.3, misurato il 16/09/2026: "ImportError: Please upgrade
    # numpy to >= 1.26.0" dentro pandas, che sembra un guasto di pytesseract.
    # Tetton <2.3: il motivo storico era Python 3.10 (max numpy 2.2.x, stub
    # diversi facevano fallire mypy SOLO in quella matrix). Il 3.10 e' uscito
    # dalla finestra (EOL 2026-10-01), quindi il tetto ora e' solo
    # conservativo: numpy 2.3+ non e' mai stato provato su moviepy/fastembed
    # di questo pin, e non c'e' ragione di rischiarlo per un aggiornamento
    # che nessuno chiede. Da rivalutare con una run reale, insieme al resto.
    "numpy": "numpy>=1.26.0,<2.3",
    "tqdm": "tqdm>=4.66.0",
    # Pinned come in requirements.txt: dalla 0.6 il pooling passa da CLS a mean
    # e invalida la baseline degli embedding (vedi check_fastembed_upgrade.py).
    # Il bootstrap legge QUESTA tabella, non requirements.txt: senza il pin
    # installerebbe/aggiornerebbe l'ultima versione e romperebbe la baseline.
    "fastembed": "fastembed==0.5.1",
    "faster_whisper": "faster-whisper>=1.2.1",
    # Finestra per PyAV, usato da faster-whisper per decodificare l'audio:
    # - sotto, faster-whisper chiama av.open(..., metadata_errors="ignore"),
    #   kwarg presente da av 12 (sorgente v12.0.0 verificato) ma non
    #   garantito prima; upstream dichiara solo av>=11, quindi pip puo'
    #   lasciare un av vecchio che esplode a runtime con
    #   "TypeError: open() got an unexpected keyword argument
    #   'metadata_errors'" (misurato su PC collega, 10/2026);
    # - sopra, av 19 ha RIMOSSO quel kwarg (changelog v19.0.0), rompendo
    #   faster-whisper 1.2.1 allo stesso modo.
    # Senza questa finestra il bootstrap installa gli estremi rotti senza
    # accorgersene: l'import riesce sempre, il guasto esce solo in trascrizione.
    "av": "av>=12,<19",
    # Confronto versioni (qui sotto e in updates.py): senza questo pacchetto la
    # verifica delle versioni minime si disattiva in silenzio.
    "packaging": "packaging>=23.0",
}

# Python 3.13 ha rimosso `audioop` dalla libreria standard (PEP 594) e pydub
# lo importa a LIVELLO DI MODULO: senza questo pacchetto la trascrizione muore
# con "ModuleNotFoundError: No module named 'audioop'" DOPO che i 2,7 GB di
# modelli sono gia' scaricati, e il messaggio non nomina ne' la causa ne' il
# rimedio. Il fallback di pydub non salva: prova `pyaudioop`, che su PyPI non
# esiste (HTTP 404 verificato il 12/10/2026).
#
# audioop-lts reinstalla il modulo col nome giusto: dentro la wheel c'e'
# `audioop/__init__.py`, NON `audioop_lts`. La wheel e' cp313-abi3, quindi lo
# stesso file va bene per 3.13, 3.14 e successive.
#
# Solo da 3.13, per due motivi: sotto, `audioop` e' nella libreria standard e
# audioop-lts dichiara requires-python >=3.13, quindi pip lo rifiuterebbe e il
# bootstrap fallirebbe su OGNI PC con 3.11-3.12. E la chiave e' il nome di
# IMPORT (`audioop`) perche' e' verifica_pc a fare `__import__(chiave)`.
if sys.version_info >= (3, 13):
    _REQUIRED_PACKAGES["audioop"] = "audioop-lts"


def _pin_overrides() -> dict[str, str]:
    """Pin aggiornati da `updates.py` in `.cache/pin_overrides.json`.

    Il file e' opzionale e ha la forma ``{"fastembed": "0.6.0"}``: dopo una
    verifica A/B chi aggiorna il pin lo scrive qui, e il bootstrap lo legge
    al riavvio senza toccare il codice. File assente, JSON rotto o forma
    inattesa: nessun override e nessun rumore (e' un file opzionale).
    """
    try:
        dati = json.loads((CACHE_DIR / "pin_overrides.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(dati, dict):
        return {}
    return {str(chiave): valore for chiave, valore in dati.items() if isinstance(valore, str)}


# Applica gli override solo a pacchetti gia' dichiarati: un nome nuovo non deve
# diventare una dipendenza silenziosa del primo avvio. La chiave del file puo'
# essere il nome pip, quella del dizionario e' il nome d'import.
for _nome_pin, _versione_override in _pin_overrides().items():
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+\-_]*", _versione_override):
        continue
    for _chiave_pkg, _req_pkg in _REQUIRED_PACKAGES.items():
        _nome_pip = re.split(r"[<>=!~]", _req_pkg, maxsplit=1)[0].strip().lower()
        if _chiave_pkg.lower() == _nome_pin.lower() or _nome_pip == _nome_pin.lower():
            _REQUIRED_PACKAGES[_chiave_pkg] = f"{_nome_pip}=={_versione_override}"
            break

# =====================================================================
# ARCHITETTURA: pacchetti senza build nativa ARM
# =====================================================================
# faster-whisper dipende da CTranslate2, che non pubblica wheel win_arm64 (ne
# OpenVINO, che e x86-only). Su ARM quei pacchetti semplicemente non si
# installano: se restassero tra i "richiesti", il bootstrap fallirebbe e il
# programma uscirebbe prima di arrivare alla trascrizione. Qui vengono quindi
# tolti dai pacchetti da controllare/installare, restando opzionali: senza
# motore di trascrizione il progetto non ha i tempi delle parole, ma su ARM non
# c'e alternative pronta (CTranslate2 non esiste per questa CPU).
#
# Nota: `_REQUIRED_PACKAGES` resta invariato di proposito, perche' i test e
# updates.py lo leggono come elenco completo delle dipendenze dichiarate.
IS_ARM = platform.machine().upper() in ("ARM64", "AARCH64")

_X64_ONLY_PACKAGES = frozenset({"faster_whisper", "av"})


def _active_required_packages() -> dict[str, str]:
    """`_REQUIRED_PACKAGES` privata dei pacchetti non installabili su ARM.

    Su x64 restituisce l'intero dizionario: il comportamento del bootstrap e
    identico a prima, quindi la macchina x64 non cambia nulla.
    """
    if not IS_ARM:
        return dict(_REQUIRED_PACKAGES)
    return {name: req for name, req in _REQUIRED_PACKAGES.items() if name not in _X64_ONLY_PACKAGES}


# Intestazione di `tesseract --list-langs`, da cui si ricava la cartella
# tessdata che Tesseratch sta usando davvero:
#   List of available languages in "C:\Program Files\Tesseract-OCR/tessdata/" (2):
#   List of available languages in "/usr/share/tesseract-ocr/5/tessdata" (1):
# È l'unico modo affidabile di trovarla senza hardcodare i layout delle tre
# piattaforme (apt usa /usr/share/tesseract-ocr/<versione>/tessdata, brew
# /opt/homebrew/share/tessdata, l'installer Windows <exe>\tessdata).
_TESSDATA_PATH_RE = re.compile(r'List of available languages in "([^"]+)"')


# Dove può stare l'eseguibile di Tesseract. Sta a livello di modulo (e non
# dentro bootstrap) perché lo usa anche `verifica_pc.py`, che serve a chi
# riceve il programma: due elenchi separati drifterebbero, e il controllo
# direbbe "non trovato" su un PC dove invece c'è.
_TESSERACT_CANDIDATE = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    "/usr/bin/tesseract",
    "/usr/local/bin/tesseract",
    "/opt/homebrew/bin/tesseract",
    "/usr/local/opt/tesseract/bin/tesseract",
)


def _list_tessdata(tesseract_exe: str) -> tuple[set[str], Path | None]:
    """Chiede a Tesseract le lingue disponibili e la cartella che sta usando.

    Restituisce (lingue, cartella). La cartella è None se Tesseract non
    risponde o se l'intestazione non è quella prevista.
    """
    try:
        res = subprocess.run(
            [tesseract_exe, "--list-langs"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set(), None
    out = res.stdout or ""
    m = _TESSDATA_PATH_RE.search(out)
    system_dir = None
    if m:
        candidate = Path(m.group(1))
        if candidate.is_dir():
            system_dir = candidate
    # Le lingue sono le righe non vuote dopo l'intestazione.
    langs = {line.strip() for line in out.splitlines()[1:] if line.strip()}
    return langs, system_dir


def _mirror_system_tessdata(system_dir: Path, local_dir: Path) -> int:
    """Copia in `local_dir` i modelli di lingua di sistema che mancano.

    `TESSDATA_PREFIX` SOSTITUISCE la cartella di sistema invece di aggiungerla:
    puntarla a una cartella che contiene solo `ita.traineddata` fa sparire
    `eng` e `osd`. Il testo inglese dentro slide italiane (nomi di prodotto,
    termini tecnici, URL, codice) verrebbe riconosciuto dal modello italiano con
    precisione peggiore, e `osd` (rilevamento orientamento/script) non sarebbe
    più disponibile. Copiare — invece di symlinkare, che su Windows richiede
    privilegi — lascia la cartella locale identica a quella di sistema più
    l'italiano.

    Restituisce quanti file sono stati copiati.
    """
    copied = 0
    for src in sorted(system_dir.glob("*.traineddata")):
        dst = local_dir / src.name
        if dst.exists():
            continue
        tmp: Path | None = None
        try:
            # Copia atomica come tutte le altre cache: `copy2` diretto su dst
            # tronca il file di destinazione e, se fallisce a meta' (disco
            # pieno, ACL), lascia un `.traineddata` troncato che `dst.exists()`
            # considera valido per sempre. TESSDATA_PREFIX pointed alla cartella
            # locale, quindi un modello di sistema sano verrebbe sostituito da
            # uno corrotto senza alcun avviso.
            fd, nome_tmp = tempfile.mkstemp(dir=local_dir, prefix=src.name + ".", suffix=".part")
            os.close(fd)
            tmp = Path(nome_tmp)
            shutil.copy2(src, tmp)
            if tmp.stat().st_size == 0:
                raise OSError("copia vuota")
            os.replace(tmp, dst)
            copied += 1
        except OSError as e:
            log.debug("   Copia di %s non riuscita: %s", src.name, e)
        finally:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    tmp.unlink()
    return copied


_TESSERACT_DOWNLOAD_URL = "https://github.com/UB-Mannheim/tesseract/wiki"
_FFMPEG_DOWNLOAD_URL = "https://ffmpeg.org/download.html"


# =====================================================================
# PROBE DI DISPONIBILITA' (hardware accelerabile)
# =====================================================================
# Vivono qui, e non in machine_setup, per una ragione precisa: sono usate sia
# da machine_setup sia da transcription, e machine_setup importa transcription
# (per scaricare il modello OpenVINO). Mettendole in config, che non importa
# nessuno dei due, il grafo degli import resta aciclico: senza questo i due
# moduli si importavano a vicenda e il ciclo reggeva solo grazie a un import
# differito dentro una funzione, fragile a ogni refactor futuro.
def cuda_available() -> bool:
    """True se CTranslate2 vede almeno una GPU CUDA utilizzabile."""
    try:
        import ctranslate2

        return bool(ctranslate2.get_cuda_device_count() > 0)
    except Exception:
        # Nessun CTranslate2, build senza CUDA, driver assente: tutte cose che
        # qui significano la stessa cosa, cioe' "CUDA non e' un canale valido".
        return False


# =====================================================================
# LIBRERIE CUDA (cuBLAS / cuDNN)
# =====================================================================
# CTranslate2 carica cuBLAS e cuDNN al PRIMO calcolo, non quando costruisce il
# modello. Su un PC con GPU NVIDIA e il solo driver (che NON installa queste
# due librerie) la costruzione riesce, il decoding a batch fallisce e il
# percorso sequenziale muore a meta' trascrizione con:
#     Library cublas64_12.dll is not found or cannot be loaded
# Misurato su un PC di un collega (10/2026). Qui il difetto viene riconosciuto
# prima di OCR e trascrizione, cosi' si puo' ripiegare su CPU con un avviso
# invece di perdere la run.
_CUDA_RUNTIME_LIBS = {
    "win32": ("cublas64_12.dll", "cudnn64_9.dll"),
    "linux": ("libcublas.so.12", "libcudnn.so.9"),
}

# Testo unico per log e referto: il rimedio e' lo stesso ovunque compaia.
# `py -m pip` puntava al Python di sistema, ma il programma gira nella venv:
# i pacchetti finivano altrove e l'errore ricompariva al run dopo. Qui si usa
# l'interprete CHE STA GIRANDO, con le virgolette per i percorsi con spazi.
_PIP_CUDA_LIBS = 'nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"'
CUDA_LIBS_REMEDY = (
    "Installa cuBLAS 12 e cuDNN 9 con:\n"
    # Nessun punto dopo il comando: copiandolo, pip riceverebbe un '.' come
    # argomento ("install from current directory") e l'installazione fallirebbe.
    f'"{sys.executable}" -m pip install --upgrade {_PIP_CUDA_LIBS}\n'
    "Su Windows puoi anche lanciare installa_cuda.bat, che li installa e "
    "aggiorna il PATH. Poi riapri la finestra di comando "
    "(vedi docs/troubleshooting.md)."
)


def _cerca_dll_windows(nome: str) -> bool:
    """True se Windows troverebbe `nome` con una LoadLibrary standard.

    Non si usa ctypes.CDLL: carica davvero la libreria (centinaia di MB) e da
    Python 3.8 in poi NON cerca nel PATH, quindi darebbe falsi negativi proprio
    nel caso da riconoscere. Qui si replica la ricerca di LoadLibrary: cartella
    dell'eseguibile, directory corrente, System32, CUDA_PATH\\bin, PATH.
    """
    cartelle = [Path(sys.executable).parent, Path.cwd()]
    system_root = os.environ.get("SYSTEMROOT")
    if system_root:
        cartelle.append(Path(system_root) / "System32")
    cuda_path = os.environ.get("CUDA_PATH")
    if cuda_path:
        cartelle.append(Path(cuda_path) / "bin")
    # Il PATH di Windows e' SEMPRE separato da ';', anche quando questa
    # funzione viene chiamata da un test su Linux con sys.platform patched:
    # usare os.pathsep separerebbe le lettere di unita' (C:) invece delle
    # voci. Stessa scelta di `_aggiorna_path_da_registro`.
    separatore = ";"
    cartelle += [Path(p) for p in os.environ.get("PATH", "").split(separatore) if p]
    return any((cartella / nome).is_file() for cartella in cartelle)


def cuda_runtime_lib_mancante() -> str | None:
    """Nome della libreria CUDA che CTranslate2 non riuscirebbe a caricare.

    None se entrambe sono raggiungibili. Su Windows si controlla il filesystem
    con la stessa ricerca di LoadLibrary; su Linux si prova a caricarle con
    dlopen (che cerca in LD_LIBRARY_PATH, come fa CTranslate2). Su macOS non
    esiste CUDA: None.
    """
    if sys.platform == "win32":
        for nome in _CUDA_RUNTIME_LIBS["win32"]:
            if not _cerca_dll_windows(nome):
                return nome
        return None
    if not sys.platform.startswith("linux"):
        return None
    import ctypes

    for nome in _CUDA_RUNTIME_LIBS["linux"]:
        try:
            ctypes.CDLL(nome)
        except OSError:
            return nome
    return None


# =====================================================================
# TELEMETRIA OPENVINO
# =====================================================================
# `import openvino` manda una richiesta a Google Analytics: misurati 0,36 s di
# attesa all'avvio, con la rete di mezzo, per un dato che non serve a
# sincronizzare un video. Il consenso vive in un file — lo stesso che scrive
# `opt_in_out` — e vale "1" (consenso), "0" (rifiuto); se il file non c'e' la
# libreria manda. Qui si scrive "0" UNA volta, rispettando una scelta gia'
# espressa.
_TELEMETRIA_ON = frozenset({"1", "si", "true", "yes", "on"})


def _file_consenso_telemetria() -> Path | None:
    """Il file di consenso della telemetria OpenVINO su questa piattaforma.

    Stessa posizione che calcola `openvino_telemetry.utils.opt_in_checker`
    (`%LOCALAPPDATA%\\Intel Corporation\\openvino_telemetry` su Windows,
    `~/intel/openvino_telemetry` altrove): leggerlo da un'altra parte non
    avrebbe alcun effetto.
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            return None
        return Path(base) / "Intel Corporation" / "openvino_telemetry"
    return Path.home() / "intel" / "openvino_telemetry"


def disattiva_telemetria_openvino() -> bool:
    """Rifiuta la telemetria di OpenVINO, se nessuno ha gia' scelto.

    Scrive ``0`` nel file di consenso che la libreria legge PRIMA di inviare.
    Non tocca niente se il file dice gia' ``0`` (idempotente), se dice ``1``
    (un consenso esplicito dell'utente non si ribalta) o se
    ``SYNC_VIDEO_TELEMETRIA=1`` chiede di lasciarla attiva.

    Returns:
        True se, dopo la chiamata, il file dice "no" (o lo diceva gia').
    """
    if os.environ.get("SYNC_VIDEO_TELEMETRIA", "").strip().lower() in _TELEMETRIA_ON:
        return False
    percorso = _file_consenso_telemetria()
    if percorso is None:
        return False
    try:
        attuale = percorso.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        attuale = ""
    if attuale == "1":
        return False  # scelta dell'utente: non si ribalta
    if attuale == "0":
        return True
    try:
        percorso.parent.mkdir(parents=True, exist_ok=True)
        percorso.write_text("0", encoding="utf-8")
    except OSError as e:
        # Cartella non scrivibile (profilo di rete, ACL): si prosegue, la
        # telemetria resta attiva ma la run non si ferma per questo.
        log.debug("   Telemetria OpenVINO: consenso non scrivibile (%s).", e)
        return False
    log.debug("   Telemetria OpenVINO disattivata: nessuna richiesta di rete all'avvio.")
    return True


def openvino_device_available() -> bool:
    """True se il runtime OpenVINO espone un device 'GPU' (iGPU Intel).

    La sola CPU non basta: su AMD/ARM OpenVINO vede al piu' la CPU, e usarla
    non da' guadagno di velocita' rispetto a faster-whisper.
    """
    try:
        # PRIMA di importare openvino: l'import manda una richiesta di
        # telemetria (0,36 s misurati, con la rete di mezzo) che per
        # sincronizzare un video non serve.
        disattiva_telemetria_openvino()
        from openvino import Core

        return "GPU" in Core().available_devices
    except Exception:
        return False


# Timeout per l'installazione di uno strumento di sistema. Tesseract (~40 MB) e
# ffmpeg (~80 MB) su una connessione lenta superano facilmente 120s: un timeout
# scaduto viene letto come "installazione fallita" anche se il pacchetto sta per
# landare, e il programma prosegue senza lo strumento che credeva di aver
# installato. 600s copre con margine le installazioni reali.
_SYSTEM_INSTALL_TIMEOUT = 600

# brew in modalita' non interattiva. Senza questi flag brew puo' chiedere una
# conferma (aggiornamento delle formule, telemetria, cleanup) e il bootstrap si
# blocca su una domanda che nessuno puo' vedere, dato che l'output della
# subprocess e' DEVNULL: dall'esterno sembra un hang.
_BREW_ENV = {
    "HOMEBREW_NO_AUTO_UPDATE": "1",
    "HOMEBREW_NO_INSTALL_CLEANUP": "1",
    "HOMEBREW_NO_ENV_HINTS": "1",
    "NONINTERACTIVE": "1",
}


# Modelli che il programma scarica al primo uso, con la dimensione TIPICA
# misurata su questo progetto (non una stima): l'annuncio del primo avvio
# serve proprio a evitare che qualcuno interpreti il silenzio come un blocco.
#
# I 6.4 GB non sono un modello solo: fastembed tiene sia la copia "fast-" sia
# quella ONNX di multilingual-e5-large (2.1 + 4.3 GB). E' un suo
# comportamento, non una scelta del progetto, ma e' quello che l'utente vede
# sul disco e quindi quello che va detto.


# Dimensioni dei modelli whisper misurate su questo progetto (cache
# faster-whisper sull'hub HuggingFace), non stime: sono cioe' i byte che
# l'utente vede comparire sul disco. Per una taglia standard senza misura
# (es. turbo) vale il caso peggiore, non "nessun controllo": vedere sotto.
_DIMENSIONI_WHISPER = {
    "tiny": "~80 MB",
    "base": "~150 MB",
    "small": "~490 MB",
    "medium": "~1.5 GB",
    "large": "~3.1 GB",
}

# Stesse dimensioni in BYTE, per il controllo dello spazio libero. Vivono
# qui accanto alle stringhe e non dentro di esse perche' una stringa "~6.4 GB"
# va ri-parsata per ottenere un numero, e una parsata sbagliata (-> 64 byte,
# per il punto e' lo stesso) fa fallire il controllo in silenzio. Il test
# `test_disco` confronta le due tabelle quindi non possono divergere.
_BYTES_WHISPER = {
    "tiny": 80 * 1024**2,
    "base": 150 * 1024**2,
    "small": 490 * 1024**2,
    "medium": int(1.5 * 1024**3),
    "large": int(3.1 * 1024**3),
}

# Una taglia standard che non e' ancora nelle tabelle (es. turbo) puo' essere
# piu' grande di qualunque altra: il controllo dello spazio usa quindi la
# misura peggiore invece di saltare il controllo. Un percorso locale o un repo
# custom non ha una cartella prevedibile e resta fuori (_cache_whisper_faster
# restituisce None): li' non c'e' niente da controllare.
_BYTE_WHISPER_PEGGIOR_CASO = max(_BYTES_WHISPER.values())
_DIMENSIONE_WHISPER_PEGGIOR_CASO = "~3.1 GB (stima massima)"

# Dimensione su disco della cache embedding del modello di default. Sono i due
# file che fastembed tiene (coppia "fast-" e ONNX), misurati: 2.1 + 4.3 GB. Il
# download e' ~2.2 GB ma il disco occupato e' questo, e l'utente vede questo.
_CACHE_EMBEDDING_DEFAULT = "~6.4 GB"
_BYTES_CACHE_EMBEDDING = int(6.4 * 1024**3)


def _cache_hub_default() -> Path:
    """Cache hub HuggingFace predefinita, quando nessuna variabile la cambia.

    Stessa catena di ``huggingface_hub.constants``: ``XDG_CACHE_HOME`` se
    presente, altrimenti ``~/.cache``, poi ``huggingface/hub``.
    """
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "huggingface" / "hub"


def _cartella_scrivibile(percorso: Path) -> bool:
    """True se in ``percorso`` (o nella prima cartella esistente che lo contiene)
    si puo' davvero scrivere.

    Non basta ``os.access``: nei processi a bassa integrita' di Windows (es. la
    cartella del progetto etichettata Low) o su profili di rete/ACL i permessi
    classici risultano a posto ma il kernel nega la creazione. Si prova a
    creare un file temporaneo nella cartella esistente piu' vicina: nessuna
    directory viene lasciata indietro.

    Si usa ``os.open`` diretto e non ``tempfile.TemporaryFile`` perche' su
    Windows quest'ultimo apre con ``O_TEMPORARY``, e su una cartella negata
    dall'etichetta di integrita' la chiamata puo' restare appesa invece di
    fallire subito con ``PermissionError``.
    """
    try:
        esistente = percorso
        while not esistente.exists() and esistente.parent != esistente:
            esistente = esistente.parent
        if not esistente.is_dir():
            return False
        sonda = esistente / f".sync-video-probe-{os.getpid()}-{uuid.uuid4().hex}"
        fd = os.open(sonda, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.close(fd)
        finally:
            with contextlib.suppress(OSError):
                sonda.unlink()
        return True
    except OSError:
        return False


# Valore di HF_HOME impostato da _prepara_cache_huggingface (None se non
# tocca): serve a distinguerlo da una scelta esplicita dell'utente quando
# huggingface_hub e' stato importato prima di config e la sua costante
# HF_HUB_CACHE punta ancora alla home non scrivibile.
_HF_HOME_AUTOMATICO: str | None = None


def _cache_hub_huggingface() -> Path:
    """Cartella della cache dell'hub HuggingFace.

    Si chiede a ``huggingface_hub`` invece di indovinare: la libreria onora
    ``HF_HUB_CACHE``, poi ``HF_HOME``, poi il default, e i tre possono puntare
    posti diversi. Guardare solo ``HF_HOME/hub`` significa che un utente con
    ``HF_HUB_CACHE`` riceverebbe l'annuncio del primo avvio a ogni run, perche'
    la cache vera non e' dove si guarda.

    Il valore viene pero' validato: ``Path()`` su qualcosa che non e' un percorso
    non solleva eccezione (con un mock restituisce un percorso assurdo), quindi
    un controllo solo su "l'import e' riuscito" non basta e la riserva
    cadrebbe silenziosamente nel ramo sbagliato.

    Se nessuno ha scelto una cache diversa dalla home e la home non e'
    scrivibile (processo a bassa integrita', profilo di rete, ACL), si usa
    ``.cache/huggingface/hub`` del progetto: cosi' il download di Whisper non
    muore con ``PermissionError`` su ``~/.cache/huggingface``.
    """
    auto_hub = (
        Path(_HF_HOME_AUTOMATICO) / "hub"
        if _HF_HOME_AUTOMATICO is not None
        and os.environ.get("HF_HOME") == _HF_HOME_AUTOMATICO
        else None
    )
    candidata: Path | None = None
    try:
        from huggingface_hub import constants as hf_constants

        valore = getattr(hf_constants, "HF_HUB_CACHE", "")
        if isinstance(valore, str) and valore:
            candidata = Path(valore).expanduser()
    except Exception:
        pass
    if candidata is not None:
        try:
            default = _cache_hub_default()
        except RuntimeError:
            default = None
        if auto_hub is not None and (default is None or candidata == default):
            # La costante e' stata calcolata prima che config spostasse
            # HF_HOME nel progetto: punta ancora alla home non scrivibile.
            # Una costante DIVERSA dal default resta invece quella scelta da
            # chi ha importato la libreria (o da un test), e vince lei.
            return auto_hub
        if auto_hub is None and default is not None and candidata == default and not _cartella_scrivibile(candidata):
            return CACHE_DIR / "huggingface" / "hub"
        return candidata
    for chiave in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        valore = os.environ.get(chiave)
        if valore:
            return Path(valore).expanduser()
    if auto_hub is not None:
        return auto_hub
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return Path(hf_home).expanduser() / "hub"
    try:
        candidata = _cache_hub_default()
    except RuntimeError:
        return CACHE_DIR / "huggingface" / "hub"
    if not _cartella_scrivibile(candidata):
        return CACHE_DIR / "huggingface" / "hub"
    return candidata


def _prepara_cache_huggingface() -> None:
    """Sposta la cache HuggingFace nel progetto se quella della home non si scrive.

    ``huggingface_hub`` legge ``HF_HOME`` / ``HF_HUB_CACHE`` una volta sola,
    all'import. Impostare la variabile qui (config viene importato prima di
    qualsiasi modulo che usa la libreria) fa si' che anche i file interni
    dell'hub (refs, lock, token, xet) finiscano nella cache scrivibile del
    progetto. Una scelta esplicita dell'utente resta intoccata.
    """
    global _HF_HOME_AUTOMATICO
    if any(
        os.environ.get(chiave)
        for chiave in ("HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE")
    ):
        _HF_HOME_AUTOMATICO = None
        return
    try:
        hub_default = _cache_hub_default()
    except RuntimeError:
        hub_default = None
    if hub_default is not None and _cartella_scrivibile(hub_default):
        _HF_HOME_AUTOMATICO = None
        return
    _HF_HOME_AUTOMATICO = str(CACHE_DIR / "huggingface")
    os.environ["HF_HOME"] = _HF_HOME_AUTOMATICO


_prepara_cache_huggingface()


# Copia della mappa di faster-whisper 1.2.1 (utils._MODELS): e' la stessa che
# ``WhisperModel("turbo")`` usa per risolvere il repo HuggingFace. Sta qui
# perche' importare `faster_whisper` solo per leggere 19 stringhe costa ~0.17s
# a OGNI avvio (tira dentro ctranslate2, av, tokenizers...): misurato nel
# profilo di una run. Per una taglia che questa tabella non conosce (nuova
# upstream) si interroga comunque faster-whisper, se installato.
_WHISPER_REPOS: dict[str, str] = {
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "tiny": "Systran/faster-whisper-tiny",
    "base.en": "Systran/faster-whisper-base.en",
    "base": "Systran/faster-whisper-base",
    "small.en": "Systran/faster-whisper-small.en",
    "small": "Systran/faster-whisper-small",
    "medium.en": "Systran/faster-whisper-medium.en",
    "medium": "Systran/faster-whisper-medium",
    "large-v1": "Systran/faster-whisper-large-v1",
    "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large": "Systran/faster-whisper-large-v3",
    "distil-large-v2": "Systran/faster-distil-whisper-large-v2",
    "distil-medium.en": "Systran/faster-distil-whisper-medium.en",
    "distil-small.en": "Systran/faster-distil-whisper-small.en",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


def whisper_repo(model: str) -> str | None:
    """Repo HuggingFace dei pesi faster-whisper per ``model``, o None.

    Le taglie standard stanno su ``Systran/faster-whisper-<taglia>``, ma non
    tutte: ``turbo`` (e ``large-v3-turbo``) vivono su un altro repo, e cercare
    il primo significherebbe annunciare un download che non avviene e saltare
    il controllo dello spazio. La mappa autorevole e' quella di
    faster-whisper: la copia locale evita l'import pesante a ogni avvio, e per
    i nomi che non conosce si ricade sulla libreria vera (se installata).

    ``None`` per un percorso locale o un repo esplicito (contengono ``/``):
    li' non c'e' una cartella di cache prevedibile.
    """
    if not model or "/" in model or "\\" in model:
        return None
    risolto: str | None = _WHISPER_REPOS.get(model)
    if risolto is None:
        try:
            # Taglia non in tabella (aggiunta da un faster-whisper piu' nuovo):
            # la si chiede alla libreria, se c'e'. Mappa privata ma stabile.
            from faster_whisper.utils import _MODELS

            valore = _MODELS.get(model)
            if isinstance(valore, str) and valore:
                risolto = valore
        except Exception:  # dipendenza assente: resta la tabella qui sotto
            risolto = None
    if risolto is None:
        # Rete di sicurezza storica per le due taglie "turbo": restano valide
        # anche se un giorno la tabella venisse ridotta.
        speciali = {
            "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        }
        risolto = speciali.get(model)
    # Una mappa parziale o una entry vuota non devono togliere il default.
    return risolto or f"Systran/faster-whisper-{model}"


def _cache_whisper_faster(model: str) -> Path | None:
    """Cartella del modello whisper CPU, o None se il percorso non e' deducibile.

    faster-whisper scarica dalla cache dell'hub HuggingFace, NON in `.cache/`:
    cercarlo nel posto sbagliato e' un doppio errore, si annuncia un download
    che non avviene e non si annuncia quello che avviene.

    ``None`` quando il modello non e' una taglia standard (per esempio un
    percorso locale o un repo HuggingFace custom): in quel caso non c'e' una
    cartella da controllare, e il caso peggiore sarebbe controllare una cartella
    che non verra' mai scritta e quindi annunciare il download ogni run.
    """
    repo = whisper_repo(model)
    if repo is None:
        return None
    return _cache_hub_huggingface() / f"models--{repo.replace('/', '--')}"


def _modelli_mancanti_dettagliati(
    embedding_cache: Path,
    whisper_model: str = "small",
    embedding_model: str = "",
) -> list[tuple[str, str, int | None]]:
    """`_modelli_mancanti` + i byte per modello (None = dimensione ignota)."""
    mancanti: list[tuple[str, str, int | None]] = []
    if not _gia_scaricato(embedding_cache):
        nome = embedding_model or DEFAULT_EMBEDDING_MODEL.split("/")[-1]
        # 6.4 GB di disco, non 2.2: fastembed tiene sia la copia "fast-" sia
        # quella ONNX (2.1 + 4.3 GB misurati). E' un suo comportamento, non una
        # scelta del progetto, ma e' quello che l'utente vede sul disco. La
        # dimensione vale solo per il modello di default: con `--semantic-model`
        # diverso la cache occupa un altro spazio, e senza misura non si
        # scrive una cifra inventata nemmeno nel controllo dello spazio.
        #
        # `not embedding_model` conta come default, e DEVE: due righe sopra il
        # nome gia' fa cosi' (`embedding_model or DEFAULT_...`), quindi senza
        # questo il parametro vuoto dava il nome giusto e la dimensione None.
        # Conseguenza misurata: verifica_pc chiama questa funzione con due
        # argomenti, otteneva None, e il suo controllo di spazio diceva "modelli
        # gia' in cache" su un PC dove non erano in cache affatto. Il nome del
        # modello e la sua dimensione devono stare nella stessa frase.
        e_default = not embedding_model or embedding_model == DEFAULT_EMBEDDING_MODEL
        mancanti.append((
            f"modello embedding ({nome})",
            _CACHE_EMBEDDING_DEFAULT if e_default else "",
            _BYTES_CACHE_EMBEDDING if e_default else None,
        ))
    # Su ARM non esiste un motore di trascrizione installabile: il modello
    # Whisper non verra' MAI scaricato ne' usato. Annunciarlo faceva bloccare
    # la run per un download inesistente (e il controllo spazio sommava ~490 MB
    # che nessuno avrebbe mai speso).
    cache_whisper = None if IS_ARM else _cache_whisper_faster(whisper_model)
    if cache_whisper is not None and not _gia_scaricato(cache_whisper):
        # Taglia standard senza misura: caso peggiore, non un controllo saltato.
        # Dire "non so" qui vorrebbe dire scoprire il disco pieno a download
        # gia' iniziato, che e' il danno che il controllo deve evitare.
        mancanti.append((
            f"modello di trascrizione (whisper {whisper_model})",
            _DIMENSIONI_WHISPER.get(whisper_model, _DIMENSIONE_WHISPER_PEGGIOR_CASO),
            _BYTES_WHISPER.get(whisper_model, _BYTE_WHISPER_PEGGIOR_CASO),
        ))
    return mancanti


def _modelli_mancanti(
    embedding_cache: Path,
    whisper_model: str = "small",
    embedding_model: str = "",
) -> list[tuple[str, str]]:
    """Modelli che verranno scaricati al primo avvio, come (nome, dimensione).

    Solo i modelli che il percorso di default scarica davvero: embedding
    (fastembed, cache in `.cache/`) e whisper CPU (cache sull'hub HuggingFace).
    Il modello OpenVINO NON e' qui perche' e' opt-in (`--openvino-download`) e
    con il default non viene scaricato: annunciarlo sarebbe promettere un
    download che non parte, e ripeterlo a ogni avvio successivo.

    La dimensione e' scritta solo per i modelli per cui e' stata MISURATA: un
    `--semantic-model` diverso porta una dimensione diversa, e una cifra
    sbagliata fa decidere male su spazio e tempo.

    Vuoto = tutto in cache, e il primo avvio non deve dire nulla.
    """
    return [(nome, dim) for nome, dim, _ in _modelli_mancanti_dettagliati(
        embedding_cache, whisper_model, embedding_model
    )]


# Suffissi con cui huggingface_hub e fastembed marcano un file ancora in
# scaricamento. Finche' uno di questi file e' presente, la cache NON e'
# completa: vedi _gia_scaricato.
_DOWNLOAD_INCOMPLETI = (".incomplete", ".part", ".tmp", ".download")


def _gia_scaricato(directory: Path) -> bool:
    """True se la cartella di cache del modello contiene un download COMPLETO.

    Non si usa "esiste la cartella": fastembed la crea prima di scaricare, quindi
    una cartella vuota farebbe dire "già scaricato" al primo avvio, che è
    esattamente il caso in cui l'annuncio serve.

    Non basta neppure "c'è un file con dentro qualcosa": un download
    INTERROTTO (chiusura della finestra, rete che salta) lascia il file a
    metà, e la cache risultava scaricata. Conseguenze: il primo avvio non
    avvisava, il controllo dello spazio non scattava, e il caricamento
    falliva molto dopo con un errore che non nominava la causa. Le librerie
    che scaricano lasciano il file temporaneo accanto a quello vero, con
    questi suffissi, finché il trasferimento non è finito.
    """
    try:
        _ESTENSIONI_MODELLO = {".onnx", ".bin", ".safetensors", ".pt", ".gguf", ".json", ".model"}
        file = [
            p
            for p in directory.rglob("*")
            if p.is_file()
            and p.stat().st_size > 0
            and (
                p.suffix.lower() in _ESTENSIONI_MODELLO
                or p.parent.name == "blobs"
                or p.suffix == ""
            )
        ]
        if not file:
            return False
        if any(p.name.lower().endswith(_DOWNLOAD_INCOMPLETI) for p in directory.rglob("*") if p.is_file()):
            return False
    except OSError:
        return False
    return True


def openvino_model_complete(model_dir: Path | str | None) -> bool:
    """True se la cartella contiene un modello IR OpenVINO COMPLETO.

    Criterio unico, usato da chi scarica (``transcription``), da chi decide
    (``machine_setup``) e da chi diagnostica (``openvino_usable``). Conta che
    ci siano:

    - ``config.json`` (la configurazione del modello);
    - almeno un file ``.xml`` (grafo IR) e uno ``.bin`` (pesi) non vuoti;
    - nessun file con suffisso di download interrotto.

    ``exists()`` non bastava: ``snapshot_download`` interrotta lascia la
    cartella e magari qualche file a meta', e da quel momento tutti la
    consideravano valida per sempre (la pipeline caricava un IR troncato e
    moriva con un errore che non nominava la causa). Una cartella vuota o
    solo parziale va quindi riscaricata, non fidata.
    """
    if model_dir is None:
        return False
    directory = Path(model_dir)
    try:
        if not directory.is_dir():
            return False
        file = [p for p in directory.rglob("*") if p.is_file()]
        if not file:
            return False
        if any(p.name.lower().endswith(_DOWNLOAD_INCOMPLETI) for p in file):
            return False
        config_json = directory / "config.json"
        if not config_json.is_file() or config_json.stat().st_size == 0:
            return False
        grafo = any(p.suffix.lower() == ".xml" and p.stat().st_size > 0 for p in file)
        pesi = any(p.suffix.lower() == ".bin" and p.stat().st_size > 0 for p in file)
        return grafo and pesi
    except OSError:
        return False


def _annuncia_primo_avvio(
    mancanti: Sequence[tuple[str, str]],
    *,
    embedding_cache: Path | None = None,
    whisper_model: str | None = None,
    embedding_model: str | None = None,
    ignora_spazio: bool = False,
) -> None:
    """Annuncia i download e controlla che il disco li regga.

    I parametri sono gli stessi usati per costruire `mancanti`: il controllo
    dello spazio ricalcola da solo quali modelli mancano, e se ricevesse
    percorsi diversi da quelli dell'annuncio controllerebbe una cache
    diversa da quella che sta per essere scritta (o, al contrario, non
    controllerebbe quella che verrà scritta davvero).
    """
    if not mancanti:
        return
    # Un modello senza dimensione misurata (es. whisper medium/large) resta
    # leggibile: si nomma e basta. Scrivere "~1 GB" a caso sarebbe una cifra
    # inventata, e qui le cifre sono l'unica cosa che l'utempo usa per capire
    # quanto tempo manca.
    righe = "\n".join(f"   - {nome} ({dim})" if dim else f"   - {nome}"
                      for nome, dim in mancanti)
    log.info(
        "\n⏳ PRIMO AVVIO — downloads in corso, NON è un blocco.\n"
        "%s\n"
        "   Servono qualche minuto e qualche GB di disco (la cartella .cache/ e la\n"
        "   cache HuggingFace). Le run successive non scaricano più nulla.\n"
        "   Per usare modelli più piccoli: --semantic-model <altro> / WHISPER_MODEL=tiny\n"
        "   (più rapidi, meno accurati sulle ancore).",
        righe,
    )
    _avvisa_spazio_insufficiente(embedding_cache, whisper_model, embedding_model, ignora=ignora_spazio)


# Margine oltre ai modelli: la run produce anche il video, le slide renderizzate
# e i frame di verifica, e il download non e' l'unico uso del disco. Senza
# margine l'avvisio scatterebbe solo quando il disco e' gia' pieno.
_MARGINE_DISCO = 2 * 1024**3


def _gb(byte: int) -> str:
    """Byte -> '6.4 GB'. Formato semplice: qui l'utente deve poterlo confrontare
    con la dimensione scritta nell'annuncio del download."""
    return f"{byte / 1024**3:.1f} GB"


def _stesso_disco(a: Path, b: Path) -> bool:
    """True se due percorsi stanno sullo stesso disco (dubbio = True).

    In caso di dubbio si dice "stesso disco": e' la scelta conservativa,
    perche' richiede lo spazio somma dei due modelli invece di quello del
    solo modello che li scarica.
    """
    if os.name == "nt":
        return os.path.splitdrive(os.path.abspath(a))[0].lower() == os.path.splitdrive(os.path.abspath(b))[0].lower()
    try:
        return a.stat().st_dev == b.stat().st_dev
    except OSError:
        # Directory non ancora create: non si puo' sapere, si presume uguale.
        return True


def _destinazioni_spazio_modelli(
    cache_embedding: Path,
    modello_whisper: str,
    modello_embedding: str,
) -> list[tuple[Path, str, int]] | None:
    """Dove controllare lo spazio e quanti byte servono per ogni destinazione.

    Restituisce ``(percorso, etichetta, byte_richiesti)``; None se una
    dimensione non e' nota (meglio nessun controllo che una cifra inventata).

    Il totale dei modelli mancanti NON va preteso su entrambi i dischi quando
    embedding e whisper stanno su dischi diversi: ciascuno deve ospitare solo
    il PROPRIO modello. Sullo stesso disco si conserva il totale (serve a
    entrambi) e il comportamento di prima, compresi i due messaggi di log.
    """
    dettagli = _modelli_mancanti_dettagliati(cache_embedding, modello_whisper, modello_embedding)
    if any(byte is None for _, _, byte in dettagli):
        return None
    byte_embedding = sum(byte or 0 for nome, _, byte in dettagli if nome.startswith("modello embedding"))
    byte_whisper = sum(byte or 0 for nome, _, byte in dettagli if nome.startswith("modello di trascrizione"))
    totale = byte_embedding + byte_whisper
    if totale == 0:
        return []
    etichetta_emb = "cache dei modelli (cartella del progetto)"
    # Su ARM il modello Whisper non viene scaricato: la seconda destinazione
    # chiedeva comunque ~9 GB (totale embedding+whisper) su una cache che non
    # verra' mai usata, facendo abortire la run per spazio inesistente.
    cache_whisper = None if IS_ARM else _cache_whisper_faster(modello_whisper)
    if cache_whisper is None:
        return [(cache_embedding, etichetta_emb, totale + _MARGINE_DISCO)]
    if _stesso_disco(cache_embedding, cache_whisper):
        richiesto = totale + _MARGINE_DISCO
        return [
            (cache_embedding, etichetta_emb, richiesto),
            (cache_whisper, "cache HuggingFace (whisper)", richiesto),
        ]
    return [
        (cache_embedding, etichetta_emb, byte_embedding + _MARGINE_DISCO),
        (cache_whisper, "cache HuggingFace (whisper)", byte_whisper + _MARGINE_DISCO),
    ]


def _avvisa_spazio_insufficiente(
    embedding_cache: Path | None = None,
    whisper_model: str | None = None,
    embedding_model: str | None = None,
    *,
    ignora: bool = False,
) -> None:
    """Impedisce il download se il disco non puo' ospitarlo.

    Prima era solo un avviso e il download partiva comunque: su un PC con
    poco spazio finiva a meta', lasciando il disco pieno, la cache dei modelli
    corrotta (metà modello) e un errore che non diceva la causa vera. Un
    download che muove a meta' e' il modo peggiore di scoprire che manca
    spazio: si rimane con un PC a meta' sistemato.

    Con `ignora=True` torna il comportamento di prima (avvisa e prosegue):
    serve a chi ha il disco che si libera da solo, o spazio su un'altra
    partizione dove puo' spostare la cache.

    Si controllano DUE destinazioni perche' possono stare su dischi diversi:
    la cache embedding segue il progetto, quella whisper segue la home
    dell'utente. Un progetto su D: e la home su C: hanno spazi distinti, e
    controllare solo il primo darebbe un falso ok. Su dischi diversi ogni
    disco deve ospitare SOLO il proprio modello: pretendere il totale su
    entrambi faceva bloccare run che avevano spazio sufficiente.
    """
    cache_embedding = Path(embedding_cache if embedding_cache is not None else DEFAULT_EMBEDDING_CACHE_DIR)
    modello_whisper = whisper_model or DEFAULT_WHISPER_MODEL
    modello_embedding = embedding_model if embedding_model is not None else DEFAULT_EMBEDDING_MODEL

    destinazioni = _destinazioni_spazio_modelli(
        cache_embedding, modello_whisper, modello_embedding
    )
    if not destinazioni:
        # Tutti in cache, o dimensioni ignote: niente da controllare. Meglio
        # nessun avviso che un avviso con una cifra inventata.
        return

    insufficienti: list[tuple[str, int, int]] = []
    for percorso, etichetta, richiesto in destinazioni:
        libero = disk_free_bytes(percorso)
        if libero is None:
            continue
        if libero < richiesto:
            insufficienti.append((etichetta, libero, richiesto))

    if not insufficienti:
        return

    for etichetta, libero, richiesto in insufficienti:
        log.error(
            "   Spazio disco insufficiente su %s: %s liberi, ne servono ~%s "
            "(modelli + margine per video e slide).",
            etichetta,
            _gb(libero),
            _gb(richiesto),
        )

    if ignora:
        log.warning(
            "   Continuo lo stesso perche' hai chiesto di ignorare il controllo "
            "(--ignora-spazio): se il download si interrompe, la cache va rifatta."
        )
        return

    log.error(
        "\n❌ Fermo il download: non partirebbe e lascerebbe il PC a meta'.\n"
        "   Libera spazio, oppure indica un'altra cartella con --semantic-cache-dir,\n"
        "   oppure HF_HUB_CACHE, oppure rilancia con --ignora-spazio se sei\n"
        "   sicuro che lo spazio si liberi da solo durante il download."
    )
    sys.exit(1)


def _try_system_install(winget_id: str, apt_pkg: str, brew_pkg: str) -> bool:
    """Tenta auto-install tool di sistema via package manager nativo.

    Prova nell'ordine giusto per la piattaforma: winget (Windows), brew
    (macOS), apt (Linux). Restituisce True se l'installazione è riuscita.

    Il nome del programma non e' un parametro: lo nomina solo chi chiama, nel
    proprio messaggio. Prima arrivava anche qui, e nessuno lo leggeva — una
    firma che prometteva un'informazione che il corpo ignorava.
    """
    # Ogni tentativo è (env_extra, argv, label): env_extra rende il package
    # manager non interattivo, così il bootstrap non si blocca su una conferma
    # che nessuno può vedere (l'output è DEVNULL).
    commands: list[tuple[dict[str, str], list[str], str]] = []
    if sys.platform == "win32":
        commands.append(
            (
                {},
                # Stessi flag di genera_video.bat: id separato (winget non
                # accetta piu' l'id come ultimo argomento senza --id), -e per
                # il match esatto, scope user per non chiedere i permessi di
                # admin, e i flag non interattivi perche' stdout/stderr
                # vengono catturati e nessuna conferma sarebbe visibile.
                # Le opzioni di comandi esterni sono composte a runtime: non
                # sono flag della nostra CLI (test_cli verifica che ogni
                # "--flag" scritto in config esista nel parser argparse).
                [
                    "winget",
                    "install",
                    "--" + "id",
                    winget_id,
                    "-e",
                    "--" + "scope",
                    "user",
                    "--" + "silent",
                    "--accept-package-agreements",
                    "--accept-source-agreements",
                    "--" + "disable-interactivity",
                ],
                f"winget install {winget_id}",
            )
        )
    elif sys.platform == "darwin":
        if brew_pkg:
            commands.append((_BREW_ENV, ["brew", "install", brew_pkg], f"brew install {brew_pkg}"))
    # Solo Linux ha apt. Senza questo gate, su macOS un brew fallito finiva con
    # `sudo apt-get`: su un Mac quello chiede la password sudo dentro una
    # subprocess muta, e l'utente vede solo un processo apparentemente bloccato.
    elif apt_pkg:
        commands.append(({}, ["sudo", "apt-get", "install", "-y", apt_pkg], f"sudo apt-get install -y {apt_pkg}"))

    ultimo_output: bytes | str | None = None
    for env_extra, cmd, label in commands:
        try:
            print(f"   ⏳ {label} ...", end=" ", flush=True)
            subprocess.run(
                cmd,
                env={**os.environ, **env_extra},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=_SYSTEM_INSTALL_TIMEOUT,
                check=True,
            )
            print("✅")
            return True
        except subprocess.CalledProcessError as e:
            ultimo_output = e.stdout
            print("❌ (tento alternativa)")
        except subprocess.TimeoutExpired as e:
            ultimo_output = e.stdout
            print("⏰ timeout (tento alternativa)")
        except FileNotFoundError:
            ultimo_output = None
            print("❌ (package manager assente, tento alternativa)")
    _print_output_tail(ultimo_output, _SYSINSTALL_TAIL_LINES)
    return False


def _ffmpeg_disponibile() -> bool:
    """True se `ffmpeg -version` risponde (non basta "il comando esiste")."""
    try:
        res = subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _aggiorna_path_da_registro() -> None:
    """Rilegge il PATH dal registro su Windows dopo un'installazione di sistema.

    winget/Chocolatey mettono il binario in una cartella che aggiungono al
    PATH *utente*, ma il processo corrente ha ereditato il PATH di quando e'
    partito: senza questo aggiornamento `ffmpeg -version` non trova il
    binario appena installato e il bootstrap lo dichiara mancante. Sugli altri
    sistemi non c'e' nulla da fare.
    """
    if sys.platform != "win32":
        return
    # Il PATH letto dal registro di Windows e' SEMPRE separato da ';', anche
    # quando questo codice viene eseguito da un test su un altro sistema con
    # sys.platform patched: usare os.pathsep li' separerebbe le lettere di unita'
    # (C:) invece delle voci.
    separatore = ";"
    try:
        import winreg

        chiavi = (
            (winreg.HKEY_CURRENT_USER, "Environment"),
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        )
        nuove: list[str] = []
        for radice, percorso in chiavi:
            try:
                with winreg.OpenKey(radice, percorso) as chiave:
                    valore, _ = winreg.QueryValueEx(chiave, "Path")
            except OSError:
                # Una chiave assunta non deve cancellare l'altra: il PATH
                # utente e' quello che conta per winget senza admin.
                continue
            if isinstance(valore, str):
                # REG_EXPAND_SZ: il registro conserva %SystemRoot% / %LOCALAPPDATA%
                # letterali. Senza expandvars il PATH risultante conterrebbe
                # cartelle inesistenti e l'ffmpeg appena installato resterebbe
                # invisibile al controllo seguente.
                nuove.extend(
                    os.path.expandvars(part) for part in valore.split(separatore) if part
                )
        if nuove:
            # Il PATH corrente va tenuto: puo' contenere cartelle della venv o
            # aggiunte a mano che non sono nel registro.
            unite = os.environ.get("PATH", "").split(separatore) + nuove
            visti: set[str] = set()
            ordinati: list[str] = []
            for parte in unite:
                if parte and parte.lower() not in visti:
                    visti.add(parte.lower())
                    ordinati.append(parte)
            os.environ["PATH"] = separatore.join(ordinati)
    except (ImportError, OSError):
        return


def _verifica_ffmpeg() -> None:
    """Accerta che ffmpeg sia DAVVERA utilizzabile, anche dopo l'auto-install.

    Il package manager puo' rispondere "ok" senza aver installato niente (feed
    che risponde 504, visto nella CI del 19/10/2026), e il PATH del processo
    puo' essere vecchio. Per questo il binario si ricontrolla SEMPRE dopo
    `_try_system_install`, non solo quando quest'ultimo dice di aver fallito:
    fidarsi del suo exit code e' il modo piu' rapido per arrivare a meta'
    trascrizione e morire con FileNotFoundError.
    """
    if _ffmpeg_disponibile():
        log.debug("   ffmpeg trovato.")
        return
    log.info("🔧 ffmpeg non trovato — tentativo auto-install...")
    installato = _try_system_install(
        winget_id="Gyan.FFmpeg.Shared",
        apt_pkg="ffmpeg",
        brew_pkg="ffmpeg",
    )
    _aggiorna_path_da_registro()
    if _ffmpeg_disponibile():
        log.info("   ✅ ffmpeg disponibile e verificato con `ffmpeg -version`.")
        return
    # ffmpeg e' indispensabile: video.py lo lancia come processo per
    # l'encoding (non e' una libreria linkata). Senza, la run arriva in fondo
    # e muore con un FileNotFoundError dopo dieci minuti di trascrizione e
    # OCR, che e' la diagnosi piu' lontana dalla causa che si possa immaginare.
    # Tesseract, sopra, esce subito: qui si fa lo stesso.
    esito_installazione = (
        "Il package manager ha segnalato successo ma `ffmpeg -version` non risponde: "
        "l'installazione non e' davvero disponibile (PATH vecchio o pacchetto non installato)."
        if installato
        else "Auto-install fallita."
    )
    log.error(
        "\n❌ FFMPEG NON VERIFICATO — obbligatorio per montare il video.\n"
        "   %s\n"
        "   Scaricalo da: %s\n"
        "   Oppure installalo con: winget install Gyan.FFmpeg.Shared\n"
        "   (apt: `apt-get install ffmpeg` / brew: `brew install ffmpeg`)\n"
        "   Poi rilancia genera_video.bat (dettagli: docs/troubleshooting.md).\n",
        esito_installazione,
        _FFMPEG_DOWNLOAD_URL,
    )
    sys.exit(1)


# Righe di output mostrate quando un'installazione fallisce: abbastanza per
# capire la causa (rete? compilazione? permessi?), non tutto il log che
# seppellirebbe il messaggio successivo (quali pacchetti installare a mano).
_PIP_TAIL_LINES = 15
_SYSINSTALL_TAIL_LINES = 10


def _try_pip_install(package: str, upgrade: bool = False) -> bool:
    """Tenta di installare (o aggiornare, con upgrade=True) un pacchetto via pip.

    In caso di fallimento stampa la coda dell'output di pip: prima l'output
    finiva in DEVNULL e restava solo un ❌ muto (il caso del PC con quattro
    pacchetti falliti senza diagnosi).
    """
    try:
        print(f"   ⏳ pip install {'-U ' if upgrade else ''}{package} ...", end=" ", flush=True)
        cmd = [sys.executable, "-m", "pip", "install"]
        if upgrade:
            cmd.append("-U")
        cmd.append(package)
        subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            # stdin chiuso: un pip che chiede qualcosa (indice privato, keyring)
            # deve fallire subito invece di restare appeso fino al timeout.
            stdin=subprocess.DEVNULL,
            # Senza text/encoding, su una console cp1252 i messaggi di errore
            # di pip con caratteri accentati arrivano come bytes e vengono
            # poi decodificati come UTF-8: la diagnosi si legge male proprio
            # quando serve.
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=True,
        )
        print("✅")
        return True
    except subprocess.CalledProcessError as e:
        print("❌")
        _print_output_tail(e.stdout, _PIP_TAIL_LINES)
        return False
    except subprocess.TimeoutExpired as e:
        print("⏰ timeout")
        _print_output_tail(e.stdout, _PIP_TAIL_LINES)
        return False


def _print_output_tail(output: bytes | str | None, max_lines: int) -> None:
    """Stampa le ultime righe di un output catturato (niente se non ce n'e')."""
    if not output:
        return
    testo = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output
    righe = [riga.strip() for riga in testo.splitlines() if riga.strip()]
    for riga in righe[-max_lines:]:
        print(f"      | {riga[:200]}")


def _req_name(req: str) -> str:
    """Nome pip di un requisito: 'numpy>=1.26.0' -> 'numpy'."""
    return re.split(r"[<>=!~\s]", req, maxsplit=1)[0]


def _normalizza_nome_pip(nome: str) -> str:
    """Nome pip in forma canonica PEP 503 ('Python_PPTX' -> 'python-pptx')."""
    return re.sub(r"[-_.]+", "-", nome).lower()


@lru_cache(maxsize=1)
def _versioni_installate() -> dict[str, str]:
    """Versione di ogni pacchetto installato, letta una volta dalle cartelle .dist-info.

    `importlib.metadata.version(nome)` cerca la cartella giusta a ogni
    chiamata (una scansione di site-packages per pacchetto): il bootstrap ne
    chiede una ventina a ogni avvio, ~11 ms misurati contro ~1 ms per una sola
    scansione di sys.path. La cartella .dist-info si chiama gia'
    `nome-versione.dist-info`; se un pacchetto non e' li' (installazione
    esotica) si ripiega su importlib.metadata, che resta la fonte di verita'.
    """
    mappa: dict[str, str] = {}
    for voce in sys.path:
        try:
            with os.scandir(voce) as cartella:
                for dist in cartella:
                    nome_dir = dist.name
                    if not nome_dir.endswith(".dist-info") or not dist.is_dir():
                        continue
                    nome, sep, versione = nome_dir[: -len(".dist-info")].rpartition("-")
                    if sep and nome and versione:
                        mappa.setdefault(_normalizza_nome_pip(nome), versione)
        except OSError:
            continue
    return mappa


def _installed_version(pip_name: str) -> str | None:
    """Versione installata del pacchetto, o None se non presente."""
    veloce = _versioni_installate().get(_normalizza_nome_pip(pip_name))
    if veloce is not None:
        return veloce
    # Import locale: `importlib.metadata` costa ~60 ms (scansione di sys.path
    # all'import) e serve solo come ripiego quando manca la cartella .dist-info.
    # Tenerlo in cima lo faceva pagare a OGNI avvio, anche a --version.
    import importlib.metadata

    try:
        return importlib.metadata.version(pip_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _spec_ok(req: str, installed: str) -> bool:
    """True se ``installed`` soddisfa la parte di versione di ``req``.

    Se la verifica non è possibile (packaging assente, versione non
    parseabile) si prosegue: il bootstrap non deve bloccare l'avvio per un
    dubbio, semmai per un guasto accertato.
    """
    name = _req_name(req)
    spec = req[len(name) :].strip()
    if not spec:
        return True
    try:
        from packaging.specifiers import SpecifierSet

        return bool(SpecifierSet(spec).contains(installed))
    except Exception:
        return True


def _missing_or_old(req: str) -> str | None:
    """Motivo per cui un requisito va installato/aggiornato, o None se è a posto."""
    installed = _installed_version(_req_name(req))
    if installed is None:
        return "assente"
    if _spec_ok(req, installed):
        return None
    return f"versione {installed}"


def _import_error_detail(exc: BaseException) -> str:
    """Errore d'import con la sua causa radice, se presente.

    L'eccezione esterna è spesso generica ("C extension: None not built"): la
    riga utile per capire cosa fare (es. "Please upgrade numpy to >= 1.26.0")
    sta nella causa.
    """
    detail = f"{type(exc).__name__}: {exc}"
    cause = exc.__cause__
    if cause is not None:
        detail += f" | causa: {type(cause).__name__}: {cause}"
    return detail


def _is_env_blocked_import(import_name: str, exc: Exception) -> bool:
    """True se l'errore d'import di un pacchetto opzionale è "installato ma
    bloccato dall'ambiente" (es. DLL PyAV bloccata su Windows, ffmpeg di
    sistema mancante) e NON "pacchetto mancante" (che va installato)."""
    if import_name not in ("moviepy", "faster_whisper"):
        return False
    # ModuleNotFoundError = pacchetto (o dipendenza, es. numpy/av) davvero
    # mancante: va installato, non ignorato.
    if isinstance(exc, ModuleNotFoundError):
        return False
    return isinstance(exc, (ImportError, RuntimeError))


def _verifica_import_richiesta() -> bool:
    """True se la verifica COMPLETA degli import va fatta anche senza installazioni.

    ``SYNC_VIDEO_VERIFICA_IMPORT=1`` la riporta su ogni avvio: serve a chi
    sospetta un ambiente rotto e preferisce il messaggio lungo adesso invece di
    un traceback al primo uso (es. su un PC altrui, o dopo un `pip` esterno).
    """
    return os.environ.get("SYNC_VIDEO_VERIFICA_IMPORT", "").strip().lower() in {
        "1",
        "si",
        "true",
        "yes",
        "on",
    }


def _ensure_pip_packages() -> None:
    """Installa/aggiorna i pacchetti richiesti e verifica che si importino.

    Due passaggi, in quest'ordine:
    1. metadata (``importlib.metadata``, nessun import): i pacchetti assenti o
       sotto la versione minima vengono installati con ``pip install -U``. Un
       pacchetto troppo vecchio può far fallire l'import di un ALTRO pacchetto,
       e il messaggio giusto in quel caso è "X è vecchio", non "Y manca".
    2. import di ciascun pacchetto: se resta un import rotto con il pacchetto
       installato, l'errore viene mostrato per intero (con la causa radice)
       invece di lasciar esplodere un traceback a metà avvio. Questo passo gira
       SOLO se qualcosa è stato appena installato/aggiornato, o se
       ``SYNC_VIDEO_VERIFICA_IMPORT=1`` lo chiede: su un ambiente che non
       abbiamo toccato costava 1,39 s di import a OGNI avvio (fastembed 0,86 s,
       poi moviepy, av, onnxruntime...) per ripetere un controllo che il pin
       delle versioni ha già fatto, e l'import che serve davvero lo fa comunque
       il codice al primo uso.

    Esce con codice 1 se qualcosa resta non installabile o non importabile.
    """
    to_install = []
    for pip_req in _active_required_packages().values():
        reason = _missing_or_old(pip_req)
        if reason:
            to_install.append((pip_req, reason))

    if to_install:
        log.info("🔧 Pacchetti da installare/aggiornare: %s", ", ".join(p[0] for p in to_install))
        log.info("   Installazione automatica in corso...")

        falliti: list[str] = []
        for pip_req, reason in to_install:
            log.info("   %s (%s) ...", pip_req, reason)
            if _try_pip_install(pip_req, upgrade=True):
                log.info("   ✅ %s ok.", pip_req)
            else:
                log.warning("   ❌ %s NON installato.", pip_req)
                falliti.append(pip_req)

        # pip ha appena scritto nuove cartelle .dist-info: la mappa in cache
        # e' vecchia. Senza questo, piu' avanti nella stessa run (updates.py,
        # un secondo bootstrap) _installed_version restituisce la versione
        # di prima dell'installazione.
        _versioni_installate.cache_clear()

        if falliti:
            # Solo i falliti: dire "installa manualmente" elencando anche i
            # pacchetti appena installati con ✅ indicava l'utente a reinstallare
            # cose gia' corrette (e a nascondere il vero colpevole).
            log.error(
                "\nAlcuni pacchetti non sono stati installati. Installa manualmente:\n"
                "   pip install -U %s\n"
                "Oppure: pip install -r strumenti/requirements.txt",
                " ".join(falliti),
            )
            sys.exit(1)

        log.info("   ✅ Tutti i pacchetti installati.")

    # --- Verifica degli import (dopo gli eventuali aggiornamenti) ---
    # Solo su un ambiente che questa run ha toccato: vedi il docstring. Il
    # controllo costa 1,39 s di import e su una macchina sana non aggiunge
    # niente a cio' che il pin delle versioni ha gia' verificato.
    if not to_install and not _verifica_import_richiesta():
        log.debug("   Verifica degli import saltata: nessun pacchetto installato in questa run.")
        return
    broken = []
    for import_name, pip_req in _active_required_packages().items():
        try:
            __import__(import_name)
        except (ImportError, RuntimeError) as e:
            # Alcuni pacchetti possono fallire l'import anche se installati:
            # MoviePy se manca uno strumento di sistema (FFmpeg), oppure
            # faster-whisper se Windows blocca una DLL di PyAV. In entrambi
            # i casi il pacchetto è presente: la verifica dello strumento di
            # sistema avviene più avanti nel bootstrap e la trascrizione usa
            # OpenVINO (che non dipende da av).
            if _is_env_blocked_import(import_name, e):
                log.debug(
                    "   %s installato ma import bloccato dall'ambiente (%s): proseguo.",
                    pip_req,
                    e,
                )
                continue
            broken.append((pip_req, e))

    if broken:
        # Installato ma non importabile: quasi sempre una dipendenza con la
        # versione sbagliata, non il pacchetto in sé (16/09/2026: numpy 1.24.3
        # faceva fallire pytesseract, perché pytesseract importa pandas).
        log.error(
            "\n❌ Pacchetti installati ma non importabili: %s\n"
            "   Causa più probabile: una dipendenza dell'ambiente ha la versione\n"
            "   sbagliata (es. numpy troppo vecchio per il pandas di pytesseract).\n"
            "   Diagnosi completa:  %s -m pip check\n"
            "   Riparazione:        %s -m pip install -U <pacchetto>",
            ", ".join(req for req, _ in broken),
            sys.executable,
            sys.executable,
        )
        for pip_req, err in broken:
            log.error("   %s -> %s", pip_req, _import_error_detail(err))
        sys.exit(1)


def installa_dipendenze_se_mancano() -> bool:
    """Installa i pacchetti pip mancanti. True se ne ha installati qualcuno.

    Va chiamata in cima a `main.py`, **prima** dei moduli che importano le
    terze parti. Senza, su un PC nuovo `from moviepy import ...` muore con
    ModuleNotFoundError PRIMA che `bootstrap()` venga eseguito: l'errore
    cadeva sul primo import pesante e l'installazione automatica, che sta
    dentro `main()`, non partiva mai. Il traceback diceva solo
    "No module named 'moviepy'", senza dire che il progetto si installa da solo.

    Costa una lettura di metadata per pacchetto e niente altro quando è tutto
    già presente (il caso normale, e quello di ogni test): l'installazione vera
    e propria parte solo se qualcosa manca.

    Tesseract, ffmpeg e i modelli NON vengono toccati qui: sono compiti di
    `bootstrap()`, che gira dopo e li copre con i messaggi di primo avvio.
    """
    # La finestra di Python va controllata QUI, prima di ogni metadata/pip:
    # farlo solo dentro bootstrap() (che gira piu' avanti) faceva partire
    # decine di `pip install` destinati a fallire su Python troppo recente,
    # con minuti di compilazioni dai sorgenti e messaggi di toolchain.
    if sys.version_info[:2] < _PYTHON_MIN:
        log.error(
            "❌ Serve Python %d.%d o piu' nuovo (hai %s).",
            _PYTHON_MIN[0],
            _PYTHON_MIN[1],
            platform.python_version(),
        )
        raise SystemExit(1)
    _rifiuta_python_troppo_recente()
    if not any(_missing_or_old(req) for req in _active_required_packages().values()):
        return False
    log.info("🔧 Primo avvio su questo PC: installo i pacchetti necessari...")
    log.info("   (una tantum, qualche minuto: dopo non succede più)")
    _ensure_pip_packages()
    return True


# Finestra di versioni supportate: definita in hardware.py perche' anche
# verifica_pc.py la usa, e non puo' importare config (vedi hardware.py).
# Il limite inferiore e' controllato inline qui sotto; il superiore da
# _rifiuta_python_troppo_recente.
PYTHON_MAX = _PYTHON_MAX


def _rifiuta_python_troppo_recente() -> None:
    """Si ferma se Python e' piu' nuovo di quanto il progetto regga.

    Il limite inferiore (3.11) e' una condizione ovvia. Questo no, e serve
    perche' il fallimento senza guardia e' il peggiore possibile: arriva
    DENTRO pip, dopo che il programma ha gia' scaricato 2,7 GB di modelli.

    Oggi (2026-12) il 3.14 e' bloccato da un conflitto tra pacchetti terzi:
      moviepy 2.2.1 (ultima uscita) vuole pillow<12
      fastembed (dalla 0.10) su Python >=3.14 pretende pillow>=12
      -> nessuna versione di pillow li soddisfa insieme (ResolutionImpossible)
    A monte c'e' anche il pin fastembed==0.5.1 (pooling CLS vs mean, A/B
    divergente: vedi requirements.txt) che tiene pillow<11, e pillow 10.4.0
    pubblica wheel fino a cp313, nessuna per cp314.

    Su un 3.14 pip non trova nulla e prova a COMPILARE pillow da sorgente:
    minuti di compilazione, o un errore di toolchain che non nomina la causa
    vera. Meglio una riga che dice cosa fare.

    Non e' un blocco permanente: quando moviepy (o fastembed) sciolgono il
    vincolo su pillow, si alza questo numero e si aggiunge la versione alla
    matrice della CI.
    """
    # PYTHON_MAX e' INCLUSIVO e il confronto e' su (major, minor) solo.
    # Confronto di tupla intera: (3, 13, 1, ...) NON e' minore di (3, 13),
    # quindi un Python 3.13.1 reale verrebbe respinto: il programma si
    # rifiuterebbe di partire sulla versione che la CI ha dichiarato verde.
    # Confronto stretto: (3, 13) < (3, 13) e' falso, quindi il 3.13 stesso,
    # che e' proprio quello verificato, verrebbe respinto.
    if (sys.version_info.major, sys.version_info.minor) <= PYTHON_MAX:
        return
    log.error("")
    log.error("=" * 70)
    log.error(" Python %d.%d troppo recente per questo programma.",
              sys.version_info.major, sys.version_info.minor)
    log.error("=" * 70)
    log.error(" Le dipendenze non hanno ancora i binari per questa versione:")
    log.error(" moviepy 2.2.1 chiede pillow<12 e fastembed (dalla 0.10) qui")
    log.error(" vorrebbe pillow>=12: nessuna versione li accontenta insieme.")
    log.error("")
    log.error(" Versioni verificate: Python 3.11, 3.12, 3.13.")
    log.error("")
    log.error(" Cosa fare:")
    log.error("   1. scarica Python 3.13 da https://www.python.org/downloads/")
    log.error("   2. rilancia lo stesso file .bat: lo trova da solo e lo usa.")
    log.error("")
    log.error(" Se vuoi restare su questa versione, l'aggiornamento e' possibile")
    log.error(" ma richiede che moviepy/fastembed alzino il tetto su pillow.")
    log.error("=" * 70)
    sys.exit(1)


# Guardia GROSSOLANA sulla dimensione di ita.traineddata (tessdata_fast e'
# ~1.1 MB): serve solo a scartare un file vuoto, troncato o una pagina HTML
# di errore, non a validarne il contenuto. Un valore esatto renderebbe il
# download fragile se upstream aggiorna il modello.
_TRAINEDDATA_MIN_BYTES = 100_000
_TRAINEDDATA_MAX_BYTES = 50_000_000

# Host da cui si accetta il modello. L'URL e' una costante del progetto, ma
# `urllib` segue i redirect: un endpoint compromesso o un DNS dirottato puo'
# far arrivare il file da un altro host. `ita.traineddata` e' un binario che
# Tesseract interpreta, quindi si controlla sia l'URL richiesto sia quello
# FINALE (github.com/.../raw/... reindirizza a raw.githubusercontent.com).
_TRAINEDDATA_HOSTS = frozenset({"github.com", "raw.githubusercontent.com"})


def _verifica_origine_traineddata(url: str) -> None:
    """Rifiuta un modello che non arriva in HTTPS dagli host di tessdata.

    Raises:
        ValueError: schema diverso da HTTPS, o host fuori da
            ``_TRAINEDDATA_HOSTS``.
    """
    import urllib.parse

    parti = urllib.parse.urlsplit(url)
    host = (parti.hostname or "").lower()
    if parti.scheme != "https":
        raise ValueError(f"ita.traineddata va scaricato in HTTPS, non da {url!r}")
    if host not in _TRAINEDDATA_HOSTS:
        raise ValueError(
            f"host non ammesso per ita.traineddata: {host!r} "
            f"(ammessi: {', '.join(sorted(_TRAINEDDATA_HOSTS))})"
        )


def _download_traineddata(url: str, dest: Path) -> None:
    """Scarica `url` in `dest` in modo atomico (temporaneo `.part` + os.replace).

    Il temporaneo ha un nome univoco e sta nella stessa cartella di `dest`,
    cosi' `os.replace` e' atomico e due run concurrenti non si pestano (lo
    stesso motivo di `atomic_write_text`). Prima di promuoverlo si verifica
    che non sia vuoto e che la dimensione sia plausibile: una rete interrotta
    lascia un `.part` troncato, che non deve mai diventare il file finale.
    In caso di errore il temporaneo viene rimosso e l'eccezione e' rilanciata
    a chi decide come avvisare (bootstrap): il file finale resta intatto.
    Il download ha un timeout di 30 secondi: con `urlretrieve` una rete ferma
    bloccava il bootstrap per sempre, senza distinguerlo da un file enorme.
    L'origine (schema e host) si controlla PRIMA e DOPO i redirect: vedi
    ``_verifica_origine_traineddata``.
    """
    import urllib.request

    _verifica_origine_traineddata(url)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=dest.name + ".", suffix=".part")
    os.close(fd)  # il file viene riaperto in 'wb': su Windows un fd aperto bloccherebbe
    tmp = Path(tmp_name)
    try:
        with urllib.request.urlopen(url, timeout=30) as risposta, tmp.open("wb") as out:
            # `geturl()` e' l'URL FINALE dopo i redirect. I fake dei test che
            # non lo espongono ricadono sull'URL richiesto, gia' verificato.
            geturl = getattr(risposta, "geturl", None)
            if callable(geturl):
                _verifica_origine_traineddata(str(geturl()))
            shutil.copyfileobj(risposta, out, length=65536)
        size = tmp.stat().st_size
        if not _TRAINEDDATA_MIN_BYTES <= size <= _TRAINEDDATA_MAX_BYTES:
            raise OSError(
                f"dimensione inaspettata ({size} byte) per ita.traineddata: "
                "file vuoto/troncato oppure pagina di errore"
            )
        os.replace(tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def bootstrap(*, ignora_spazio: bool = False, whisper_model: str | None = None) -> None:
    """
    Verifica e installa automaticamente tutte le dipendenze.
    - Python 3.11..3.13 (finestra in hardware.py; i due limiti sono reali:
      vedi `_rifiuta_python_troppo_recente`, non e' solo documentazione)
    - Pacchetti pip (auto-install)
    - Tesseract OCR (auto-install via winget/apt/brew)
    - ffmpeg (auto-install via winget/apt/brew, SEMPRE riverificato)

    Deve essere chiamata esplicitamente da main.py all'avvio.

    `ignora_spazio` (da `--ignora-spazio`) trasforma il blocco per disco
    insufficiente in un semplice avviso. Per default il download dei modelli
    non parte se lo spazio non c'è: vedi `_avvisa_spazio_insufficiente`.
    `whisper_model` (da `--whisper-model`/WHISPER_MODEL) e' la taglia che la
    run scaricera' davvero: il controllo dello spazio va fatto su QUELLA, non
    sempre su `DEFAULT_WHISPER_MODEL` (medium/large pesano fino a 6x small).
    """
    # --- Python version ---
    if sys.version_info[:2] < _PYTHON_MIN:  # guardia runtime per utenti finali
        log.error("Richiesto Python 3.11 o superiore. Versione attuale: %s", sys.version)
        sys.exit(1)
    _rifiuta_python_troppo_recente()

    # --- Pip packages (assenti o vecchi; "non importabili" solo se qualcosa
    # e' stato appena installato, vedi `_ensure_pip_packages`) ---
    _ensure_pip_packages()

    # --- Tesseract OCR ---
    import pytesseract  # garantito installato dal bootstrap pip qui sopra

    # La cartella locale del progetto: contiene ita.traineddata quando
    # l'italiano non e' installato nel sistema (vedi _ensure_italian_tessdata,
    # che decide se e come usarla). Non viene impostata qui come
    # TESSDATA_PREFIX: la scelta richiede di sapere cosa ha gia' Tesseract.
    _local_tessdata = BASE_DIR / "tessdata"

    tesseract_found = False
    for c in _TESSERACT_CANDIDATE:
        if os.path.exists(c):
            pytesseract.pytesseract.tesseract_cmd = c
            log.debug("   Tesseract trovato: %s", c)
            tesseract_found = True
            break

    if not tesseract_found:
        # Prova nel PATH
        try:
            subprocess.run(
                ["tesseract", "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False
            )
            log.debug("   Tesseract trovato nel PATH.")
            tesseract_found = True
        except (OSError, subprocess.TimeoutExpired):
            # OSError include FileNotFoundError ma anche PermissionError e
            # "è una cartella" (PATH sporco): prima il bootstrap moriva con
            # un traceback invece di provisionare Tesseract da solo.
            pass

    if not tesseract_found:
        log.info("🔧 Tesseract OCR non trovato — tentativo auto-install...")
        _try_system_install(
            winget_id="UB-Mannheim.TesseractOCR",
            apt_pkg="tesseract-ocr",
            brew_pkg="tesseract",
        )
        # Riverifica dopo installazione
        for c in _TESSERACT_CANDIDATE:
            if os.path.exists(c):
                pytesseract.pytesseract.tesseract_cmd = c
                tesseract_found = True
                log.info("   ✅ Tesseract installato: %s", c)
                break
        if not tesseract_found:
            try:
                subprocess.run(
                    ["tesseract", "--version"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
                tesseract_found = True
                log.info("   ✅ Tesseract installato nel PATH.")
            except (OSError, subprocess.TimeoutExpired):
                pass

    # Il vecchio re-scan delle due directory Windows standard è stato rimosso:
    # sono già in _TESSERACT_CANDIDATE e arrivare a questo punto prova che nessuna delle
    # due esiste. Le stringhe usavano anche backslash raddoppiati in raw string,
    # quindi avrebbero cercato un path diverso da quello reale.
    if not tesseract_found:
        log.error(
            "\n❌ TESSERACT OCR NON TROVATO — necessario per estrarre il testo dalle slide.\n"
            "   Auto-install fallita. Scaricalo da: %s\n"
            "   Oppure installalo con: winget install --id UB-Mannheim.TesseractOCR -e\n"
            "   La lingua italiana (ita.traineddata) viene scaricata da sola in tessdata/\n"
            "   al prossimo avvio riuscito.\n"
            "   Poi rilancia genera_video.bat (dettagli: docs/troubleshooting.md).\n",
            _TESSERACT_DOWNLOAD_URL,
        )
        sys.exit(1)

    # --- Lingua italiana per Tesseract (portabile su tutte le piattaforme) ---
    # ita.traineddata NON e' nel repo (cartella tessdata/ gitignored). Su alcune
    # piattaforme (brew tesseract, apt tesseract-ocr) l'italiano non e' incluso:
    # se manca, viene scaricato in una cartella locale del progetto e usato via
    # TESSDATA_PREFIX. Nessun intervento manuale.
    tesseract_exe = pytesseract.pytesseract.tesseract_cmd or "tesseract"
    _langs, _system_tessdata = _list_tessdata(tesseract_exe)

    if "ita" not in _langs:
        _local_tessdata.mkdir(parents=True, exist_ok=True)
        # TESSDATA_PREFIX SOSTITUISCE la cartella di sistema: prima di puntarla
        # qui si specchiano dentro i modelli che gia' esistono, cosi' eng e osd
        # non spariscono (il testo inglese dentro slide italiane verrebbe
        # riconosciuto col modello italiano, peggiorandone la precisione).
        if _system_tessdata is not None:
            _mirrored = _mirror_system_tessdata(_system_tessdata, _local_tessdata)
            if _mirrored:
                log.info(
                    "   Tessdata locale: copiati %d modelli di lingua di sistema (eng/osd).",
                    _mirrored,
                )
        ita_path = _local_tessdata / "ita.traineddata"
        if not ita_path.exists():
            log.info("🔧 Lingua italiana Tesseract mancante: scarico ita.traineddata (una tantum)...")
            try:
                # URL fisso del repo ufficiale tessdata_fast (nessun input utente).
                # Il download e' atomico: un file troncato non diventa mai il
                # definitivo, quindi le run successive lo ritentano.
                _download_traineddata(
                    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/ita.traineddata",
                    ita_path,
                )
                log.info("   ✅ ita.traineddata scaricato in %s", _local_tessdata)
            except Exception as e:
                log.warning("   \u26a0\ufe0f  Scaricamento ita.traineddata fallito: %s", e)
        if ita_path.exists():
            os.environ["TESSDATA_PREFIX"] = str(_local_tessdata)
            log.debug("   TESSDATA_PREFIX impostato su: %s", _local_tessdata)

    # --- ffmpeg (verifica sempre, non solo se l'installazione fallisce) ---
    _verifica_ffmpeg()

    # --- Primo avvio: i modelli ML si scaricano al primo uso ---
    # Lo dico PRIMA, non mentre succede: il silenzio di un download da qualche
    # gigabyte è indistinguibile da un blocco, e la cosa piu' probabile a quel
    # punto e' chiudere il programma e non riaprirlo.
    modello_whisper = whisper_model or DEFAULT_WHISPER_MODEL
    _annuncia_primo_avvio(
        _modelli_mancanti(
            Path(DEFAULT_EMBEDDING_CACHE_DIR),
            modello_whisper,
            DEFAULT_EMBEDDING_MODEL,
        ),
        embedding_cache=Path(DEFAULT_EMBEDDING_CACHE_DIR),
        whisper_model=modello_whisper,
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        ignora_spazio=ignora_spazio,
    )


# =====================================================================
# VALORI DI DEFAULT (sovrascrivibili da CLI)
# =====================================================================
DEFAULT_PDF = "presentazione.pdf"  # supporta anche .ppt/.pptx (convertiti automaticamente)
DEFAULT_OUTPUT_VIDEO = "video_finale.mp4"
DEFAULT_SLIDES_DIR = "temp_slides"

# Formati accettati come presentazione e come audio, in UN solo posto.
# Prima vivevano in tre copie (validazione, ricerca libera, referto verifica):
# tre modi di divergere in silenzio. Chi supporta un nuovo formato aggiorna
# qui; ocr.PRESENTATION_SUFFIXES resta separato di proposito (sono i formati
# da CONVERTIRE, senza .pdf che e' gia' pronto).
PRESENTATION_ACCEPTED_SUFFIXES = frozenset({".pdf", ".pptx", ".ppt"})
AUDIO_SEARCH_SUFFIXES = frozenset({".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"})

# --- Sincronizzazione semantica (sentence embeddings, offline) ---
# Modelli multilingue ONNX (fastembed). Supportano l'italiano senza prefissi.
#
# ⚠️ REGOLA DI SCELTA MODELLO (documentata ad oggi):
#   e5-large è il modello DA PREFERIRE. Testato A/B su podcast reale
#   (10 slide, flusso ordinato): similarità media 0.791 vs
#   0.380 (MiniLM) e 0.421 (mpnet-base), e durate tutte bilanciate
#   (104-188s) senza anomalie, mentre MiniLM/mpnet producevano slide da
#   8-20s e 332s. Confermato anche sul podcast da 8 slide (0.834 vs 0.612
#   MiniLM e 0.534 mpnet, stesse ancore esatte a delta 0.00s).
#
#   QUANDO VALUTARE UN'ALTERNATIVA: solo se è (1) con accuratezza uguale o
#   maggiore E (2) più veloce/leggera. La precisione della sincronizzazione
#   è la priorità assoluta: un modello più veloce che abbassa la similarità
#   media o il segnale semantico NON va adottato. Prima di cambiare
#   DEFAULT_EMBEDDING_MODEL, ripetere il test A/B completo (vedi
#   config.py / README) verificando similarità media, durate bilanciate e
#   zero slide anomale. Tenere d'occhio i rilasci di intfloat/multilingual-e5
#   e i nuovi sentence-embedding multilingue ONNX più efficienti.
#
# Default: multilingual-e5-large (1024 dim, ~2.2 GB).
# Costo: +2.2 GB di download e ~37s di embedding per 24 min di podcast.
DEFAULT_EMBEDDING_MODEL = os.environ.get(
    "EMBEDDING_MODEL",
    "intfloat/multilingual-e5-large",
)
# Fallback automatico: se il modello principale non si carica (es. download
# interrotto), la sincronizzazione riprova con mpnet prima di arrendersi.
DEFAULT_EMBEDDING_MODEL_ALTERNATE = os.environ.get(
    "EMBEDDING_MODEL_ALTERNATE",
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
)
DEFAULT_EMBEDDING_CACHE_DIR = str(
    Path(os.environ.get("EMBEDDING_CACHE_DIR", str(CACHE_DIR / "embedding_model"))).expanduser()
)
# Thread ONNX per il calcolo degli embedding: il default di fastembed è
# conservativo e su CPU multi-core spreca core. Default adattivo
# (auto_thread_budget): fisici fino a 12 contro la saturazione di banda
# misurata oltre. Override con EMBED_THREADS (ha sempre precedenza).
DEFAULT_EMBED_THREADS = auto_thread_budget("embed")

# Batch size dell'embedding: quanti testi vanno al modello per volta. E' il
# picco di memoria della fase semantica (multilingual-e5-large tiene ~4,3 GB
# residenti, e il batch aggiunge il picco transient).
#
# ATTENZIONE: il batch finisce dentro `embed_id`, che e' la CHIAVE della cache
# content-addressed (`_embed_cache_key`). Per questo qui si usa solo la RAM
# TOTALE, mai quella disponibile: se oscillasse, la chiave cambierebbe a ogni
# run e la cache embedding verrebbe invalidata ogni volta. Lo stesso vale per
# un override manuale: cambiarlo invalida la cache (e va rifatto).
# Override con EMBED_BATCH.
DEFAULT_EMBED_BATCH = _env_int_positivo("EMBED_BATCH", {"basso": 16, "medio": 32}.get(_RAM_TIER, 64))

DEFAULT_SEMANTIC_WINDOW = _env_float_positivo("SEMANTIC_WINDOW", 4.0)  # secondi per blocco
DEFAULT_SEMANTIC_MIN_DURATION = _env_float_con_minimo("SEMANTIC_MIN_DURATION", 3.0, 0.0)  # durata minima slide
# Pavimento di leggibilità dell'anti-flicker: sotto questi secondi una slide
# a video è un lampo illeggibile. La soglia effettiva è max(fondo, 2x durata
# minima semantica), vedi timeline.anti_flicker_floor. Override con
# MIN_SEGMENT_SECONDS.
DEFAULT_MIN_SEGMENT_SECONDS = _env_float("MIN_SEGMENT_SECONDS", 8.0)
# L'unica soglia di qualità. Sulla scala grezza dei coseni la soglia sarebbe un
# presidio finto: misurata su dati reali, anche un testo senza senso dà 0.75
# contro una slide e il parlato reale non scende mai sotto 0.75, quindi una
# soglia a 0.10 non può mai scattare. (Il flag --semantic-min-sim e il relativo
# ramo di guardia sono stati rimossi: non esisteva una soglia grezza che
# discriminasse, e fingere di averne una era peggio che non averla.)
# Guard-rail sulla scala NORMALIZZATA (z-score per slide, la stessa usata dal
# posizionamento).
# Misurato su podcast reale (120 allineamenti plausibili per variante):
#   allineamento giusto        0.61-0.75
#   slide mescolate            0.30-0.43
#   ordine invertito           0.18
#   slide non correlate        0.07-0.09
#   slide quasi-duplicate      0.006
#   deck senza firma per slide 0.15  <- caso limite: non deve decidere il guard
# 0.45 = nessuna variante sbagliata accettata, nessun deck con contenuto
# per-slide rifiutato. Sotto questa soglia NON si scarta la timeline: si segnala
# (--strict-sync, riepilogo finale).
DEFAULT_SEMANTIC_MIN_Z = _env_float_con_minimo("SEMANTIC_MIN_Z", 0.45, 0.0)
# Temperatura della "competizione softmax" tra slide per blocco: più è bassa,
# più il posizionamento privilegia i picchi locali (evita che una slide-riepilogo
# con similarità uniforme catturi metà dell'audio).
# 0.15 = bilanciamento ottimale trovato con test A/B su podcast reale.
DEFAULT_SEMANTIC_TEMPERATURE = _env_float_con_minimo("SEMANTIC_TEMPERATURE", 0.15, 0.0, incluso=False)
# Copertura minima delle ancore 'slide N' come frazione delle transizioni
# (slide 2..N). Sotto soglia la timeline sarebbe stimata per contenuto, con
# durate inaffidabili e possibili micro-segmenti (run del 06/10: 4 ancore su 13
# transizioni, slide da 0.5s): meglio fermarsi e rigenerare l'audio. Ogni
# pagina DEVE essere annunciata, quindi il gate vale sempre quando l'audio
# dichiara un flusso (vedi main._anchor_coverage_ok).
# 0.5 = almeno meta' transizioni ancorate; 0 disattiva (procede sempre).
DEFAULT_MIN_ANCHOR_COVERAGE = _env_frazione("MIN_ANCHOR_COVERAGE", 0.5)

# Flusso ASSUNTO quando la trascrizione non annuncia le slide (nessun
# riferimento "slide N" ne' "blocco successivo"): la run prosegue lo
# stesso, le ancore restano zero e i confini delle slide li decide il
# contenuto del parlato. "slide-audio" perche' l'ancora "slide N" e' la
# piu' precisa e la piu' frequente nei materiali presentazione -> podcast;
# con zero ancore nel testo i due flussi estraggono comunque niente
# (vedi main._resolve_flow).
DEFAULT_FALLBACK_FLOW = "slide-audio"

# Lunghezza massima del ciclo che il rilevatore di testo inaffidabile
# (timeline.repetition_loops) considera "allucinazione del decoder". Nasceva sui
# cicli di 1-3 parole ("la c' la c'...", run del 13/10), ma il beam greedy
# ripete anche FRASI intere: nella run del 14/10 ha sostituito 15.8s di parlato
# con la stessa frase di 11 parole ripetuta 6 volte, cancellando l'annuncio
# "Passiamo alla slide 10" (16:56) che il beam accurato recupera intatto. Con il
# ciclo limitato a 3 parole quella zona non veniva ritrascritta, la slide 10
# restava l'unico confine stimato dal contenuto e finiva 40s in ritardo (il
# budget di 12 parole copre anche le frasi lunghe senza toccare la soglia delle
# ripetizioni: 6 ripetizioni identiche di 12 parole non sono parlato).
# Override con MAX_LOOP_CYCLE_WORDS.
DEFAULT_MAX_LOOP_CYCLE_WORDS = _env_int_positivo("MAX_LOOP_CYCLE_WORDS", 12)

# Di quanto si allunga la zona di coda quando l'annuncio dell'ultima slide è
# stato distrutto dal beam greedy e non c'è un'ancora a destra a delimitarlo.
# A destra c'è solo la fine dell'audio, quindi la zona si limita con la CADENZA
# degli annunci già trovati: l'annuncio successivo cade dopo la sezione
# precedente, che è lunga circa come le altre. Sul materiale del 14/10 la
# sezione finale è durata 157.9s contro una cadenza mediana di 111.0s (1.42x):
# con un fattore 1.0 la zona si sarebbe fermata a 1011s e avrebbe mancato
# l'annuncio delle 16:56 (1017.8s) di sette secondi, cioè il recupero sarebbe
# stato inutile proprio nel caso da cui nasce. 1.5x lo copre senza aprire
# tutta la coda. Override con TAIL_RECOVERY_RATIO.
DEFAULT_TAIL_RECOVERY_RATIO = _env_float("TAIL_RECOVERY_RATIO", 1.5)

# Quota massima di audio che le zone cieche possono coprire perché la
# ritrascrizione mirata abbia ancora senso. Le zone nascono dalle ancore che ci
# SONO: con poche ancore e lontane fra loro, "la zona" diventa quasi tutto
# l'audio, e allora non è più un recupero mirato — è la decodifica accurata
# fatta a pezzi, senza il confronto fra le due trascrizioni e pagando due volte
# (le zone, poi l'audio intero). Sopra questa quota, e SOLO quando la copertura
# resta insufficiente (quindi la decodifica accurata intera è comunque in
# arrivo), il recupero si salta e si lascia fare al passaggio intero: un giro
# solo. Con poche ancore vicine la quota non si raggiunge e il recupero resta
# quello di sempre. Override con RECOVERY_MAX_ZONE_SHARE (0 = disattiva il
# vincolo e ritrascrive sempre le zone).
#
# MISURATO sui materiali reali (run del 15/10: deck da 15 slide, 26m30s di
# audio, ancore vere a 2-8 e 10-15), rifacendo il conto delle zone su sottoinsiemi
# di quelle ancore: con le ancore tutte presenti le zone coprono il 14%
# dell'audio e il recupero mirato vale la pena; con ancore SPARSE (7, 4 o 3 su 14)
# coprono l'86-92%. Lì il "mirato" costerebbe quasi quanto la decodifica intera e
# in piu' perderebbe il confronto fra le due trascrizioni, che e' l'unica cosa che
# permette di tornare al testo veloce quando l'accurato peggiora le ancore. Per
# questo non esiste un gradino intermedio piu' economico: la scala e' quella che
# c'e' (zone mirate -> decodifica intera), e il numero sotto decide dove passa il
# confine. Suite: test_sync.TestRecuperoZoneCieche.
DEFAULT_RECOVERY_MAX_ZONE_SHARE = _env_float("RECOVERY_MAX_ZONE_SHARE", 0.5)

# --- Parametri tecnici (sovrascrivibili da .env) ---
DEFAULT_TRANSCRIPT_WINDOW = 3.0  # secondi per raggruppamento parole
DEFAULT_MIN_WORD_LENGTH = 2  # ignora parole più corte
DEFAULT_VIDEO_FPS = _env_int_positivo("VIDEO_FPS", 5)  # fps > 1 evita che l'ultimo frame tagli l'audio finale
def _env_float_non_negativo(nome: str, default: float) -> float:
    """Float dall'ambiente con clamp a 0 (i negativi tagliavano l'audio)."""
    valore = _env_float(nome, default)
    if valore < 0.0:
        log.warning("   %s non puo' essere negativo (%s): uso 0.", nome, valore)
        return 0.0
    return valore


# Un buffer NEGATivo veniva sommato all'ultima slide e passato come `-t` a
# ffmpeg: il video finiva PRIMA dell'audio e tagliava le ultime parole.
# secondi extra sul video per proteggere l'audio finale
DEFAULT_VIDEO_BUFFER_SEC = _env_float_non_negativo("VIDEO_BUFFER_SEC", 3.0)
# Risoluzione massima video (larghezza, altezza) — sovrascrivibile con VIDEO_RES="WxH"
def _video_res_da_env(valore: str) -> tuple[int, int]:
    """Analizza VIDEO_RES='LARGHEZZAxALTEZZA' con due numeri interi positivi.

    Prima `split('x')[:2]` buttava via le parti in eccesso: '1280x720x99'
    passava in silenzio e '1280x0' produceva un video invalido. Il messaggio
    dice il formato atteso e un esempio, cosi' l'utente sa cosa correggere.
    """
    default = (1920, 1080)
    if not valore:
        return default
    parti = valore.strip().lower().split("x")
    # `str.isdigit()` e' true anche per cifre non-ASCII ("²", cifre arabe ecc.),
    # ma `int()` le rifiuta: con VIDEO_RES=1280x² il modulo moriva all'IMPORT,
    # quindi non partivano nemmeno --version e --help. Si richiedono cifre
    # ASCII e si converte con guardia, come per ogni altro valore del .env.
    if len(parti) == 2 and all(re.fullmatch(r"[0-9]+", parte) for parte in parti):
        # `int()` su stringa enorme solleva ValueError (Python 3.11+): VIDEO_RES
        # estremo non deve uccidere l'IMPORT di config (resterebbe nemmeno --help).
        try:
            larghezza, altezza = int(parti[0]), int(parti[1])
        except ValueError:
            larghezza, altezza = 0, 0
        if larghezza > 0 and altezza > 0:
            return (larghezza, altezza)
    log.warning(
        "   VIDEO_RES non valido ('%s'): atteso il formato LARGHEZZAxALTEZZA con due "
        "numeri interi positivi (es. VIDEO_RES=1280x720); uso default 1920x1080.",
        valore,
    )
    return default


DEFAULT_VIDEO_RES = _video_res_da_env(os.environ.get("VIDEO_RES", ""))
# Thread di encoding del video. Default adattivo (auto_thread_budget):
# fisici fino a 12; su CPU con piu' core il tetto evita la saturazione di
# banda misurata oltre. Override con VIDEO_THREADS (ha sempre precedenza).
DEFAULT_VIDEO_THREADS = auto_thread_budget("video")
# Motore di rendering video: 'ffmpeg' (concat demuxer, encoding diretto, veloce)
# o 'moviepy' (percorso legacy, richiesto per --transitions > 0).
_VIDEO_ENGINE_ENV = os.environ.get("VIDEO_ENGINE", "").strip().lower()
if _VIDEO_ENGINE_ENV in {"ffmpeg", "moviepy"}:
    DEFAULT_VIDEO_ENGINE = _VIDEO_ENGINE_ENV
else:
    if _VIDEO_ENGINE_ENV:
        log.warning("   VIDEO_ENGINE non valido ('%s'), uso 'ffmpeg'.", _VIDEO_ENGINE_ENV)
    DEFAULT_VIDEO_ENGINE = "ffmpeg"
DEFAULT_OCR_DPI = _env_int_positivo("OCR_DPI", 300)


def _normalizza_ocr_lang(valore: str) -> str:
    """Codici Tesseract minuscoli, senza spazi: 'ITA + eng' -> 'ita+eng'.

    Il preflight di `ocr.py` confronta con i codici minuscoli restituiti da
    Tesseract: con 'ITA' la lingua veniva dichiarata mancante e l'OCR girava
    senza lingua, mentre `get_stopwords('ITA')` tornava vuoto.
    """
    v = "".join(str(valore).strip().lower().split())
    if not v:
        return "ita"
    codici = [p for p in v.split("+") if p]
    if not codici:
        # `v` non vuoto ma tutte le componenti vuote ("+", "++", " + + "):
        # `"+".join([])` == "" produrrebbe lingua vuota.
        return "ita"
    # I traineddata ufficiali includono `chi_sim_vert`/`chi_tra_vert` (12
    # caratteri): il vecchio limite a 10 li trasformava in 'ita'.
    if any(not re.fullmatch(r"[a-z_]{2,16}", p) for p in codici):
        log.warning("   OCR_LANG non valido ('%s'), uso 'ita'.", valore)
        return "ita"
    return "+".join(codici)


DEFAULT_OCR_LANG = _normalizza_ocr_lang(os.environ.get("OCR_LANG", "ita"))
DEFAULT_OCR_WORKERS = auto_thread_budget("ocr")
DEFAULT_TRANSITION_DURATION = 0.0  # secondi (0 = nessuna transizione)
DEFAULT_TRANSCRIBER = os.environ.get("TRANSCRIBER", "auto")  # 'auto'/'openvino'/'whisper'
# Alias noti di faster-whisper, usati quando il pacchetto non e' ancora
# installato (primo avvio) e la mappa `_MODELS` non esiste.
_WHISPER_MODEL_ALIAS = frozenset(
    {
        "tiny.en", "base.en", "small.en", "medium.en", "large.en",
        "distil-large-v2", "distil-large-v3", "distil-medium.en", "distil-small.en",
    }
)


def _normalizza_whisper_model(valore: str) -> str:
    """Canonicalizza le taglie note, lascia intatti repo e percorsi espliciti.

    `choices` accetta anche le chiavi di `faster_whisper.utils._MODELS`
    (`small.en`, `distil-large-v3`, ...) e i repo/path con maiuscole: solo le
    prime vanno in minuscolo, altrimenti il modello cercato non esiste.
    """
    v = valore.strip()
    if "/" in v or "\\" in v:
        return v
    base = v.lower()
    if base in (
        "tiny", "base", "small", "medium", "large", "large-v1", "large-v2",
        "large-v3", "large-v3-turbo", "turbo",
    ):
        return base
    try:
        from faster_whisper.utils import _MODELS

        if base in _MODELS:
            return base
    except Exception:
        # PC senza faster-whisper (il caso del bootstrap): la mappa manca, ma
        # questi alias sono noti e altrimenti `--whisper-model small.en`
        # verrebbe rifiutato da choices pur essendo un modello valido.
        if base in _WHISPER_MODEL_ALIAS:
            return base
        return v
    return v


DEFAULT_WHISPER_MODEL = _normalizza_whisper_model(os.environ.get("WHISPER_MODEL", "small"))

def _env_device(
    nome: str, validi: tuple[str, ...], default: str, normalizza: Callable[[str], str]
) -> str:
    """Device dal .env con validazione: un refuso non deve uccidere --version.

    La CLI conserva `type=` e rifiuta il valore con exit 2; il .env, che non
    passa da argparse, deve invece avvisare e ripiegare come ogni altro
    parametro (VIDEO_ENCODER, VIDEO_RES, ...).
    """
    valore = os.environ.get(nome, default).strip()
    normalizzato = normalizza(valore)
    if normalizzato in validi:
        return normalizzato
    log.warning(
        "   %s='%s' non valido (ammessi %s): uso %s.",
        nome,
        valore,
        ", ".join(validi),
        default,
    )
    # main.py considera "esplicita" la semplice PRESENZA della variabile:
    # lasciarla impeditrebbe l'auto-selezione della GPU anche dopo il ripiego.
    os.environ.pop(nome, None)
    return default


DEFAULT_WHISPER_DEVICE = _env_device("WHISPER_DEVICE", ("cpu", "cuda"), "cpu", str.lower)
_COMPUTE_TYPES = frozenset(
    {
        "auto", "default", "int8", "int8_float16", "int8_float32", "int8_bfloat16",
        "float16", "float32", "bfloat16",
    }
)


def _normalizza_compute_type(valore: str) -> str:
    """Valida il compute type prima del download del modello.

    Senza questo un refuso (`int88`) passava `parse_args` con exit 0 e
    esplodeva dentro CTranslate2 solo dopo OCR, download e caricamento.
    """
    v = str(valore).strip().lower()
    if v in _COMPUTE_TYPES:
        return v
    log.warning("   WHISPER_COMPUTE_TYPE non valido ('%s'), uso 'int8'.", valore)
    return "int8"


def _compute_type_cli(valore: str) -> str:
    if str(valore).strip().lower() not in _COMPUTE_TYPES:
        raise argparse.ArgumentTypeError(
            f"compute type non valido: {valore!r} (ammessi: {', '.join(sorted(_COMPUTE_TYPES))})"
        )
    return _normalizza_compute_type(valore)


DEFAULT_WHISPER_COMPUTE_TYPE = _normalizza_compute_type(
    os.environ.get("WHISPER_COMPUTE_TYPE", "int8")
)  # int8 (cpu) / float16 (cuda)
# Thread per faster-whisper. Default adattivo (auto_thread_budget): i core
# fisici sono lo sweet spot (misure: 8 su Snapdragon X Elite ~27% meglio di 4,
# 14 meglio su i7-12700H desktop). Override con WHISPER_THREADS (precedenza).
DEFAULT_WHISPER_THREADS = auto_thread_budget("whisper")

# Beam size faster-whisper. 1 (greedy) = default MISURATO.
#
# Misura su podcast reale (1058s di audio, faster-whisper small int8):
#   beam 5 sequenziale   91.5s su uno slice di 240s  (RTF 0.381)
#   beam 1 sequenziale   74.6s                       (RTF 0.311)
#   beam 1 + batch 8     40.1s                       (RTF 0.167)  <- default
#   beam 1 + batch 8 + 12 thread: 44.2s (PEGGIO: 8 thread e' il sweet spot)
#
# Precisione della sincronizzazione sull'audio INTERO, 10 ancore 'slide N':
#   beam 5 -> beam 1: delta medio 0.050s, delta MASSIMO 0.150s, nessuna ancora
#   persa o aggiunta. Il drift e' 20x sotto la durata minima di una slide
#   (DEFAULT_SEMANTIC_MIN_DURATION = 3s), quindi non sposta alcun confine.
# Override con WHISPER_BEAM (5 = massima accuratezza del testo).
DEFAULT_WHISPER_BEAM = _env_int_positivo("WHISPER_BEAM", 1)
# Decoding a batch (BatchedInferencePipeline di faster-whisper): stesso modello,
# stessi pesi, stessa decodifica -> nessuna perdita di qualita', solo throughput.
# 8 = batch ottimale misurato (16 non migliora, 40.1s vs 40.1s).
# 0 o 1 = decodifica sequenziale (fallback automatico se la classe manca).
# Override con WHISPER_BATCH.
#
# Sotto i ~6 GB di RAM il batch scende a 4: il batch e' memoria di picco,
# e su un portatile da 4-8 GB conviene sprecare un po' di velocita' per
# non rischiare l'OutOfMemory, che uccide la run.
DEFAULT_WHISPER_BATCH = _env_int_non_negativo(
    "WHISPER_BATCH", 4 if _RAM_TIER == "basso" else 8
)
# Beam size della decodifica ACCURATA: usato quando la timeline NON è vincolata
# dalle ancore 'slide N', cioè quando il testo è l'unico segnale di
# sincronizzazione (nessuna ancora, o quasi nessuna slide annunciata).
# Override con WHISPER_BEAM_ACCURATE.
DEFAULT_WHISPER_BEAM_ACCURATE = _env_int_positivo("WHISPER_BEAM_ACCURATE", 5)
# Scelta automatica del beam (vedi pipeline_beam._needs_accurate_beam). La decisione non
# può essere presa prima di trascrivere: le ancore si conoscono solo dal testo.
# Quindi si trascrive veloce (greedy) e, SOLO se le ancore vincolano meno di
# questa frazione delle slide, la trascrizione viene rifatta con la decodifica
# accurata: lì i confini sono stimati dal contenuto e la qualità del testo conta.
#   slide vincolate / (slide totali - 1) < AUTO_BEAM_PINNED_RATIO -> rifà
# Override con AUTO_BEAM_PINNED_RATIO (1.1 = forza sempre il percorso accurato).
AUTO_BEAM_PINNED_RATIO = _env_float("AUTO_BEAM_PINNED_RATIO", 0.5)
# Attiva la scelta automatica (disattivabile con --no-auto-beam o AUTO_BEAM=0).
DEFAULT_AUTO_BEAM = os.environ.get("AUTO_BEAM", "1") == "1"
# Quanto deve vincere la decodifica ACCURATA (in `avg_z`) per essere preferita
# alla veloce quando le due trascrizioni vengono confrontate. 0.0 = basta non
# perdere: a parità resta l'accurata, ma se la veloce ha il segnale migliore si
# usa quella e non si pagano minuti di trascrizione per nulla.
#
# ⚠️ RISOLUZIONE MISURATA DEL PUNTEGGIO (probe su podcast reale, 261 blocchi):
# confrontando ~18 timeline candidate (giusta, spostate di 4s, invertite,
# mescolate, casuali) con la verità nota, il punteggio ordinato per accuratezza:
#   - differenze GRANDI = separazione netta: ordine invertito 0.05 contro 0.68
#     della timeline corretta (accuracy 0.00 contro 0.97);
#   - differenze PICCOLE = non distinguibili: spostando un confine di 8-20s il
#     punteggio può SALIRE (0.530) mentre l'accuratezza scende (0.97 -> 0.84),
#     perché il picco di somiglianza sta oltre il confine reale (lo speaker
#     anticipa l'argomento). Sotto ~0.05-0.10 il punteggio non dice chi è
#     meglio: concordanza con la verità 79.7%, Spearman +0.743.
# Quindi: 0.0 = "la misura decide sempre", anche su scarti che non distingue.
# Con 0.05 (consigliato) o 0.10 la veloce subentra solo quando il vantaggio è
# fuori dalla banda di rumore.
# Override con AUTO_BEAM_AB_MARGIN.
AUTO_BEAM_AB_MARGIN = _env_float("AUTO_BEAM_AB_MARGIN", 0.0)
# Il punteggio di somiglianza è un PROXY: due segnali espliciti lo battono sempre
# (vedi pipeline_beam._use_accurate_transcript).
#
# 1. ANCORE. Se la decodifica accurata perde un'ancora che la veloce aveva, la
#    veloce vince a prescindere dal punteggio: le ancore sono riferimenti
#    espliciti nel parlato, il punteggio è una stima. Caso reale misurato: beam 5
#    ha saltato 10,4s di parlato (345,9s -> 356,3s) contenenti l'annuncio
#    "passiamo slide 2", passando da 2 ancore a 1 e facendo partire un remap
#    della numerazione (slide 1 -> 8) che ha compresso 7 slide in 81s.
# 2. CONFONDIBILITÀ. Se il deck ha slide quasi-duplicate oltre questa soglia, la
#    misura di allineamento è rumore: il punteggio non vota e resta la scelta
#    prudente (accurata). Stessa soglia di semantic_sync.weak_signal.
#    Override con AUTO_BEAM_CONFUSABILITY_MAX (1.1 = ignora sempre la
#    confondibilità).
AUTO_BEAM_CONFUSABILITY_MAX = _env_float("AUTO_BEAM_CONFUSABILITY_MAX", 0.5)
# Motore OpenVINO GenAI (più veloce su iGPU Intel). Modello IR pre-convertito,
# scaricabile da HuggingFace: OpenVINO/whisper-small-fp16-ov
DEFAULT_OPENVINO_MODEL_DIR = str(
    Path(os.environ.get("OPENVINO_MODEL_DIR", str(CACHE_DIR / "whisper_openvino_small"))).expanduser()
)
DEFAULT_OPENVINO_DEVICE = _env_device("OPENVINO_DEVICE", ("GPU", "CPU"), "GPU", str.upper)
DEFAULT_OPENVINO_MODEL_ID = os.environ.get("OPENVINO_MODEL_ID", "OpenVINO/whisper-small-fp16-ov")

# =====================================================================
# REVISIONI DEI MODELLI (fissate)
# =====================================================================
# Senza `revision=`, huggingface_hub scarica il "main" di oggi. Se chi
# mantiene il modello pubblica una versione nuova, un PC che si prepara fra
# un anno scarica pesi DIVERSI da quelli su cui e' stata misurata la
# baseline (similarita' 0.791) - e non lo segnala, perche' il download va a
# buon fine. E' il rischio piu' insidioso: gli altri falliscono con un
# errore, questo no.
#
# I commit sono il campo `sha` restituito dall'API di HuggingFace, letto il
# 12/10/2026. Un hash sbagliato qui non e' un dettaglio: fa fallire il
# download con un 404, e il PC non si prepara piu'. Percio' sono verificati,
# non ricordati.
#
# Se una revisione sparisce, il download fallisce DICHIARATAMENTE: si
# preferisce un errore chiaro a una sincronizzazione diversa da quella
# attesa.
#
# Un modello non elencato qui (per es. un taglio non standard) viene
# scaricato senza fissare: continua a funzionare, ma senza la garanzia di
# riproducibilita'.
WHISPER_REVISIONI: dict[str, str] = {
    "tiny": "d90ca5fe260221311c53c58e660288d3deb8d356",
    "base": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    "small": "536b0662742c02347bc0e980a01041f333bce120",
    "medium": "08e178d48790749d25932bbc082711ddcfdfbc4f",
    "large-v3": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
}

OPENVINO_MODEL_REVISIONI: dict[str, str] = {
    "OpenVINO/whisper-small-fp16-ov": "2410d022171ca8a97343182f88eec8807a324db9",
    "OpenVINO/whisper-tiny-fp16-ov": "44662d68573bd732e50fc295d1c1ec47e77f67df",
    "OpenVINO/whisper-base-fp16-ov": "84fbe975a79a8c996fd32c036558f29e2db6670f",
}

# =====================================================================
# STOPWORDS ITALIANE
# =====================================================================
# `--lang eng` e' documentato nell'help: senza stopwords la trascrizione
# compatta conservava "the/is/and" e peggiorava il matching semantico.
STOPWORDS_ENG = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "but", "by",
        "for", "from", "has", "have", "he", "in", "is", "it", "its", "of",
        "on", "or", "she", "that", "the", "their", "there", "they", "this",
        "to", "was", "we", "were", "will", "with", "you",
    }
)

STOPWORDS_ITA = frozenset(
    [
        "il",
        "lo",
        "la",
        "i",
        "gli",
        "le",
        "di",
        "a",
        "da",
        "in",
        "con",
        "su",
        "per",
        "tra",
        "fra",
        "un",
        "una",
        "uno",
        "del",
        "dello",
        "della",
        "dei",
        "degli",
        "delle",
        "al",
        "allo",
        "alla",
        "ai",
        "agli",
        "alle",
        "dal",
        "dallo",
        "dalla",
        "dai",
        "dagli",
        "dalle",
        "nel",
        "nello",
        "nella",
        "nei",
        "negli",
        "nelle",
        "sul",
        "sullo",
        "sulla",
        "sui",
        "sugli",
        "sulle",
        "che",
        "non",
        "ci",
        "ne",
        "si",
        "mi",
        "ti",
        "vi",
        "ma",
        "ed",
        "anche",
    ]
)

# Parole di TRANSIZIONE che NON vanno MAI filtrate — segnalano cambi di slide
TRANSITION_WORDS_ITA = frozenset(
    [
        "passiamo",
        "vediamo",
        "guardiamo",
        "guardate",
        "osserviamo",
        "slide",
        "diapositiva",
        "prossima",
        "successiva",
        "precedente",
        "andiamo",
        "parliamo",
        "ecco",
        "eccoci",
        "quindi",
        "dunque",
        "allora",
        "ora",
        "adesso",
        "invece",
        "prima",
        "dopo",
        "infine",
        "iniziamo",
        "concludiamo",
        "conclusione",
        "passo",
        "passa",
        "affrontiamo",
        "occupiamoci",
        "dedichiamoci",
        "concentriamoci",
        "torniamo",
        "riprendiamo",
        "introduciamo",
        "presentiamo",
        "mostriamo",
        "illustriamo",
        "spieghiamo",
        "approfondiamo",
        # Per flusso "audio dibattito → slide": segnale "Passiamo al blocco successivo"
        "blocco",
        "successivo",
    ]
)


def get_stopwords(lang: str = "ita") -> frozenset:
    """Restituisce le stopwords per la lingua, escludendo le parole di transizione.

    `--lang` puo' essere una combinazione Tesseract ("ita+eng"): le stopwords
    si scelgono dalla prima lingua, altrimenti la trascrizione compatta si
    riempiva di "il/che/per" e il matching semantico peggiorava.
    """
    # Unire TUTTE le componenti: con `ita+eng` servono entrambe le liste.
    parole: set[str] = set()
    for parte in str(lang).split("+"):
        codice = parte.strip().lower()
        if codice in ("ita", "it"):
            parole.update(STOPWORDS_ITA - TRANSITION_WORDS_ITA)
        elif codice in ("eng", "en"):
            parole.update(STOPWORDS_ENG)
    return frozenset(parole)


class _WhisperModelChoices:
    """Valori ammessi da --whisper-model, oltre alle taglie standard.

    faster-whisper accetta anche repo HuggingFace e percorsi locali: una
    `choices` fissa di soli cinque nomi rifiuterebbe modelli che il codice sa
    usare (`large-v3`, `turbo`, repo custom). Il controllo resta utile per
    bloccare i refusi (`smal`) che fallirebbero solo al download.
    """

    TAGLIE = (
        "tiny",
        "base",
        "small",
        "medium",
        "large",
        "large-v1",
        "large-v2",
        "large-v3",
        "large-v3-turbo",
        "turbo",
    )

    def __contains__(self, valore: object) -> bool:
        if not isinstance(valore, str):
            return False
        nome = valore.strip().lower()
        if not nome:
            return False
        if nome in self.TAGLIE:
            return True
        # repo HuggingFace ('org/modello') o percorso locale ('C:\modelli\mio')
        if "/" in nome or "\\" in nome:
            return True
        # La mappa di faster-whisper e' autorevole: se cambia, questa choices
        # segue senza dover aggiornare una lista duplicata qui.
        try:
            from faster_whisper.utils import _MODELS

            return nome in _MODELS
        except Exception:  # dipendenza opzionale o mappa non disponibile
            return nome in _WHISPER_MODEL_ALIAS

    def __iter__(self) -> Iterator[str]:
        return iter(self.TAGLIE)


def _device_cli(
    nome: str, validi: tuple[str, ...], normalizza: Callable[[str], str]
) -> Callable[[str], str]:
    """Type di argparse per i flag di device (CLI e .env, stessa validazione).

    L'help promette 'cpu'/'cuda' e 'GPU'/'CPU', ma i due flag non avevano
    `choices`: un refuso come `--whisper-device CUDA` o `gpu` arrivava fino a
    CTranslate2/OpenVINO e moriva con un traceback grezzo dopo OCR e download
    dei modelli. Qui il rifiuto e' immediato (exit 2) e nomina il flag. La
    normalizzazione rende innocui i valori scritti in maiuscole/minuscole
    diverse nel .env, che argparse valida come se fossero default stringa.
    """

    def converti(valore: str) -> str:
        normalizzato = normalizza(valore.strip())
        if normalizzato not in validi:
            raise argparse.ArgumentTypeError(
                f"{nome} vuole uno di {', '.join(validi)}, ricevuto {valore!r}"
            )
        return normalizzato

    return converti


def _intero_cli(nome: str, minimo: int) -> Callable[[str], int]:
    """Type di argparse per flag interi con un minimo, con errore azionabile.

    I flag numerici senza range accettavano 0 e negativi: il traceback
    arrivava dopo il bootstrap, lontano dal flag che l'aveva provocato.
    Qui il rifiuto e' immediato (exit 2 di argparse) e nomina il flag.
    """

    def converti(valore: str) -> int:
        # `int()` nudo accetta `1_000`, `+N`, spazi, cifre Unicode; qui
        # servono interi ASCII puliti.
        if not re.fullmatch(r"[+-]?[0-9]+", valore.strip()):
            raise argparse.ArgumentTypeError(
                f"{nome} vuole un intero (es. {nome}={minimo}), ricevuto {valore!r}"
            ) from None
        # `int()` su stringa enorme solleva ValueError (Python 3.11+): convertirlo
        # in ArgumentTypeError per un errore CLI azionabile col nome del flag.
        try:
            numero = int(valore)
        except ValueError:
            raise argparse.ArgumentTypeError(
                f"{nome} vuole un intero (es. {nome}={minimo}), ricevuto {valore!r}"
            ) from None
        if numero < minimo:
            raise argparse.ArgumentTypeError(f"{nome} deve essere un intero >= {minimo}, ricevuto {valore!r}")
        return numero

    return converti


def _float_cli(nome: str, minimo: float = 0.0, incluso: bool = True) -> Callable[[str], float]:
    """Come `_intero_cli`, per i flag float (0 ammesso di default).

    `incluso=False` vieta anche il minimo: serve a --semantic-window, dove
    zero e negativi facevano girare build_windows all'infinito.
    """
    esempio = str(minimo) if incluso else "1"

    def converti(valore: str) -> float:
        # `float()` nudo accetta `1_0`, `0_1` ecc.; servono cifre ASCII.
        if not re.fullmatch(
            r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", valore.strip()
        ):
            raise argparse.ArgumentTypeError(
                f"{nome} vuole un numero (es. {nome}={esempio}), ricevuto {valore!r}"
            ) from None
        numero = float(valore)
        # `float("inf")` passava ogni confronto >= e arrivava a build_windows
        # o al rendering come durata infinita: i numeri non finiti si
        # rifiutano qui, dove l'errore nomina il flag.
        valido = math.isfinite(numero) and (numero >= minimo if incluso else numero > minimo)
        if not valido:
            operatore = ">=" if incluso else ">"
            raise argparse.ArgumentTypeError(f"{nome} deve essere {operatore} {minimo}, ricevuto {valore!r}")
        return numero

    return converti


def _frazione_anchor_coverage(valore: str) -> float:
    """Type di argparse per --min-anchor-coverage: frazione in [0, 1]."""
    if not re.fullmatch(
        r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", valore.strip()
    ):
        raise argparse.ArgumentTypeError(
            f"--min-anchor-coverage vuole un numero tra 0 e 1 (es. 0.8 = 80 per cento "
            f"di ancore), ricevuto {valore!r}"
        ) from None
    frazione = float(valore)
    if not 0.0 <= frazione <= 1.0:
        raise argparse.ArgumentTypeError(
            f"--min-anchor-coverage deve stare tra 0 e 1 (0 = disattivato, "
            f"1 = tutte le ancore), ricevuto {valore!r}"
        )
    return frazione


# =====================================================================
# ARGPARSE
# =====================================================================
def build_parser() -> argparse.ArgumentParser:
    """Costruisce il parser degli argomenti.

    Separato da ``parse_args`` per una ragione precisa: argparse formats
    le stringhe `help` con `help_text % params`, quindi un `%` letterale
    dentro una help fa esplodere `--help` con `ValueError: incomplete
    format` — un errore che si vede SOLO lanciando `--help`, mai usando
    l'argomento. Con il parser isolato, un test puo' chiamare
    `format_help()` e intercettare subito il problema.
    """
    parser = argparse.ArgumentParser(
        description="Sincronizza PDF + audio in un video con timeline generata "
        "da embeddings semantici (offline).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Esempi:
  python main.py --pdf pres.pdf --audio podcast.m4a
  python main.py --pdf pres.pdf --audio podcast.m4a --dry-run --debug
  python main.py --pdf pres.pdf --audio podcast.m4a --transitions 0.5 --lang eng
  python main.py --pdf pres.pdf --audio podcast.m4a --preview
        """,
    )

    # File I/O
    parser.add_argument(
        "--pdf", default=DEFAULT_PDF, help=f"Percorso presentazione PDF, PPT o PPTX (default: {DEFAULT_PDF})"
    )
    parser.add_argument(
        "--audio",
        default=None,
        help="Percorso file audio (default: cerca .mp3/.m4a/.wav/.aac/.ogg/.flac)",
    )
    parser.add_argument(
        "--output", default=DEFAULT_OUTPUT_VIDEO, help=f"Percorso video output (default: {DEFAULT_OUTPUT_VIDEO})"
    )
    parser.add_argument(
        "--slides-dir", default=DEFAULT_SLIDES_DIR, help=f"Directory temporanea slide (default: {DEFAULT_SLIDES_DIR})"
    )
    parser.add_argument(
        "--lezione",
        default="",
        metavar="NOME",
        help="Raccoglie la lezione in lezioni/NOME: input copiati nella cartella, "
        "video, riepilogo, sottotitoli, capitoli, slide e cache restano li' dentro. "
        "Senza --pdf/--audio/--output espliciti usa quella cartella; i modelli ML "
        "restano nella cache condivisa del progetto.",
    )
    parser.add_argument(
        "--aggiorna-input",
        dest="aggiorna_input",
        action="store_true",
        help="Con --lezione, se il PDF o l'audio del progetto sono diversi dalla "
        "copia nella lezione, aggiorna quella copia invece di usare la vecchia "
        "e avvisare. Senza questo flag la copia della lezione resta com'e'.",
    )
    parser.add_argument(
        "--elenca-lezioni",
        dest="elenca_lezioni",
        action="store_true",
        help="Elenca le lezioni in lezioni/ con video, riepilogo e report, poi esce "
        "senza avviare la pipeline.",
    )
    parser.add_argument(
        "--indice-lezioni",
        dest="indice_lezioni",
        action="store_true",
        help="Rigenera lezioni/index.html dallo stato attuale delle cartelle e esce "
        "senza avviare la pipeline (utile dopo aver sistemato i file a mano).",
    )
    parser.add_argument(
        "--pulisci-backup",
        dest="pulisci_backup",
        action="store_true",
        help="Rimuove i video (precedente) lasciati dalle run precedenti, poi esce.",
    )
    parser.add_argument(
        "--tutte-le-lezioni",
        dest="tutte_le_lezioni",
        action="store_true",
        help="Esegue la pipeline su tutte le cartelle di lezioni/ una dopo l'altra: "
        "una lezione che fallisce non ferma le altre; alla fine stampa una tabella "
        "con esito, tempo e motivo.",
    )
    parser.add_argument(
        "--ripresa",
        "--resume",
        dest="ripresa_lezioni",
        action="store_true",
        help="Con --tutte-le-lezioni, salta le lezioni già pronte (video e riepilogo "
        "di una run riuscita) e lancia solo le altre. Non riguarda la trascrizione "
        "interrotta: per quella esiste --no-ripresa.",
    )

    # Transcriber (faster-whisper, unico motore)
    def normalizza_modello(valore: str) -> str:
        # `choices` accetta `"SMALL"` perche' il confronto e' case-insensitive,
        # ma il valore arrivava inalterato a faster-whisper (che ha solo chiavi
        # minuscole): la taglia standard diventava un percorso locale inesistente.
        return _normalizza_whisper_model(valore)

    parser.add_argument(
        "--whisper-model",
        type=normalizza_modello,
        default=DEFAULT_WHISPER_MODEL,
        choices=_WhisperModelChoices(),
        help="Dimensione modello faster-whisper (tiny/base/small/medium/large, "
        "oppure large-v3/turbo, un repo HuggingFace o un percorso locale). "
        f"tiny/base = più veloce, medium/large = più preciso (default: {DEFAULT_WHISPER_MODEL})",
    )
    parser.add_argument(
        "--transcriber",
        default=DEFAULT_TRANSCRIBER,
        choices=["auto", "openvino", "whisper"],
        help="Motore di trascrizione. 'auto' (default): usa OpenVINO GenAI "
        "se il modello IR è presente, altrimenti faster-whisper. "
        "'openvino': solo OpenVINO (errore se manca). 'whisper': solo "
        "faster-whisper. OpenVINO è ~1.5x più veloce sulla iGPU Intel.",
    )
    parser.add_argument(
        "--openvino-model-dir",
        default=DEFAULT_OPENVINO_MODEL_DIR,
        help=f"Directory del modello Whisper OpenVINO IR (default: {DEFAULT_OPENVINO_MODEL_DIR})",
    )
    parser.add_argument(
        "--openvino-device",
        type=_device_cli("--openvino-device", ("GPU", "CPU"), str.upper),
        default=DEFAULT_OPENVINO_DEVICE,
        help=f"Device OpenVINO: 'GPU' (iGPU Intel, default) o 'CPU' (default: {DEFAULT_OPENVINO_DEVICE})",
    )
    parser.add_argument(
        "--whisper-device",
        type=_device_cli("--whisper-device", ("cpu", "cuda"), str.lower),
        default=DEFAULT_WHISPER_DEVICE,
        help=f"Device faster-whisper: 'cpu' o 'cuda' (default: {DEFAULT_WHISPER_DEVICE})",
    )
    parser.add_argument(
        "--whisper-compute-type",
        type=_compute_type_cli,
        default=DEFAULT_WHISPER_COMPUTE_TYPE,
        help=f"Compute type faster-whisper (default: {DEFAULT_WHISPER_COMPUTE_TYPE})",
    )
    parser.add_argument(
        "--whisper-beam",
        type=_intero_cli("--whisper-beam", 1),
        default=DEFAULT_WHISPER_BEAM,
        help=f"Beam size faster-whisper (default: {DEFAULT_WHISPER_BEAM}). "
        f"1 = più veloce (misurato: ancore 'slide N' entro 0.15s da beam 5), "
        f"5 = massima accuratezza del testo. Con 1 (default) la pipeline sceglie "
        f"DA SOLA: se le slide sono vincolate dalle ancore 'slide N' tiene la "
        f"decodifica veloce, altrimenti rifà la trascrizione a beam "
        f"{DEFAULT_WHISPER_BEAM_ACCURATE} (il testo è l'unico segnale di "
        f"sincronizzazione). Un valore >= 2 disattiva la scelta automatica",
    )
    parser.add_argument(
        "--no-auto-beam",
        action="store_false",
        dest="auto_beam",
        default=DEFAULT_AUTO_BEAM,
        help="Disattiva la scelta automatica del beam: usa esattamente "
        "--whisper-beam, senza mai rifare la trascrizione per accuratezza",
    )
    parser.add_argument(
        "--whisper-batch",
        # 0 e' documentato come "sequenziale": resta valido.
        type=_intero_cli("--whisper-batch", 0),
        default=DEFAULT_WHISPER_BATCH,
        help=f"Batch size del decoding faster-whisper (default: {DEFAULT_WHISPER_BATCH}). "
        f"Stesso modello e stessa decodifica, solo più throughput; 0 = sequenziale. "
        f"Se il decoder a batch non è disponibile la trascrizione ripiega da sola "
        f"sul percorso sequenziale",
    )
    parser.add_argument(
        "--no-auto-setup",
        action="store_true",
        help="Disabilita il rilevamento automatico hardware al primo avvio",
    )
    parser.add_argument(
        "--force-setup",
        action="store_true",
        help="Rifai il rilevamento hardware anche se già configurato",
    )
    parser.add_argument(
        "--no-update-check",
        action="store_true",
        help="Disabilita il controllo aggiornamenti pacchetti all'avvio",
    )
    parser.add_argument(
        "--fallback-senza-grafica",
        action="store_true",
        help="Converte il PPTX ricostruendo le slide dal solo testo (niente layout, "
        "colori o sfondi), anche se nessun convertitore e' installato. Di default il "
        "programma si ferma: la sincronizzazione peggiorerebbe senza che nessuno lo "
        "veda.",
    )
    parser.add_argument(
        "--no-update",
        action="store_true",
        help="Controlla gli aggiornamenti ma non chiede di installarli (solo notifica)",
    )
    parser.add_argument(
        "--ignora-spazio",
        action="store_true",
        help="Non fermarti quando lo spazio disco non basta per i modelli: avvisa e "
        "prosegue. Di default il download non parte, perche' a meta' lascia il PC "
        "con una cache corrotta.",
    )
    parser.add_argument(
        "--frozen-report",
        action="store_true",
        help="Diagnostica i pacchetti che non si aggiornano: chi li vincola e fin dove si "
        "arriverebbe sciogliendo i vincoli, uno alla volta. Legge PyPI, non installa "
        "nulla e non chiede conferme: stampa il referto ed esce",
    )
    parser.add_argument(
        "--no-confirm",
        action="store_true",
        help="Non chiedere conferma prima della sincronizzazione stimata "
        "(procede automaticamente anche con slide non annunciate)",
    )
    parser.add_argument(
        "--apri-report",
        dest="apri_report",
        action="store_true",
        help="A fine run apri riepilogo.html nel browser (la pagina accanto al video). "
        "Un errore nell'apertura non cambia l'esito della run",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Stampa la versione del programma (da VERSIONE.txt nello ZIP, "
        "altrimenti dal git locale) ed esce senza fare nulla",
    )
    parser.add_argument(
        "--require-full-anchors",
        action="store_true",
        help="Nel flusso ordinato, interrompi se il podcast non annuncia "
        "TUTTE le slide (ancore 'slide N' incomplete): le slide non "
        "annunciate verrebbero stimate per contenuto, con durate poco "
        "affidabili. Utile in batch/CI (es. genera_video.bat), dove non "
        "si vuole generare un video degradato: rigenera l'audio e rilancia.",
    )
    parser.add_argument(
        "--min-anchor-coverage",
        type=_frazione_anchor_coverage,
        default=DEFAULT_MIN_ANCHOR_COVERAGE,
        help="Nel flusso slide -> podcast, interrompi se la frazione di "
        "transizioni con ancora 'slide N' e' sotto la soglia (default: "
        f"{DEFAULT_MIN_ANCHOR_COVERAGE}): sotto soglia la timeline sarebbe "
        "stimata, con durate inaffidabili. 0 disattiva (procede sempre). "
        "Piu' morbido di --require-full-anchors, che pretende il 100%%.",
    )
    parser.add_argument(
        "--require-flow",
        action="store_true",
        help="Interrompi se l'audio non annuncia le slide (nessun "
        "riferimento 'slide N' / 'blocco successivo'): senza ancore la "
        "timeline e' stimata dal contenuto. Default: procede comunque "
        "in modalita' stimata.",
    )
    parser.add_argument(
        "--openvino-download",
        action="store_true",
        help="Scarica una tantum il modello Whisper OpenVINO IR "
        f"({DEFAULT_OPENVINO_MODEL_ID}) in {DEFAULT_OPENVINO_MODEL_DIR}, "
        "poi esce. Necessario prima del primo uso con --transcriber openvino/auto.",
    )
    parser.add_argument(
        "--prefetch-models",
        action="store_true",
        help="Scarica tutti i modelli ML (embedding e5, Whisper, OpenVINO IR) "
        "poi esce, senza toccare PDF o audio. Utile dopo un clone o un "
        "cambio di macchina: tiene i download fuori dalla prima run reale, "
        "dove un timeout di rete troncherebbe tutto a meta' senza distinguere "
        "'modello mancante' da 'download fallito'.",
    )

    # Opzioni
    parser.add_argument(
        "--lang",
        type=_normalizza_ocr_lang,
        default=DEFAULT_OCR_LANG,
        help=f"Lingua OCR (default: {DEFAULT_OCR_LANG})",
    )
    parser.add_argument(
        "--transitions",
        type=_float_cli("--transitions"),
        default=DEFAULT_TRANSITION_DURATION,
        help="Durata dissolvenza tra slide in secondi (0=nessuna)",
    )
    parser.add_argument(
        "--engine",
        default=DEFAULT_VIDEO_ENGINE,
        choices=["ffmpeg", "moviepy"],
        help="Motore di rendering video: 'ffmpeg' usa il concat demuxer "
        "(encoding diretto, molto più veloce, nessun crossfade); 'moviepy' "
        "usa il percorso legacy (più lento, richiesto per --transitions > 0). "
        f"(default: {DEFAULT_VIDEO_ENGINE})",
    )
    parser.add_argument(
        "--video-encoder",
        default="auto",
        choices=list(VIDEO_ENCODER_CHOICES),
        help="Encoder H.264 per il video. 'auto' (default) sceglie quello "
        "accelerato se la GPU lo supporta (NVIDIA/Intel/AMD/Apple) e altrimenti "
        "libx264 su CPU. Se l'encoder accelerato fallisce a runtime si ripiega "
        "automaticamente su libx264. Forzarlo a mano e' sconsigliato: 'auto' e' "
        "quello che misura cosa funziona davvero su questa macchina.",
    )
    # Queste tre modalita' in main si escludono a vicenda: il controllo su
    # --preview arriva prima di --dry-run e della verifica video, quindi
    # combinarle faceva vincere il primo in silenzio. Il gruppo lo dichiara
    # subito, con l'errore argparse che nomina i flag in conflitto.
    uscite_esclusive = parser.add_mutually_exclusive_group()
    uscite_esclusive.add_argument(
        "--dry-run", action="store_true", help="Ferma dopo la generazione timeline, non produce video"
    )
    uscite_esclusive.add_argument(
        "--preview", action="store_true", help="Mostra la timeline in formato visuale e esci (non genera il video)"
    )
    uscite_esclusive.add_argument(
        "--verify-video",
        action="store_true",
        help="Dopo la generazione estrae un frame a metà di ogni segmento e "
        "lo confronta con la slide attesa, per certificare cosa è davvero a "
        "schermo (non solo che la timeline sia coerente). Vengono conservati "
        "solo i frame dei segmenti SBAGLIATI in .cache/verify_frames/: se la "
        "cartella e' vuota la verifica e' andata bene. L'esito finisce in "
        "sync_report.json. Attivata automaticamente da --strict-sync. "
        "Costo: una decina di secondi su un video di 15 minuti.",
    )
    parser.add_argument(
        "--no-ripresa",
        dest="no_ripresa",
        action="store_true",
        help="Non riprendere una trascrizione interrotta: decodifica tutto da capo",
    )
    uscite_esclusive.add_argument(
        "--solo-riepilogo",
        dest="solo_riepilogo",
        action="store_true",
        help="Rigenera solo riepilogo.html dal report dell'ultima run, senza rifare la pipeline",
    )
    uscite_esclusive.add_argument(
        "--solo-accessori",
        dest="solo_accessori",
        action="store_true",
        help="Riscrive solo gli accessori accanto al video (<video>.srt, "
        ".vtt, .capitoli.txt e .anteprime.png) dal report dell'ultima run e "
        "dalle cache di trascrizione e slide, senza rifare la pipeline",
    )
    parser.add_argument(
        "--no-accessori",
        dest="no_accessori",
        action="store_true",
        help="Non scrive gli accessori accanto al video (.srt, .vtt, "
        ".capitoli.txt, .anteprime.png): solo il video e riepilogo.html",
    )
    uscite_esclusive.add_argument(
        "--riepilogo-condivisibile",
        dest="riepilogo_condivisibile",
        action="store_true",
        help="Scrive riepilogo_condiviso.html dal report dell'ultima run, senza "
        "percorsi, nomi dei file, titoli delle slide e trascrizione, poi esce",
    )
    uscite_esclusive.add_argument(
        "--riepilogo-json",
        dest="riepilogo_json",
        action="store_true",
        help="Scrive riepilogo.json (schema macchina: stato, verdetto, numeri, "
        "confini, voci da guardare) dal report dell'ultima run, poi esce",
    )
    uscite_esclusive.add_argument(
        "--annulla-fix",
        dest="annulla_fix",
        action="store_true",
        help="Annulla l'ultima correzione salvata in timeline_override.json "
        "(ripristina il backup .bak, oppure rimuove il file se creato da zero) ed esce",
    )
    uscite_esclusive.add_argument(
        "--review",
        action="store_true",
        help="Rivede i confini dubbi di una run già fatta: legge report, timeline "
        "e trascrizione da .cache/ e rigenera le anteprime dal video esistente. "
        "Non tocca PDF, audio né modelli, e non rigenera nulla.",
    )
    parser.add_argument(
        "--timeline-override",
        dest="timeline_override",
        default="",
        help="File JSON con correzioni manuali dei confini ({\"slide\": secondi} oppure "
        "[{\"slide\": N, \"start\": secondi}]). Senza questo flag si cerca "
        "timeline_override.json accanto al video e poi nella radice del progetto; un "
        "percorso indicato e mancante viene segnalato.",
    )
    parser.add_argument(
        "--glossario",
        dest="glossario",
        default="",
        help="File di glossario della lezione: nomi corretti uno per riga "
        "(es. 'Marcuse') e correzioni esplicite 'sbagliato -> giusto'. "
        "Senza questo flag si cerca glossario.txt nella radice del progetto; "
        "un percorso indicato e mancante viene segnalato.",
    )
    parser.add_argument(
        "--fix-slide",
        dest="fix_slide",
        action="append",
        metavar="N=SECONDI",
        help="Scrive una correzione nel file di override senza aprirlo a mano "
        "(es. --fix-slide 5=252.0, ripetibile). Le correzioni gia' nel file restano. "
        "La run normale continua fino al rendering: per scrivere SOLO l'override "
        "e fermarsi prima del video aggiungi --dry-run.",
    )
    parser.add_argument(
        "--snap-pauses",
        dest="snap_pauses",
        action="store_true",
        default=True,
        help="Sposta i confini non ancorati sulla pausa piu' vicina (entro 1.5s) o, se "
        "cadono dentro una parola, sul confine di parola: le ancore pronunciate non si "
        "toccano. Attivo di default (misurato: sul materiale di prova 12 confini su 12 "
        "finiscono su una pausa); --no-snap-pauses per spegnerlo.",
    )
    parser.add_argument(
        "--no-snap-pauses",
        dest="snap_pauses",
        action="store_false",
        help="Lascia i confini stimati dove li mette il pavimento anti-flicker, anche se "
        "cadono a meta' parola.",
    )
    parser.add_argument("--no-cache", action="store_true", help="Ignora la cache e rifai tutto da zero")
    parser.add_argument(
        "--cache-du",
        action="store_true",
        help="Mostra il peso di ogni voce di .cache/ e delle cache delle lezioni, poi esci (non genera il video)",
    )
    parser.add_argument(
        "--clean-cache",
        action="store_true",
        help="Pulisce la cache sicura (JSON orfani, embedding oltre il tetto LRU, "
        "frame di verifica) e esce. Non tocca i modelli pesanti: per quelli serve "
        "anche --include-models.",
    )
    parser.add_argument(
        "--include-models",
        action="store_true",
        help="Con --clean-cache, rimuove anche i modelli ML scaricati "
        "(embedding_model/, whisper_openvino_*: GB di re-download al prossimo avvio).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Con --clean-cache --include-models, salta la conferma interattiva. "
        "Obbligatorio senza terminale (batch, CI o pipe): in quel caso la "
        "conferma non si puo' porre e la pulizia dei modelli viene rifiutata.",
    )
    parser.add_argument("--debug", action="store_true", help="Logging DEBUG dettagliato")
    parser.add_argument(
        "--ocr-workers",
        type=_intero_cli("--ocr-workers", 1),
        default=DEFAULT_OCR_WORKERS,
        help=f"Thread paralleli per OCR (default: {DEFAULT_OCR_WORKERS})",
    )
    parser.add_argument(
        "--dpi",
        type=_intero_cli("--dpi", 1),
        default=DEFAULT_OCR_DPI,
        help=f"DPI rendering slide (default: {DEFAULT_OCR_DPI})",
    )
    parser.add_argument(
        "--flow",
        default=None,
        choices=["slide-audio", "audio-slide"],
        help="Flusso di sincronizzazione: 'slide-audio' (speaker dicono "
        "'passiamo alla slide X') o 'audio-slide' (speaker dicono "
        "'passiamo al blocco successivo'). Default: auto-detect. "
        "Un podcast senza riferimenti riconoscibili procede in "
        "modalita' stimata (vedi --require-flow per interrompere).",
    )
    parser.add_argument(
        "--skip-slides",
        default="",
        help="Slide da NON mostrare nel video (lista separata da "
        "virgole, es. 4,9,11). Le slide saltate dal podcast vengono "
        "escluse: i loro segmenti mostrano la slide precedente valida, "
        "così l'audio resta sincronizzato e il video mostra solo le "
        "slide effettivamente coperte. Il PDF resta intatto (le ancore "
        "'slide N' del parlato non si spostano).",
    )
    parser.add_argument(
        "--strict-sync",
        action="store_true",
        help="Interrompe la pipeline se un controllo di sincronizzazione "
        "fallisce: prima di generare il video se un segmento di durata "
        "anomala risulta disallineato dal contenuto (il parlato somiglia a "
        "un'altra slide); dopo la generazione se la verifica frame vs slide "
        "(--verify-video, attivata automaticamente da questo flag) trova "
        "segmenti che mostrano una slide diversa. Il report completo dei "
        "segmenti è sempre salvato in .cache/sync_report.json. "
        "Default: disattivato (avviso soltanto).",
    )
    parser.add_argument(
        "--slide-offset",
        type=int,
        default=0,
        metavar="N",
        help="Sposta di N pagine i numeri di slide detti a voce: se il relatore "
        "dice 'slide 1' mostrando la pagina 2 (copertina non contata) usa +1, "
        "e i tempi annunciati finiscono sulla pagina giusta. La verifica "
        "automatica del mapping viene saltata: decide il tuo offset. I numeri "
        "che escono dal deck sono scartati. Default: 0",
    )
    parser.add_argument(
        "--semantic-model",
        default=DEFAULT_EMBEDDING_MODEL,
        help=f"Modello embedding per la sincronizzazione semantica "
        f"(default: {DEFAULT_EMBEDDING_MODEL}; fallback "
        f"automatico: {DEFAULT_EMBEDDING_MODEL_ALTERNATE})",
    )
    parser.add_argument(
        "--semantic-cache-dir",
        default=DEFAULT_EMBEDDING_CACHE_DIR,
        help="Directory di cache per i modelli embedding (default: .cache/embedding_model)",
    )
    parser.add_argument(
        "--semantic-window",
        type=_float_cli("--semantic-window", incluso=False),
        default=DEFAULT_SEMANTIC_WINDOW,
        help=f"Secondi per blocco trascrizione nella sincronizzazione semantica (default: {DEFAULT_SEMANTIC_WINDOW})",
    )
    parser.add_argument(
        "--semantic-min-duration",
        type=_float_cli("--semantic-min-duration"),
        default=DEFAULT_SEMANTIC_MIN_DURATION,
        help=f"Durata minima di una slide nella sincronizzazione "
        f"semantica, in secondi (default: {DEFAULT_SEMANTIC_MIN_DURATION})",
    )
    parser.add_argument(
        "--no-auto-repair",
        dest="auto_repair",
        action="store_false",
        help="Disattiva la riparazione automatica: quando la verifica del video "
        "(--verify-video) trova un segmento con la slide sbagliata, la pipeline "
        "sposta da sola quel confine con il motore embedding e rigenera il video. "
        "Con questo flag l'esito resta un avviso (il video non viene rifatto)",
    )
    parser.add_argument(
        "--semantic-min-z",
        type=_float_cli("--semantic-min-z"),
        default=DEFAULT_SEMANTIC_MIN_Z,
        help=f"Soglia sul picco medio NORMALIZZATO (z-score per slide) sotto cui "
        f"la sincronizzazione è a bassa fiducia: segnala e alimenta "
        f"il gate --strict-sync (default: {DEFAULT_SEMANTIC_MIN_Z})",
    )
    parser.add_argument(
        "--semantic-temperature",
        type=_float_cli("--semantic-temperature"),
        default=DEFAULT_SEMANTIC_TEMPERATURE,
        help=f"Temperatura della competizione softmax tra slide per blocco: "
        f"più bassa = privilegia i picchi locali, evita che una "
        f"slide-riepilogo catturi metà dell'audio "
        f"(default: {DEFAULT_SEMANTIC_TEMPERATURE})",
    )

    parser.add_argument("--log-file", default=None, help="Percorso file di log (salva i log anche su file)")

    return parser


def parse_args(argv: list | None = None) -> argparse.Namespace:
    """Parsa gli argomenti e applica il post-processing (percorsi, log, clamp)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    # `argparse` applica il `type` ai default ma NON `choices`: un refuso nel
    # .env (`WHISPER_MODEL=smal`, `TRANSCRIBER=openvin`) sopravviveva al
    # parsing e falliva solo al download. Un valore CLI invalido e' gia'
    # stato rifiutato da argparse, quindi quello che arriva qui viene
    # dall'ambiente.
    for nome, ripiego in (("transcriber", "auto"), ("whisper_model", "small")):
        azione = next((a for a in parser._actions if a.dest == nome), None)
        scelte = getattr(azione, "choices", None)
        if not scelte:
            continue
        valore = getattr(args, nome, ripiego)
        if valore not in scelte:
            log.warning(
                "   %s da .env non valido ('%s'): uso '%s'.", nome.upper(), valore, ripiego
            )
            setattr(args, nome, ripiego)

    # --lezione: una cartella per lezione, cosi' due lezioni non si
    # sovrascrivono video_finale.mp4 e non si pestano le cache.
    args.lezione_dir = None
    _nome_lezione = str(getattr(args, "lezione", "") or "").strip()
    if _nome_lezione:
        # Su Windows un nome come CON/NUL o che finisce col punto non crea
        # una cartella normale (il sistema lo riserva o lo tronca).
        riservato = _nome_lezione.lower() in _NOMI_RISERVATI_WINDOWS
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", _nome_lezione)
            or _nome_lezione in (".", "..")
            or _nome_lezione.endswith(".")
            or riservato
        ):
            log.error(
                "\n❌ --lezione '%s' non e' un nome valido: usa lettere, numeri, "
                "punto, trattino o underscore (niente barre, '..', punto finale o "
                "nomi riservati di Windows).",
                _nome_lezione,
            )
            sys.exit(2)
        args.lezione = _nome_lezione
        _cartella_lezione = BASE_DIR / "lezioni" / _nome_lezione
        args.lezione_dir = _cartella_lezione
        if args.output == DEFAULT_OUTPUT_VIDEO:
            args.output = str(_cartella_lezione / DEFAULT_OUTPUT_VIDEO)
        if args.slides_dir == DEFAULT_SLIDES_DIR:
            args.slides_dir = str(_cartella_lezione / DEFAULT_SLIDES_DIR)
        if args.pdf == DEFAULT_PDF:
            args.pdf = str(_cartella_lezione / DEFAULT_PDF)

    # I comandi a uscita anticipata non eseguono la pulizia: accettare
    # `--review --clean-cache --include-models --yes` faceva credere che i
    # modelli fossero stati rimossi mentre restavano intatti.
    uscita_anticipata = (
        "review", "solo_riepilogo", "solo_accessori", "riepilogo_condivisibile",
        "riepilogo_json", "annulla_fix",
        "elenca_lezioni", "indice_lezioni", "tutte_le_lezioni", "cache_du", "version",
        "frozen_report", "prefetch_models", "openvino_download",
    )
    if args.clean_cache and any(getattr(args, flag, False) for flag in uscita_anticipata):
        log.error(
            "\n❌ --clean-cache non puo' essere usato insieme a %s: quei comandi "
            "escono prima della pulizia. Rilancia senza --clean-cache.",
            " / ".join("--" + f.replace("_", "-") for f in uscita_anticipata),
        )
        sys.exit(2)

    # --clean-cache --include-models cancella i modelli (GB di re-download):
    # senza terminale la conferma di main non puo' essere posta, e prima
    # veniva saltata cancellando comunque. Regola esplicita e sicura: in
    # batch/CI/pipe serve --yes, altrimenti si rifiuta con exit code 2.
    if args.clean_cache and args.include_models and not args.yes and not sys.stdin.isatty():
        log.error(
            "\n❌ --clean-cache --include-models richiede --yes quando non c'e' un terminale:\n"
            "   la conferma interattiva non e' disponibile (batch, CI o pipe).\n"
            "   Rilancia con --yes solo se vuoi davvero rimuovere i modelli ML."
        )
        sys.exit(2)

    # --tutte-le-lezioni: passa su ogni cartella di lezioni/. Non si combina
    # con i comandi che escono subito, con --lezione (sceglierebbe una sola
    # cartella) ne' con i flag che indicano un file preciso: la stessa scelta
    # verrebbe imposta a ogni lezione, sovrascrivendo i suoi file.
    if getattr(args, "tutte_le_lezioni", False):
        if _nome_lezione:
            log.error(
                "\n❌ --tutte-le-lezioni non si combina con --lezione: "
                "il blocco passa da solo su tutte le cartelle di lezioni/."
            )
            sys.exit(2)
        _una_tantum = (
            "review", "solo_riepilogo", "solo_accessori", "riepilogo_condivisibile",
            "riepilogo_json", "annulla_fix",
            "elenca_lezioni", "indice_lezioni", "pulisci_backup", "cache_du", "version",
            "frozen_report", "prefetch_models", "openvino_download", "clean_cache",
        )
        conflitti = [
            "--" + f.replace("_", "-")
            for f in _una_tantum
            if getattr(args, f, False)
        ]
        grezzi = list(sys.argv[1:] if argv is None else argv)
        conflitti.extend(
            flag
            for flag in (
                "--pdf", "--audio", "--output", "--slides-dir",
                "--timeline-override", "--fix-slide", "--log-file", "--glossario",
            )
            if any(a == flag or a.startswith(flag + "=") for a in grezzi)
        )
        if conflitti:
            log.error(
                "\n❌ --tutte-le-lezioni non si combina con %s: ogni lezione deve "
                "usare i propri file. Rilancia senza quei flag.",
                ", ".join(dict.fromkeys(conflitti)),
            )
            sys.exit(2)

    # --ripresa salta le lezioni già pronte del blocco: fuori dal blocco non
    # ha niente da saltare, e accettarlo in silenzio farebbe credere che la
    # trascrizione interrotta venga ignorata (quello è --no-ripresa).
    if getattr(args, "ripresa_lezioni", False) and not getattr(args, "tutte_le_lezioni", False):
        log.error(
            "\n❌ --ripresa funziona solo con --tutte-le-lezioni: salta le lezioni "
            "già pronte del blocco. Per ignorare una trascrizione interrotta usa "
            "--no-ripresa."
        )
        sys.exit(2)

    # Post-processing
    # --strict-sync è la modalità "non consegnare un video sospetto": attiva
    # anche la verifica frame vs slide, che è l'unico controllo sull'artefatto.
    if args.strict_sync:
        args.verify_video = True
    if args.debug:
        setup_debug_logging()

    # Logging su file se richiesto
    if args.log_file:
        log_path = Path(args.log_file).expanduser()
        if not log_path.is_absolute():
            # Coerente con pdf/output/slides: un percorso relativo e' sempre
            # rispetto alla radice del progetto, non alla cartella corrente.
            log_path = BASE_DIR / log_path
        try:
            # FileHandler non crea la cartella padre: senza questo, un percorso
            # nuovo o non scrivibile esplodeva in un traceback grezzo prima
            # ancora del bootstrap.
            log_path.parent.mkdir(parents=True, exist_ok=True)
            from logging.handlers import RotatingFileHandler

            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=LOG_FILE_MAX_BYTES,
                backupCount=LOG_FILE_BACKUP_COUNT,
                encoding="utf-8",
            )
            file_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-5s | %(message)s"))
            file_handler.addFilter(_log_file_una_volta)
            # parse_args puo' essere chiamata piu' volte nello stesso processo:
            # rimuovi QUALSIASI handler installato da una chiamata precedente,
            # non solo quello sullo stesso file (altrimenti run 2 e run 3
            # scrivevano anche nel file della run 1).
            _rimuovi_handler_log_file(log_path)
        except OSError as e:
            log.error(
                "\n❌ Non posso scrivere il file di log '%s': %s\n"
                "   Controlla che la cartella esista e sia scrivibile, oppure passa "
                "un altro percorso a --log-file (es. --log-file log.txt).",
                log_path,
                e,
            )
            sys.exit(1)
        # Il root riceve anche i log dei moduli che non usano `log`: senza di
        # lui, nel file mancavano tutti i messaggi del bootstrap.
        file_handler._slide2video_log_file = True  # type: ignore[attr-defined]
        log.addHandler(file_handler)
        logging.getLogger().addHandler(file_handler)
        log.info("   Log salvato anche in: %s", log_path)
    else:
        # Una main() senza --log-file non deve ereditare l'handler della
        # precedente: chi legge il vecchio file vedrebbe log di run diverse.
        _rimuovi_handler_log_file()

    # Risolvi percorsi relativi a BASE_DIR. `~` e' la HOME dell'utente, non una
    # cartella letterale dentro il progetto: senza expanduser `--pdf ~/pres.pdf`
    # cercava `C:\...\sync video\~\pres.pdf` e diceva "file non trovato".
    args.pdf_path = BASE_DIR / Path(args.pdf).expanduser()
    if args.audio:
        percorso_audio = Path(args.audio).expanduser()
        if not percorso_audio.is_absolute():
            percorso_audio = BASE_DIR / percorso_audio
        args.audio = str(percorso_audio)
    if args.timeline_override:
        args.timeline_override = str(Path(args.timeline_override).expanduser())
    if getattr(args, "glossario", ""):
        args.glossario = str(Path(args.glossario).expanduser())
    args.output_video = BASE_DIR / Path(args.output).expanduser()
    args.slides_dir = BASE_DIR / Path(args.slides_dir).expanduser()

    # Sincronizzazione semantica
    args.semantic_cache_dir = str(
        Path(args.semantic_cache_dir or DEFAULT_EMBEDDING_CACHE_DIR).expanduser()
    )
    args.openvino_model_dir = str(Path(args.openvino_model_dir).expanduser())
    # Un compute type a virgola mobile e' supportato solo da CUDA: con CPU
    # CTranslate2 lo rifiutava DOPO OCR e download del modello. La validazione
    # dei NOMI non basta: qui si incrocia col device scelto.
    _cpu_only = {"int8", "int8_float32", "float32", "default", "auto"}
    if str(args.whisper_device).lower() == "cpu" and args.whisper_compute_type not in _cpu_only:
        log.warning(
            "   --whisper-compute-type %s non supportato su CPU: uso 'int8'.",
            args.whisper_compute_type,
        )
        args.whisper_compute_type = "int8"
    # Una finestra non positiva non ha senso e, senza clamp, faceva girare
    # build_windows all'infinito. build_windows si difende comunque da solo
    # (difesa in profondita'), ma qui l'utente viene avvisato che il valore
    # richiesto non e' quello applicato, invece di scoprirlo dalla qualita'
    # dell'allineamento.
    if args.semantic_window <= 0:
        log.warning(
            "   ⚠️  --semantic-window %.3f non valido: uso il minimo di 1.0s per blocco.", args.semantic_window
        )
        args.semantic_window = 1.0
    return args
