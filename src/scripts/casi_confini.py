#!/usr/bin/env python3
"""Casi fissi di regressione per i confini delle slide (senza modelli).

Quattro piccoli casi con trascrizione e confini attesi, presi dai casi reali
che hanno fatto sbagliare l'allineamento:

- ``richiamo``: una slide richiamata piu' tardi non sposta il confine;
- ``conteggio``: "le 13 pagine del documento" non e' un annuncio;
- ``prossima_slide``: "passiamo alla prossima slide" vale l'ultima + 1;
- ``pagina_saltata``: una pagina mai annunciata non riceve un'ancora finta.

Sono deterministici e veloci: girano in CI con i test e anche a mano:

    python src/scripts/casi_confini.py

Esito 0 se tutti i casi sono rispettati, 1 se almeno uno cambia.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import TypedDict

# Deve stare PRIMO: mette la radice del progetto nel sys.path.
from _bootstrap import CODICE

sys.path.insert(0, str(CODICE))

from chunks import Word
from timeline import extract_slide_anchors


class Caso(TypedDict):
    nome: str
    descrizione: str
    total_slides: int
    flow: str
    parole: list[tuple[str, float]]
    attese: dict[int, float]


CASI: list[Caso] = [
    {
        "nome": "richiamo",
        "descrizione": "una slide richiamata piu' tardi non sposta il confine",
        "total_slides": 4,
        "flow": "slide-audio",
        "parole": [
            ("passiamo", 10.0),
            ("alla", 10.2),
            ("slide", 10.3),
            ("due", 10.6),
            ("e", 11.0),
            ("poi", 11.2),
            ("andiamo", 11.4),
            ("avanti", 11.6),
            ("guarda", 60.0),
            ("sempre", 60.2),
            ("slide", 60.4),
            ("due", 60.6),
            ("che", 61.0),
            ("dice", 61.1),
            ("questo", 61.2),
        ],
        "attese": {2: 11.0},
    },
    {
        "nome": "conteggio",
        "descrizione": "il conteggio totale delle pagine non e' un annuncio",
        "total_slides": 13,
        "flow": "slide-audio",
        "parole": [
            ("questa", 30.0),
            ("puntata", 30.3),
            ("copre", 30.6),
            ("le", 30.9),
            ("13", 31.2),
            ("pagine", 31.5),
            ("del", 31.8),
            ("documento", 32.1),
            ("passiamo", 32.4),
            ("alla", 32.7),
            ("pagina", 33.0),
            ("2", 33.3),
        ],
        "attese": {2: 33.3},
    },
    {
        "nome": "prossima_slide",
        "descrizione": "'passiamo alla prossima slide' vale l'ultima + 1",
        "total_slides": 4,
        "flow": "slide-audio",
        "parole": [
            ("passiamo", 30.0),
            ("alla", 30.3),
            ("slide", 30.6),
            ("2", 30.9),
            ("e", 31.2),
            ("ora", 31.5),
            ("passiamo", 31.8),
            ("alla", 32.1),
            ("prossima", 32.4),
            ("slide", 32.7),
        ],
        "attese": {2: 31.2, 3: 32.7},
    },
    {
        "nome": "pagina_saltata",
        "descrizione": "la pagina mai annunciata resta senza ancora",
        "total_slides": 5,
        "flow": "slide-audio",
        "parole": [
            ("passiamo", 30.0),
            ("alla", 30.3),
            ("slide", 30.6),
            ("2", 30.9),
            ("il", 31.2),
            ("dopo", 31.4),
            ("passiamo", 95.0),
            ("alla", 95.3),
            ("slide", 95.6),
            ("4", 95.9),
            ("il", 96.2),
        ],
        "attese": {2: 31.2, 4: 96.2},
    },
]


def _words(parole: Sequence[tuple[str, float]]) -> list[Word]:
    return [{"word": parola, "start": inizio} for parola, inizio in parole]


def verifica_caso(caso: Caso) -> list[str]:
    """Le differenze fra il caso e il risultato di oggi (vuota = OK)."""
    ottenute = extract_slide_anchors(
        _words(caso["parole"]), total_slides=caso["total_slides"], flow=caso["flow"]
    )
    attese = caso["attese"]
    problemi: list[str] = []
    for slide, tempo in sorted(attese.items()):
        if slide not in ottenute:
            problemi.append(f"manca l'ancora della slide {slide} (attesa a {tempo:.2f}s)")
        elif abs(ottenute[slide] - tempo) > 0.05:
            problemi.append(
                f"slide {slide}: ancora a {ottenute[slide]:.2f}s invece di {tempo:.2f}s"
            )
    for slide in sorted(ottenute):
        if slide not in attese:
            problemi.append(
                f"slide {slide}: ancora inattesa a {ottenute[slide]:.2f}s (non deve esistere)"
            )
    return problemi


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    falliti = 0
    for caso in CASI:
        problemi = verifica_caso(caso)
        if problemi:
            falliti += 1
            print(f"NO  {caso['nome']}: {caso['descrizione']}")
            for problema in problemi:
                print(f"      - {problema}")
        else:
            print(f"OK  {caso['nome']}: {caso['descrizione']}")
    if falliti:
        print(f"\n{falliti} casi su {len(CASI)} NON rispettati.")
        return 1
    print(f"\nTutti i {len(CASI)} casi fissi sono rispettati.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
