#!/usr/bin/env python3
"""Confronta due report di run e mostra le slide il cui confine si e' mosso.

Perche' esiste: la run del 27/12 si e' "sfasata verso la 9 o la 10" e
accorgersene ha richiesto guardare il video. Il dato c'era gia' nei due
`sync_report.json`, ma nessuno li metteva uno accanto all'altro. Questo
script legge i due file e stampa, slide per slide, di quanto si e' spostato
l'inizio e cosa ha deciso il raffinamento.

Uso (dalla radice del progetto):

    python src/scripts/confronta_run.py vecchio.json nuovo.json

Senza argomenti confronta `.cache/sync_report_precedente.json` con
`.cache/sync_report.json`. Lo snapshot "precedente" a volte e' il marcatore di
una run interrotta (senza segmenti): in quel caso lo script lo dice e si
ferma; basta passare due report completi.

Solo lettura: non scrive e non tocca la cache.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

RADICE = Path(__file__).resolve().parent.parent.parent
PRECEDENTE = RADICE / ".cache" / "sync_report_precedente.json"
CORRENTE = RADICE / ".cache" / "sync_report.json"

# Sotto questa differenza (secondi) lo spostamento e' arrotondamento, non un
# cambio di confine: non vale la pena mostrarlo come "mosso".
SOGLIA_SECONDI = 1.0


def _numero(valore: object) -> float | None:
    if isinstance(valore, bool) or not isinstance(valore, (int, float)):
        return None
    numero = float(valore)
    return numero if numero == numero and abs(numero) != float("inf") else None


def _intero(valore: object) -> int | None:
    """Intero da un JSON sporco, oppure None se non e' un numero."""
    if isinstance(valore, bool) or not isinstance(valore, (int, str)):
        return None
    try:
        return int(valore)
    except (TypeError, ValueError):
        return None


def _secondi(secondi: float) -> str:
    interi = round(abs(secondi))
    ore, resto = divmod(interi, 3600)
    minuti, sec = divmod(resto, 60)
    if ore:
        return f"{ore}:{minuti:02d}:{sec:02d}"
    return f"{minuti:02d}:{sec:02d}"


def _inizi(report: dict[str, Any]) -> dict[int, float]:
    """Slide -> inizio in secondi, dai segmenti del report."""
    inizi: dict[int, float] = {}
    segmenti = report.get("segments")
    if not isinstance(segmenti, list):
        return inizi
    for seg in segmenti:
        if not isinstance(seg, dict):
            continue
        slide = _intero(seg.get("slide"))
        if slide is None:
            continue
        inizio = _numero(seg.get("start"))
        if inizio is not None and slide > 0:
            inizi[slide] = inizio
    return inizi


def _decisioni(report: dict[str, Any]) -> dict[int, str]:
    """Slide -> decisione del raffinamento (l'ultima registrata per la slide)."""
    fuori: dict[int, str] = {}
    voci = report.get("refine")
    if isinstance(voci, dict):
        voci = list(voci.values())
    if not isinstance(voci, list):
        return fuori
    for valore in voci:
        if not isinstance(valore, dict):
            continue
        slide = _intero(valore.get("slide"))
        if slide is None:
            continue
        fuori[slide] = str(valore.get("decision") or "")
    return fuori


def _leggi(percorso: Path) -> dict[str, Any]:
    try:
        dati = json.loads(percorso.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"Non riesco a leggere {percorso}: {e}") from e
    if not isinstance(dati, dict):
        raise SystemExit(f"{percorso} non contiene un report (oggetto JSON).")
    return dati


def confronta(vecchio: dict[str, Any], nuovo: dict[str, Any]) -> list[str]:
    """Righe da stampare: una per slide il cui inizio si e' mosso."""
    prima = _inizi(vecchio)
    dopo = _inizi(nuovo)
    decisioni_prima = _decisioni(vecchio)
    decisioni_dopo = _decisioni(nuovo)
    righe: list[str] = []
    for slide in sorted(set(prima) | set(dopo)):
        a = prima.get(slide)
        b = dopo.get(slide)
        if a is None or b is None:
            verso = "compare" if a is None else "sparisce"
            righe.append(f"  slide {slide:>2}: {verso} nella run nuova")
            continue
        delta = b - a
        if abs(delta) < SOGLIA_SECONDI:
            continue
        verso = "prima" if delta < 0 else "dopo"
        decisione = decisioni_dopo.get(slide) or decisioni_prima.get(slide) or ""
        # Lo scarto in secondi, non in mm:ss: "00:08" si legge come otto minuti.
        righe.append(
            f"  slide {slide:>2}: {_secondi(a)} -> {_secondi(b)}  "
            f"({abs(delta):.1f}s {verso})"
            + (f"  [{decisione}]" if decisione else "")
        )
    return righe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Confronta due sync_report.json e mostra i confini che si sono mossi."
    )
    parser.add_argument("vecchio", nargs="?", type=Path, default=PRECEDENTE)
    parser.add_argument("nuovo", nargs="?", type=Path, default=CORRENTE)
    args = parser.parse_args(argv)

    vecchio = _leggi(args.vecchio)
    nuovo = _leggi(args.nuovo)
    for percorso, report in ((args.vecchio, vecchio), (args.nuovo, nuovo)):
        segmenti = report.get("segments")
        if not isinstance(segmenti, list) or not segmenti:
            # Un report senza segmenti (o con la lista vuota) e' il marcatore
            # di una run interrotta (`motivo_interruzione`), non una timeline
            # con cui confrontarsi. Senza il controllo sulla lista vuota due
            # abort si "confrontavano" e lo script diceva che la timeline era
            # la stessa: una risposta sbagliata, non una risposta mancante.
            raise SystemExit(
                f"{percorso} non contiene segmenti: e' il marcatore di una run "
                "interrotta, non un report di timeline."
            )
    righe = confronta(vecchio, nuovo)
    print(f"Vecchio: {args.vecchio}")
    print(f"Nuovo:   {args.nuovo}")
    if not righe:
        print(
            f"Nessun confine si e' spostato di {SOGLIA_SECONDI:.0f}s o piu': "
            "le due run hanno la stessa timeline."
        )
        return 0
    print(f"\nConfini spostati ({len(righe)}):")
    for riga in righe:
        print(riga)
    return 0


if __name__ == "__main__":
    sys.exit(main())
