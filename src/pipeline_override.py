#!/usr/bin/env python3
"""Correzioni manuali della timeline dentro la fase di sincronizzazione.

Estratto da main.py (P2). Applica ``--fix-slide`` e ``timeline_override.json``
alla timeline, con validazione stretta e note per il report. Il percorso del
file e l'abort arrivano come parametri, cosi' i patch su main.* restano validi.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NoReturn

from config import log
from timeline_override import (
    aggiorna_file,
    applica_override,
    fissaggi_da_voci,
    leggi_override,
    override_su_ancore,
)


def applica_correzioni_timeline(
    args: Any,
    timeline: dict[int, float],
    total_duration: float,
    min_slide_seconds: float,
    semantic_anchors: Mapping[int, float],
    sync_notes: dict[str, object],
    *,
    percorso_override: Callable[[str, Path], Path],
    abort: Callable[[str], NoReturn],
) -> dict[int, float]:
    """Applica le correzioni manuali e torna la timeline aggiornata.

    Le correzioni sono applicate DOPO il pavimento: e' l'utente che decide,
    e il pavimento non deve poterle spostare di nuovo. Validazione stretta:
    un override incoerente viene rifiutato, non aggiustato.
    """
    _indicato = getattr(args, "timeline_override", "") or ""
    _op = percorso_override(_indicato, Path(args.output_video))
    _fix = getattr(args, "fix_slide", None) or []
    if _fix:
        # La correzione da riga di comando e quella scritta a mano sono lo
        # stesso file, una non cancella l'altra. MA il file va scritto solo
        # DOPO la validazione: un override invalido salvato qui verrebbe
        # riletto a ogni avvio successivo, bloccando tutte le run future.
        try:
            fissaggi = fissaggi_da_voci(_fix)
        except ValueError as e:
            abort(f"--fix-slide non valido: {e}")
        try:
            esistenti = leggi_override(_op) if _op.exists() else {}
            da_validare = dict(esistenti)
            da_validare.update(fissaggi)
            # Stessa validazione che si fa piu' giu' sul file letto: la
            # timeline passata e' una copia, applica_override non la tocca.
            applica_override(
                timeline, da_validare, total_duration, min_slide_seconds
            )
        except ValueError as e:
            abort(
                f"--fix-slide non applicabile ({_op.name}): {e}. "
                "Il file di override non e' stato modificato."
            )
        nel_file = aggiorna_file(_op, fissaggi)
        log.info(
            "   --fix-slide: %d correzioni scritte in %s (%d nel file).",
            len(fissaggi),
            _op.name,
            len(nel_file),
        )
        sync_notes["fix_slide"] = {
            "file": _op.name,
            "slides": sorted(fissaggi),
            "total": len(nel_file),
        }
    if _indicato and not _op.exists():
        # Un override ignorato in silenzio sembra applicato.
        log.warning(
            "   Override indicato ma non trovato: %s (nessuna correzione applicata).",
            _op,
        )
    if _op.exists():
        try:
            timeline, mosse_override = applica_override(
                timeline,
                leggi_override(_op),
                total_duration,
                min_slide_seconds,
            )
        except ValueError as e:
            abort(f"Timeline override non valido ({_op.name}): {e}")
        if mosse_override:
            su_ancore = override_su_ancore(mosse_override, semantic_anchors)
            log.info(
                "   Timeline override (%s): %d confini spostati a mano (%s).",
                _op.name,
                len(mosse_override),
                ", ".join(
                    f"slide {s}: {a:.1f}->{b:.1f}s" for s, a, b in mosse_override
                ),
            )
            if su_ancore:
                # Permesso, ma non silenzioso: il video non seguira' piu'
                # il timestamp che lo speaker ha annunciato.
                log.warning(
                    "\n   [Avviso] Override su slide con un'ancora pronunciata "
                    "(%s): il video non seguira' quel timestamp.\n",
                    ", ".join(str(s) for s in su_ancore),
                )
            sync_notes["timeline_override"] = {
                "file": _op.name,
                "moved": [
                    {"slide": s, "before": round(a, 3), "after": round(b, 3)}
                    for s, a, b in mosse_override
                ],
                "over_anchors": su_ancore,
            }
    return timeline
