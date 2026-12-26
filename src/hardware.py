#!/usr/bin/env python3
"""
Rilevazione hardware per l'adattamento automatico (P2 #14).

Modulo a sola libreria standard, senza import del progetto: puo' essere
usato da ``config`` (default in fase di import), da ``video`` (encoder) e da
``machine_setup`` (riepilogo) senza creare cicli di import.

Cosa rileva e perche':
- **RAM totale e disponibile**: fin qui' il progetto non guardava mai la
  memoria. Il modello di embedding (multilingual-e5-large) tiene in memoria
  ~4,3 GB: su un portatile da 8 GB con il browser aperto e' il fallimento
  piu' probabile. La RAM totale (non quella disponibile) e' l'unica che
  entra in chiavi di cache e default: usare quella disponibile cambierebbe
  il batch size a ogni run e invaliderebbe la cache embedding ogni volta.
- **Encoder H.264 di ffmpeg**: il video era codificato sempre in libx264
  su CPU, anche sulle macchine con GPU che il progetto gia' rileva e usa
  per la trascrizione. Qui si sceglie l'encoder accelerato quando la GPU
  c'e' davvero, con ripiego su libx264.

Ogni probe e' difensivo e rapido: se fallisce si ripiega sui logici, mai
un'eccezione. Stessa natura dei probe in ``config._physical_cpus``.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


def project_root() -> Path:
    """Radice del progetto: la cartella che contiene `requirements.txt`.

    Sta QUI e non in `config` perche' questo modulo e' l'unico che non
    importa nessun altro modulo del progetto (config lo importa, quindi
    config non puo' importare hardware in modo pulito). Definire qui la
    radice e' l'unico modo per avere UNA sola definizione invece di cinque
    copie di `Path(__file__).parent`.

    Perche' non basta `Path(__file__).parent`: e' corretto solo finche' i
    moduli stanno in radice. Se un giorno i .py si spostassero in `src/`,
    `parent` diventerebbe `src/` e i percorsi che ne derivano — la cache, il
    PDF, l'audio, `requirements.txt` — cercherebbero tutti nel posto
    sbagliato, SENZA sollevare un errore: il programma direbbe semplicemente
    "non trovo il tuo podcast". Fallo risalire finche' trova i segni del
    progetto, cosi' la radice e' la stessa da qualunque profondita' venga
    importato questo modulo.

    Fallback: la cartetta del file stesso, se nessun segno e' visibile
    (checkout senza .git e senza requirements.txt, che non e' il caso
    normale ma non deve far esplodere nulla).
    """
    qui = Path(__file__).resolve().parent
    for candidato in (qui, *qui.parents):
        if (candidato / "requirements.txt").exists() or (candidato / ".git").exists():
            return candidato
    return qui


# Stessa espressione di config.CACHE_DIR, senza importare config (che importa
# hardware: un import inverso creerebbe un ciclo). Rispettare
# SYNC_VIDEO_CACHE_DIR evita che hardware.json finisca nella cache di progetto
# mentre il resto della run lavora nella cartella temporanea scelta dal test.
BASE_DIR = project_root()
CACHE_DIR = Path(os.environ.get("SYNC_VIDEO_CACHE_DIR") or (BASE_DIR / ".cache")).expanduser()
HARDWARE_CACHE = CACHE_DIR / "hardware.json"

# Finestra di versioni di Python che il progetto garantisce. Sta qui e non in
# config.py perche' verifica_pc.py la usa senza poter importare config (che
# trascina il bootstrap): hardware.py e' il modulo dei fatti su questa
# macchina, ed e' gia' importato da entrambi.
#
# Limite inferiore 3.11: il 3.10 e' arrivato a fine supporto il 2026-10-01
# (nessuna patch di sicurezza in piu') ed e' stato tolto dalla matrice CI.
# Limite superiore 3.13: e' in matrice CI e verde. Il 3.14 oggi non e'
# installabile per un conflitto tra due pacchetti terzi, non per il codice:
# moviepy 2.2.1 (ultima uscita) vuole pillow<12, mentre fastembed (dalla 0.10)
# su Python >=3.14 pretende pillow>=12 -> pip non trova una combinazione. A
# monte c'e' anche fastembed==0.5.1 pinnato (pillow<11, wheel fino a cp313).
# Si riapre quando moviepy (o fastembed) sciolgono il vincolo su pillow.
# Vedi config._rifiuta_python_troppo_recente.
PYTHON_MIN = (3, 11)
PYTHON_MAX = (3, 13)

# Sotto questa soglia non tentiamo accelerazioni hardware: una GPU senza
# driver a modo puo' produrre un file illeggibile o far fallire ffmpeg, e
# il guadagno non vale un video che non esce.
_FFMPEG_TIMEOUT = 15
_CACHE_VALID_SECONDS = 7 * 24 * 3600  # una settimana: l'hardware non cambia


# =====================================================================
# RAM
# =====================================================================
def _ram_win32() -> tuple[int, int] | None:
    """(totale, disponibile) da GlobalMemoryStatusEx, o None.

    La struttura e l'import di `ctypes.wintypes` stanno QUI dentro, non a
    livello di modulo: vengono costruiti solo quando servono davvero, cioe'
    solo su Windows. A importarli sul modulo, ogni macchina Linux e macOS
    costruiva una struct del kernel che non usa, e `ctypes.wintypes` su
    piattaforme non-Windows e' documentato come non portabile: un import
    innocente puo' diventare un'eccezione a tempo di importazione, cioe'
    prima ancora che il programmo faccia qualcosa.
    """
    try:
        from ctypes import wintypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        # Come in config._physical_cpus: typeshed dichiara `windll` solo per
        # Windows, e passare da `Any` evita un `type: ignore` che proprio su
        # win32 non maschera niente (warn_unused_ignores).
        ctypes_any: Any = ctypes
        kernel32 = ctypes_any.windll.kernel32
        if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.ullTotalPhys), int(status.ullAvailPhys)
    except Exception:
        return None


def ram_total_bytes() -> int | None:
    """Byte di RAM installata, o None se non rilevabile.

    Unico segnale di memoria che entra nei default e nelle chiavi di cache:
    e' stabile nel tempo, a differenza della RAM disponibile.
    """
    if sys.platform == "win32":
        coppia = _ram_win32()
        return coppia[0] if coppia else None
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=_FFMPEG_TIMEOUT,
                check=False,
            ).stdout.strip()
            if out.isdigit():
                return int(out) or None
        except Exception:
            return None
        return None
    try:  # Linux
        for riga in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
            if riga.startswith("MemTotal:"):
                return int(riga.split()[1]) * 1024
    except Exception:
        return None
    return None


def ram_available_bytes() -> int | None:
    """Byte di RAM attualmente disponibili, o None se non rilevabile.

    A differenza di ram_total_bytes (stabile, nei default e nelle chiavi) questa
    misura oscilla con quello che l'utente sta facendo (browser aperto/chiuso):
    va usata solo per decisioni puntuali "adesso ho abbastanza per caricare X?",
    mai per default o chiavi di cache. Su macOS non implementata (vm_stat va
    parsato): None significa "non so", e chi chiama deve saltare il controllo
    invece di decidere alla cieca.
    """
    if sys.platform == "win32":
        coppia = _ram_win32()
        return coppia[1] if coppia else None
    if sys.platform.startswith("linux"):
        try:
            for riga in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if riga.startswith("MemAvailable:"):
                    return int(riga.split()[1]) * 1024
        except Exception:
            return None
        return None
    return None


def memory_tier(total_bytes: int | None) -> str:
    """'basso' | 'medio' | 'alto' | 'ignoto' dalla RAM totale.

    Le soglie sono scelte attorno a dove i default pesanti smettono di
    stare comodi:
      - basso  (< 6 GB): il modello di embedding da solo ne prende ~4,3 GB.
      - medio  (< 12 GB): sta, ma con margine stretto se c'e' un browser.
      - alto   (>= 12 GB): nessun vincolo pratico.
    """
    if not total_bytes:
        return "ignoto"
    gb = total_bytes / 1024**3
    if gb < 6:
        return "basso"
    if gb < 12:
        return "medio"
    return "alto"


def format_ram(total_bytes: int | None) -> str:
    """12345678901 -> '11.5 GB'; None -> 'sconosciuta'."""
    if not total_bytes:
        return "sconosciuta"
    return f"{total_bytes / 1024**3:.1f} GB"


# =====================================================================
# SPAZIO DISCO
# =====================================================================
def disk_free_bytes(path: Path) -> int | None:
    """Byte liberi sul disco che contiene `path`, o None se non rilevabile.

    Serve perche' al primo avvio il progetto scarica ~6.9 GB (modello di
    embedding + modello whisper) senza aver mai controllato che ci stiano:
    su un PC con 3 GB liberi il download parte, si riempie il disco e la run
    muore a meta' con un errore che non spiega la causa.
    """
    try:
        # Il percorso puo' non esistere ancora (la cache si crea al primo
        # download): shutil.disk_usage va su un antenato esistente.
        alvo = path
        while not alvo.exists() and alvo.parent != alvo:
            alvo = alvo.parent
        return int(shutil.disk_usage(alvo).free)
    except Exception:
        return None


# =====================================================================
# ENCODER VIDEO
# =====================================================================
# Gli encoder accelerati non hanno tutti gli stessi flag: `-preset` non
# esiste per videotoolbox e `-preset` ha valori diversi per nvenc/amf.
# Ogni riga porta gia' i suoi flag, cosi' non si inventa niente a runtime.
_ENCODER_ARGS: dict[str, list[str]] = {
    "libx264": ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage"],
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq"],
    "h264_qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-tune", "hq"],
    "h264_amf": ["-c:v", "h264_amf", "-quality", "speed"],
    "h264_videotoolbox": ["-c:v", "h264_videotoolbox", "-q:v", "65"],
}

# Unica fonte autoritativa di ciò che l'encoder puo' essere: la CLI, il .env e
# machine_setup devono usare LA STESSA lista. Prima la CLI rifiutava un refuso
# mentre il .env lo accettava, e il video veniva codificato in CPU con il
# report che dichiarava "GPU accelerata".
VIDEO_ENCODERS = frozenset({"auto", *_ENCODER_ARGS})
# Ordine stabile per l'help della CLI (auto e il software prima degli accelerati).
VIDEO_ENCODER_CHOICES = tuple(
    ["auto", "libx264"] + [e for e in _ENCODER_ARGS if e not in ("auto", "libx264")]
)


def encoder_valido(nome: str) -> bool:
    """True se il nome e' un encoder noto (o 'auto'), case-insensitive."""
    return str(nome).strip().lower() in VIDEO_ENCODERS


# VAAPI escluso di proposito: funziona solo con il filtro hwupload e una
# -vaapi_device, percorsi fragili che falliscono a runtime. Megli libx264
# che un video che non esce.

# Ordine di preferenza per famiglia di GPU. Stessa precedenza di
# machine_setup.recommend(): NVIDIA prima di Intel (una dGPU dedicata
# batte un'iGPU anche per l'encoding).
#
# Attenzione: ogni catena puo' scendere SOLO su encoder che funzionano su
# quella famiglia. AMF richiede una GPU AMD: tenerlo nelle catene nvidia/intel
# faceva scegliere h264_amf su macchine NVIDIA-only (e' compilato in quasi tutte
# le build ffmpeg, ma senza device AMD fallisce solo a runtime). Per 'amd' QSV
# non e' un ripiego legittimo: richiede una GPU Intel, e se la macchina avesse
# anche quella, `_video_vendor` avrebbe restituito 'intel'. Le build di ffmpeg
# senza AMF capitano spesso: senza questo accorgimento una macchina AMD senza
# AMF finiva su h264_qsv e falliva a runtime.
_ENCODER_BY_VENDOR: dict[str, tuple[str, ...]] = {
    "nvidia": ("h264_nvenc", "libx264"),
    "intel": ("h264_qsv", "libx264"),
    "amd": ("h264_amf", "libx264"),
    "apple": ("h264_videotoolbox", "libx264"),
    # Nessuna GPU nota: si resta sul software. Un encoder accelerato
    # presente nella lista di ffmpeg ma senza device compatibile fallisce
    # solo a runtime, e un video che non esce e' peggio di uno lento.
    "unknown": ("libx264",),
}


def encoder_args(encoder: str) -> list[str]:
    """Flag ffmpeg per un encoder; sconosciuti -> libx264 (software)."""
    return list(_ENCODER_ARGS.get(encoder, _ENCODER_ARGS["libx264"]))


def choose_video_encoder(vendor: str, available_encoders: frozenset[str]) -> str:
    """Sceglie l'encoder H.264 per questa GPU.

    `available_encoders` e' l'elenco degli encoder COMPILATI in ffmpeg, non
    quelli utilizzabili: per questo la scelta parte sempre dalla famiglia
    della GPU. Su una macchina AMD, `h264_qsv` risulterebbe disponibile
    ma fallirebbe a runtime.
    """
    for candidato in _ENCODER_BY_VENDOR.get(vendor, _ENCODER_BY_VENDOR["unknown"]):
        if candidato == "libx264" or candidato in available_encoders:
            return candidato
    return "libx264"


def _cache_fingerprint() -> str:
    """Identita' macchina + ffmpeg: la cache vale solo per questa combinazione.

    L'eseguibile entra nella fingerprint con mtime e dimensione: dopo un
    aggiornamento di ffmpeg la lista degli encoder puo' cambiare (uno appena
    compilato, o uno rimosso), e senza questo la cache resterebbe ferma fino a
    sette giorni. Un `stat` costa nulla; il probe costerebbe ~100 ms.
    """
    ffmpeg_id = "assente"
    percorso = shutil.which("ffmpeg")
    if percorso:
        try:
            st = Path(percorso).stat()
            ffmpeg_id = f"{percorso}:{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            ffmpeg_id = percorso
    return f"{platform.system()}/{platform.machine()}/{ffmpeg_id}"


def ffmpeg_encoders(refresh: bool = False) -> frozenset[str]:
    """Encoder H.264 che questo ffmpeg sa produrre (vuoto se non c'e' ffmpeg).

    `-encoders` elenca quello che e' compilato dentro ffmpeg, non quello che
    funziona: per questo va sempre incrociato con la GPU (vedi
    `choose_video_encoder`). Il risultato e' cachato su disco perche' il
    probe costa ~100 ms e l'hardware non cambia da un giorno all'altro.
    """
    if not refresh:
        cached = _read_encoder_cache()
        if cached is not None:
            return cached

    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=_FFMPEG_TIMEOUT,
            check=False,
        ).stdout
    except Exception:
        return frozenset()

    trovati = frozenset(nome for nome in _ENCODER_ARGS if _encoder_in_list(out, nome))
    _write_encoder_cache(trovati)
    return trovati


def _encoder_in_list(output: str, nome: str) -> bool:
    """True se ffmpeg elenca l'encoder. Le righe sono tipo ' V..... h264_nvenc  ...'."""
    for riga in output.splitlines():
        colonne = riga.split()
        # La colonna dei flag e' lunga 6 ("V....D"), poi il nome.
        if len(colonne) >= 2 and colonne[1] == nome:
            return True
    return False


def _read_encoder_cache() -> frozenset[str] | None:
    try:
        data = json.loads(HARDWARE_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("fingerprint") != _cache_fingerprint():
        return None
    # Il try qui sopra copre solo json.loads: un ts non numerico (cache
    # vecchia o scritta a mano) sollevava ValueError/TypeError qui, e il
    # probe degli encoder - chiamato a ogni avvio - moriva con un traceback
    # invece di ricalcolarlo. Una cache non e' mai un errore fatale.
    ts = data.get("ts", 0)
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    # `json.loads` accetta NaN/Infinity: `time.time() - nan` e' nan e la
    # scadenza settimanale non scatta mai, fissando per sempre una lista di
    # encoder anche dopo un aggiornamento di ffmpeg.
    if not math.isfinite(float(ts)):
        return None
    # Scadenza bidirezionale: `ts` nel futuro (orologio avanzato, file copiato,
    # cache scritta a mano) rendeva `time.time()-ts` negativo e non scadiva mai.
    now = time.time()
    if float(ts) > now or now - float(ts) > _CACHE_VALID_SECONDS:
        return None
    encoders = data.get("encoders")
    if not isinstance(encoders, list) or not all(isinstance(e, str) for e in encoders):
        return None
    return frozenset(encoders)


def _write_encoder_cache(encoders: frozenset[str]) -> None:
    # Non-fattibile e' un caso normale (cache in sola lettura, progetto su
    # share di rete): la mancanza del file costa un probe in piu', niente di grave.
    tmp_name: str | None = None
    try:
        payload = {"fingerprint": _cache_fingerprint(), "ts": time.time(), "encoders": sorted(encoders)}
        HARDWARE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        # Nome UNICO: il vecchio `.json.tmp` fisso era condiviso da due
        # processi, che potevano troncare lo stesso file a vicenda (e su
        # Windows non riuscivano nemmeno a sostituirlo).
        fd, tmp_name = tempfile.mkstemp(
            dir=HARDWARE_CACHE.parent, prefix=HARDWARE_CACHE.name + ".", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False))
        os.replace(tmp_name, HARDWARE_CACHE)
    except OSError:
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        return


