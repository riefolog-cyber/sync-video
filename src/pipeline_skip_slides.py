#!/usr/bin/env python3
"""Filtro delle slide da non mostrare (--skip-slides).

Estratto da main.py (P2). Sostituisce ogni slide saltata con la precedente
valida (o la successiva, se la saltata e' la prima), riallinea i file
immagine e aggiorna veredetti e segmenti del report.
"""

from __future__ import annotations

from collections.abc import Sequence

from config import log
from pipeline_verifica import _build_sync_report


def insieme_skip(skip_slides: str) -> set[int]:
    """Numeri validi da ``--skip-slides`` (solo cifre ASCII)."""
    fuori: set[int] = set()
    for grezzo in skip_slides.split(","):
        token = grezzo.strip()
        if token.isascii() and token.isdigit():
            fuori.add(int(token))
    return fuori


def applica_skip_slides(
    skip_slides: str,
    skip_set: set[int],
    slide_ids: list[int],
    slide_files: list[str],
    total_slides: int,
    durations: Sequence[float],
    total_duration: float,
    verdicts: dict[int, str],
    sync_report: dict[str, object],
) -> list[str]:
    """Applica ``--skip-slides`` in place su ``slide_ids``, ``verdicts`` e
    ``sync_report``. Restituisce ``slide_files`` riallineata alla sequenza
    mostrata (la stessa lista se non cambia nulla).
    """
    token_slide = [x.strip() for x in skip_slides.split(",")]
    non_validi = [x for x in token_slide if not (x.isascii() and x.isdigit())]
    if non_validi:
        # Prima venivano ignorati in silenzio: `--skip-slides 4,abc,9`
        # applicava 4 e 9 senza dire niente, e chi aveva sbagliato a
        # scrivere il numero credeva di aver saltato anche quell'altro.
        log.warning(
            "   [Skip] Token non validi ignorati in --skip-slides: %s "
            "(attesi numeri di slide separati da virgole).",
            ", ".join(repr(x) for x in non_validi),
        )
    # `skip_set` e' gia' stato calcolato prima dei gate strict-sync.
    if skip_set:
        replaced: dict[int, int] = {}
        posizioni_cambiate: set[int] = set()
        for i, s in enumerate(slide_ids):
            if s not in skip_set:
                continue
            # Slide precedente valida (non saltata): l'ultima mostrata
            # prima di questa. Se non esiste (slide 1 saltata), la
            # successiva valida.
            prev = next((j for j in range(s - 1, 0, -1) if j not in skip_set), None)
            if prev is None:
                prev = next(
                    (j for j in range(s + 1, total_slides + 1) if j not in skip_set),
                    s,
                )
            slide_ids[i] = prev
            replaced[s] = prev
            posizioni_cambiate.add(i)
        if replaced:
            # Riallinea i file immagine alla nuova sequenza (slide_files
            # è ancora la lista completa 1..N).
            slide_files = [slide_files[s - 1] for s in slide_ids]
            log.info(
                "   [Skip] Slide non mostrate: %s (segmenti mostrano la slide precedente valida).",
                ", ".join(f"{s}->{p}" for s, p in sorted(replaced.items())),
            )
        if posizioni_cambiate:
            # L'artefatto deve descrivere il video che verrà generato:
            # qui la sequenza mostrata è cambiata, e un verdetto
            # calcolato sulla slide saltata non vale più per la
            # posizione che ora mostra la precedente.
            for pos in posizioni_cambiate:
                verdicts.pop(pos, None)
            sync_report["segments"] = _build_sync_report(
                durations, slide_ids, total_duration, verdicts
            )["segments"]
    return slide_files
