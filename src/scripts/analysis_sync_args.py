#!/usr/bin/env python3
"""Parsing dell'argomento ``--video`` di ``analysis_sync.py``.

Sta in un modulo a parte (senza effetti all'import) per poterlo verificare
senza lanciare lo script, che a sua volta esce con SystemExit se la cache o il
video mancano. Accetta sia ``--video percorso`` sia ``--video=percorso``, come
argparse: la seconda forma veniva ignorata e faceva analizzare il video di
default, con un falso esito positivo se quel file esisteva.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path


def video_da_argv(argv: Sequence[str], default: Path) -> Path:
    """Restituisce il video da verificare, o solleva ValueError se non valido."""
    arg = next((a for a in argv if a == "--video" or a.startswith("--video=")), None)
    if arg is None:
        return default
    if arg.startswith("--video="):
        valore = arg.split("=", 1)[1]
    else:
        indice = list(argv).index("--video")
        valore = argv[indice + 1] if indice + 1 < len(argv) else ""
    if not valore or valore.startswith("-"):
        raise ValueError("--video richiede un percorso (es. --video lezione.mp4).")
    return Path(valore)
