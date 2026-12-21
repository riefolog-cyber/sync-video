#!/usr/bin/env python3
"""Avanzamento della run: stima del tempo e checkpoint fra le fasi.

La run lunga (prima volta: OCR, Whisper, embedding, video) prima taceva fino
alla fine. Qui ogni fase:

- stampa ``[Avanzamento] Fase N/4: ...`` con una stima presa dallo storico
  (``timing_history.jsonl``), quando c'e';
- salva ``run_progress.json`` nella cache appena la fase finisce.

Se la run si interrompe, il file resta con ``stato: "in_corso"`` (o
``"interrotta"``): la run dopo lo legge, dice dove si era fermata e riusa le
cache gia' scritte dalle fasi completate. Il file e' solo diagnostica: un
errore di scrittura non ferma mai la pipeline.
"""

from __future__ import annotations

import json
import math
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from config import atomic_write_text, log
from pipeline_report import format_time

NOME_FILE = "run_progress.json"

# Chiave della fase -> campo corrispondente in timing_history.jsonl.
FASI: dict[str, tuple[str, str]] = {
    "ocr": ("Slide e OCR", "ocr"),
    "trascrizione": ("Trascrizione", "transcribe"),
    "sincronizzazione": ("Sincronizzazione", "sync"),
    "video": ("Video", "video"),
}


def _path(cache_dir: Path) -> Path:
    return cache_dir / NOME_FILE


def leggi_checkpoint(cache_dir: Path) -> dict[str, Any] | None:
    """Il checkpoint precedente, o None se assente/illeggibile."""
    try:
        dati = json.loads(_path(cache_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dati if isinstance(dati, dict) else None


def _scrivi_checkpoint(cache_dir: Path, dati: Mapping[str, Any]) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            _path(cache_dir),
            json.dumps(dict(dati), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        )
    except (OSError, TypeError, ValueError):
        log.debug("   Checkpoint di avanzamento non salvato (ignorato).")


def _storico(cache_dir: Path) -> dict[str, float]:
    """Media delle ultime 5 run per ogni tempo di fase (solo valori validi)."""
    path = cache_dir / "timing_history.jsonl"
    try:
        with path.open(encoding="utf-8") as handle:
            # Solo le ultime 5 righe: non serve caricare in memoria uno storico
            # che cresce a ogni run.
            righe = list(deque(handle, maxlen=5))
    except (OSError, UnicodeDecodeError):
        return {}
    somme: dict[str, float] = {}
    conteggi: dict[str, int] = {}
    for riga in righe:
        try:
            voce = json.loads(riga)
        except ValueError:
            continue
        if not isinstance(voce, dict):
            continue
        for chiave in ("ocr", "transcribe", "sync", "video"):
            valore = voce.get(chiave)
            if (
                isinstance(valore, (int, float))
                and not isinstance(valore, bool)
                and math.isfinite(float(valore))
                and valore >= 0
            ):
                somme[chiave] = somme.get(chiave, 0.0) + float(valore)
                conteggi[chiave] = conteggi.get(chiave, 0) + 1
    return {k: somme[k] / conteggi[k] for k in somme if conteggi[k]}


def stima_fase(cache_dir: Path, fase: str) -> float | None:
    """Secondi stimati per una fase, o None se lo storico non ha dati."""
    _, chiave_storico = FASI.get(fase, ("", ""))
    if not chiave_storico:
        return None
    return _storico(cache_dir).get(chiave_storico)


def _stima_rimanente(cache_dir: Path, gia_fatte: set[str]) -> float | None:
    # Lo storico si legge UNA volta per l'intera stima: prima `stima_fase`
    # rileggeva e ri-analizzava il file per ognuna delle 4 fasi.
    storico = _storico(cache_dir)
    validi = [
        storico[chiave]
        for fase, (_, chiave) in FASI.items()
        if fase not in gia_fatte and chiave in storico
    ]
    if not validi:
        return None
    # Se manca la stima di una fase, il totale e' una stima minima: lo si dice
    # con "~" e non lo si presenta come un numero esatto.
    return sum(validi)


def inizia_run(
    cache_dir: Path,
    *,
    modalita: str = "run completa",
    totale: int = 4,
) -> dict[str, Any]:
    """Apre il checkpoint della run e annuncia l'eventuale ripresa."""
    precedente = leggi_checkpoint(cache_dir)
    if precedente and precedente.get("stato") in ("in_corso", "interrotta"):
        fase_prima = str(precedente.get("fase_etichetta") or precedente.get("fase") or "sconosciuta")
        log.info(
            "   [Ripresa] La run precedente si era fermata durante la fase '%s': "
            "le fasi gia' salvate in cache vengono riusate.",
            fase_prima,
        )
    adesso = time.time()
    stima = _stima_rimanente(cache_dir, set())
    dati: dict[str, Any] = {
        "stato": "in_corso",
        "modalita": modalita,
        "totale_fasi": int(totale),
        "fase": None,
        "fase_etichetta": None,
        "fase_iniziata": None,
        "tempi": {},
        "stima_rimanente": round(stima, 1) if stima is not None else None,
        "iniziata": adesso,
        "aggiornato": adesso,
    }
    _scrivi_checkpoint(cache_dir, dati)
    return dati


def _aggiorna(cache_dir: Path, dati: dict[str, Any]) -> None:
    dati["aggiornato"] = time.time()
    _scrivi_checkpoint(cache_dir, dati)


def fase_iniziata(
    cache_dir: Path,
    fase: str,
    *,
    indice: int,
    totale: int = 4,
) -> None:
    """Segna l'inizio di una fase e stampa la stima, se disponibile."""
    dati = leggi_checkpoint(cache_dir) or inizia_run(cache_dir, totale=totale)
    etichetta = FASI.get(fase, (fase, ""))[0]
    stima = stima_fase(cache_dir, fase)
    dati.update(
        {
            "stato": "in_corso",
            "fase": fase,
            "fase_etichetta": etichetta,
            "fase_indice": int(indice),
            "totale_fasi": int(totale),
            "fase_iniziata": time.time(),
        }
    )
    _aggiorna(cache_dir, dati)
    coda = f" (stima {format_time(stima)})" if stima is not None else ""
    log.info("   [Avanzamento] Fase %d/%d: %s — in corso%s.", indice, totale, etichetta, coda)


def fase_completata(cache_dir: Path, fase: str, secondi: float) -> None:
    """Salva il tempo della fase e aggiorna la stima che resta."""
    dati = leggi_checkpoint(cache_dir) or inizia_run(cache_dir)
    etichetta = FASI.get(fase, (fase, ""))[0]
    indice = int(dati.get("fase_indice") or 0)
    totale = int(dati.get("totale_fasi") or 4)
    tempi = dati.get("tempi")
    tempi = dict(tempi) if isinstance(tempi, dict) else {}
    secondi_sani = (
        max(0.0, float(secondi))
        if isinstance(secondi, (int, float)) and not isinstance(secondi, bool) and math.isfinite(float(secondi))
        else 0.0
    )
    tempi[fase] = round(secondi_sani, 1)
    rimanente = dati.get("stima_rimanente")
    if isinstance(rimanente, (int, float)) and not isinstance(rimanente, bool):
        rimanente = max(0.0, float(rimanente) - secondi_sani)
    else:
        rimanente = None
    dati.update(
        {
            "fase": None,
            "fase_etichetta": etichetta,
            "tempi": tempi,
            "stima_rimanente": round(rimanente, 1) if rimanente is not None else None,
        }
    )
    _aggiorna(cache_dir, dati)
    coda = f", restano ~{format_time(rimanente)}" if rimanente is not None and rimanente > 0 else ""
    if indice:
        log.info(
            "   [Avanzamento] Fase %d/%d: %s completata in %s%s.",
            indice,
            totale,
            etichetta,
            format_time(secondi_sani),
            coda,
        )
    else:
        log.info(
            "   [Avanzamento] %s completata in %s%s.",
            etichetta,
            format_time(secondi_sani),
            coda,
        )


def run_completata(cache_dir: Path) -> None:
    """Chiude il checkpoint: la run ha raggiunto la sua uscita normale."""
    dati = leggi_checkpoint(cache_dir)
    if not dati or dati.get("stato") == "completata":
        return
    dati["stato"] = "completata"
    dati["fase"] = None
    _aggiorna(cache_dir, dati)


def run_interrotta(cache_dir: Path, motivo: str = "") -> None:
    """Segna l'interruzione (senza toccare un checkpoint gia' completato)."""
    dati = leggi_checkpoint(cache_dir)
    if not dati or dati.get("stato") == "completata":
        return
    dati["stato"] = "interrotta"
    if motivo:
        dati["motivo"] = " ".join(str(motivo).split())[:300]
    _aggiorna(cache_dir, dati)
