#!/usr/bin/env python3
"""Formattazione tempi e riepilogo (P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TypedDict

import ui
from config import (
    CACHE_DIR,
    DEFAULT_EMBED_BATCH,
    DEFAULT_EMBED_THREADS,
    DEFAULT_OCR_WORKERS,
    DEFAULT_VIDEO_THREADS,
    DEFAULT_WHISPER_BATCH,
    DEFAULT_WHISPER_THREADS,
    _physical_cpus,
    log,
)

# Soli encoder accelerati noti: tutto il resto ("" / "auto" / valori
# sconosciuti) NON e' una prova che la GPU sia stata usata. Prima bastava
# `encoder != "libx264"` e con --no-auto-setup restava "auto" -> "GPU" falso.
_ENCODER_GPU = frozenset({"h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox"})


# Versione dello schema di sync_report.json. Cambia quando un campo nuovo
# rende un report vecchio incompleto: il riepilogo lo legge e avvisa.
SCHEMA_REPORT = 1


class TempiPerFase(TypedDict):
    """Le tre fasi cronometrate: le chiavi di ``sync_report.tempi``.

    Il tipo esiste per una ragione sola: scrittore (`main`) e lettore
    (`riepilogo`) devono nominare le STESSE chiavi. Prima erano due elenchi di
    stringhe in due file, e un rinominamento in uno solo dei due lasciava una
    sezione vuota nel riepilogo, senza nessun errore: il report aveva un campo
    che nessuno leggeva piu'.
    """

    ocr: float
    trascrizione: float
    sincronizzazione: float


def format_time(seconds: float) -> str:
    """Formatta secondi in formato leggibile, con un'unica regola di arrotondamento.

    Prima il ramo sotto il minuto arrotondava (`0.5 -> "0s"` per il banker's
    rounding), quello sopra troncava: due politiche diverse per la stessa
    cifra. Ora la regola e' UNA, il troncamento, che preserva i tempi storici
    del referto (16m57s resta 16m57s).
    """
    try:
        valore = float(seconds)
    except (TypeError, ValueError, OverflowError):
        valore = 0.0
    interi = max(0, int(valore)) if math.isfinite(valore) else 0
    if interi < 60:
        return f"{interi}s"
    ore, resto = divmod(interi, 3600)
    if ore:
        m, s = divmod(resto, 60)
        return f"{ore}h{m:02d}m{s:02d}s"
    m, s = divmod(resto, 60)
    return f"{m}m{s:02d}s"


def append_timing_history(
    t_ocr: float, t_transcribe: float, t_sync: float, t_embed: float, t_video: float, t_total: float,
    cache_dir: Path | None = None,
    *,
    t_verify: float = 0.0,
) -> None:
    """Persiste lo storico tempi in .cache/timing_history.jsonl (mai bloccante)."""
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    try:
        cd.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ocr": round(t_ocr, 1),
            "transcribe": round(t_transcribe, 1),
            "sync": round(t_sync, 1),
            "embed": round(t_embed, 1),
            "video": round(t_video, 1),
            # La riga "Verifica frame" stampata in console deve esistere anche
            # nello storico, altrimenti i due strumenti di diagnosi divergono.
            "verify": round(t_verify, 1),
            "total": round(t_total, 1),
        }
        with (cd / "timing_history.jsonl").open("a", encoding="utf-8") as f:
            # allow_nan=False: un NaN/inf non deve finire nello storico come
            # token non valido per JSON, che poi rompe i lettori.
            f.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
    except (OSError, TypeError, ValueError):
        log.debug("   Impossibile salvare lo storico tempi (ignorato).")


def slide_list_text(slides: Sequence[int], *, di: bool = False) -> str:
    """Elenco slide in italiano: [13] -> 'la slide 13', [6,12] -> 'le slide 6 e 12'."""
    numbers = [str(s) for s in slides]
    if not numbers:
        return ""
    if len(numbers) == 1:
        return f"{'della' if di else 'la'} slide {numbers[0]}"
    joined = f"{numbers[0]} e {numbers[1]}" if len(numbers) == 2 else f"{', '.join(numbers[:-1])} e {numbers[-1]}"
    return f"{'delle' if di else 'le'} slide {joined}"


def print_timing(
    t_ocr: float, t_transcribe: float, t_sync: float, t_embed: float, t_model: float,
    t_video: float, t_total: float,
    *,
    history_fn: Callable[..., None] | None = None,
    video_encoder: str | None = None,
    video_presente: bool | None = None,
    cache_dir: Path | None = None,
    t_verify: float = 0.0,
    ocr_workers: int | None = None,
    whisper_batch: int | None = None,
    thread_overrides: bool = False,
) -> None:
    """Riepilogo tempi + peso cache + thread auto-tuning + hardware + storico.

    ``history_fn`` è il callback per lo storico: default = la funzione di
    questo modulo, ma main.py passa la propria (così i test che patchano
    ``main._append_timing_history`` vedono il mock).

    ``video_encoder``: l'encoder EFFETTIVO usato per il video, se noto. Serve a
    rendere visibile che la GPU è stata usata davvero (prima l'encoding era
    sempre su CPU). Con ``auto``/valori sconosciuti non si può affermare nulla:
    il riepilogo dice "non verificato" invece di "GPU".

    ``video_presente``: True se un video e' presente a fine run (anche riusato,
    quindi con ``t_video=0`` e encoder sconosciuto), False se e' un --dry-run.
    Senza questo flag i due casi producevano la STESSA riga ("non generato
    (dry-run)"): ogni rilancio con video riusato diceva il contrario di cio'
    che era successo.

    ``cache_dir``: main.py inietta la PROPRIA CACHE_DIR patchabile, come fa per
    tutti gli altri shim: senza, i test che la spostano scrivevano lo storico
    tempi e leggevano il peso nella cache vera.
    """
    cd = cache_dir if cache_dir is not None else CACHE_DIR
    # Una geometria sola: la riga di sezione e il riquadro arrivano dal tema
    # (ui), non da `"─" * 50` scritto a mano. La tabella sta in 66 colonne
    # come il banner, con il bordo destro chiuso e i tempi allineati a destra
    # come in un registro: prima le righe restavano aperte a destra.
    log.info("\n" + ui.sezione("RIEPILOGO TEMPI"))
    log.info("%s", ui.colora("╔" + "═" * (ui.LARGHEZZA - 2) + "╗", ui.CIANO))
    bordo = ui.colora("║ ", ui.CIANO)
    coda = ui.colora(" ║", ui.CIANO)
    interno = ui.LARGHEZZA - 4  # "║ " + contenuto + " ║"
    colonna_tempo = 10  # cifre allineate a destra, chiuse dal bordo
    colonna_etichetta = interno - 2 - colonna_tempo  # etichetta + "│ " + cifra

    def cifra(secondi: float) -> str:
        # Anche un tempo assurdo (migliaia di ore) resta nella colonna: il
        # riquadro non deve allargarsi oltre le 66 colonne del banner.
        return f"{format_time(secondi)[:colonna_tempo]:>{colonna_tempo}}"

    def riga_tempi(etichetta: str, secondi: float, *, forte: bool = False) -> str:
        if forte:
            return (
                bordo
                + ui.colora(f"{etichetta:<{colonna_etichetta}}", ui.GRASSETTO, ui.CHIARO)
                + ui.colora("│ ", ui.CIANO)
                + ui.colora(cifra(secondi), ui.GRASSETTO, ui.CHIARO)
                + coda
            )
        return (
            bordo
            + ui.colora(f"{etichetta:<{colonna_etichetta}}", ui.GRIGIO)
            + ui.colora("│ ", ui.CIANO)
            + cifra(secondi)
            + coda
        )

    def riga_sub(etichetta: str, secondi: float) -> str:
        # Sotto-voci (Embedding, Modello): spaziatura storica conservata,
        # cosi' chi legge i log (e i test) ritrova le stesse etichette.
        return (
            bordo
            + ui.colora(f"{'    └ ' + etichetta:<{colonna_etichetta}}", ui.GRIGIO)
            + ui.colora("│ ", ui.CIANO)
            + cifra(secondi)
            + coda
        )

    log.info("%s", riga_tempi("OCR / Slide", t_ocr))
    log.info("%s", riga_tempi("Trascrizione", t_transcribe))
    log.info("%s", riga_tempi("Sincronizzaz.", t_sync))
    if t_embed > 0:
        log.info("%s", riga_sub("Embedding", t_embed))
    if t_model > 0:
        log.info("%s", riga_sub("Modello", t_model))
    if t_video > 0:
        log.info("%s", riga_tempi("Encoding Video", t_video))
    if t_verify > 0:
        log.info("%s", riga_tempi("Verifica frame", t_verify))
    log.info("%s", ui.colora("╠" + "═" * (ui.LARGHEZZA - 2) + "╣", ui.GRIGIO))
    log.info("%s", riga_tempi("TOTALE", t_total, forte=True))
    log.info("%s", ui.colora("╚" + "═" * (ui.LARGHEZZA - 2) + "╝", ui.CIANO))
    with suppress(Exception):
        from cache_maintenance import cache_disk_usage_completo, format_bytes

        # Una scansione sola: peso e download incompleti arrivano insieme.
        righe, incompleti = cache_disk_usage_completo(cd)
        if righe:
            totale = sum(peso for _, peso in righe)
            dettaglio = ", ".join(f"{nome.rstrip('/')} {format_bytes(peso)}" for nome, peso in righe[:3])
            # Come in --cache-du: i download incompleti stanno dentro le cartelle
            # modello, che la pulizia tiene. Senza questa nota il totale non
            # spiega perche' --clean-cache liberi spazio senza toccare i modelli.
            nota = f", download incompleti {format_bytes(incompleti)}" if incompleti else ""
            log.info("   💾 Cache: %s (%s%s)", format_bytes(totale), dettaglio, nota)
    with suppress(Exception):
        fisici = _physical_cpus()
        sorgente = f"{fisici} fisici" if fisici else "logici"
        origine = "override espliciti" if thread_overrides else f"auto da {sorgente}"
        log.info(
            "   🧵 Thread: whisper %d, embedding %d, video %d, ocr %d (%s)",
            DEFAULT_WHISPER_THREADS,
            DEFAULT_EMBED_THREADS,
            DEFAULT_VIDEO_THREADS,
            ocr_workers if ocr_workers is not None else DEFAULT_OCR_WORKERS,
            origine,
        )
    with suppress(Exception):
        from hardware import memory_tier, ram_total_bytes

        totale_ram = ram_total_bytes()
        righe_hw = [f"RAM {totale_ram / 1024**3:.1f} GB" if totale_ram else "RAM sconosciuta"]
        if totale_ram:
            righe_hw.append(memory_tier(totale_ram))
        batch = whisper_batch if whisper_batch is not None else DEFAULT_WHISPER_BATCH
        nota_batch = (
            " (richiesto: il decoding puo' essere ripiegato su sequenziale)"
            if whisper_batch is not None
            else ""
        )
        righe_hw.append(f"batch whisper {batch}{nota_batch}, embedding {DEFAULT_EMBED_BATCH}")
        _enc = (video_encoder or "").strip().lower()
        # Questi due casi vanno PRIMA dell'encoder: un video riusato puo'
        # arrivare con l'encoder della run precedente nei flag, e dire
        # "h264_nvenc (GPU)" mentre in QUESTA run non e' stato codificato niente.
        if video_presente is False:
            righe_hw.append("video non generato (dry-run)")
        elif video_presente is True and t_video <= 0:
            righe_hw.append("video riusato (nessun encoding in questa run)")
        elif _enc in _ENCODER_GPU:
            righe_hw.append(f"video {_enc} (GPU)")
        elif _enc == "libx264":
            righe_hw.append("video libx264 (CPU)")
        elif t_video <= 0:
            righe_hw.append("video non generato (dry-run)")
        else:
            righe_hw.append(f"video {_enc or 'sconosciuto'} (non verificato)")
        log.info("   🖥️  Hardware: %s", ", ".join(righe_hw))
    if history_fn is None:
        append_timing_history(
            t_ocr, t_transcribe, t_sync, t_embed, t_video, t_total, cache_dir=cd, t_verify=t_verify
        )
    else:
        history_fn(t_ocr, t_transcribe, t_sync, t_embed, t_video, t_total, t_verify=t_verify)
