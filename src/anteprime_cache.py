#!/usr/bin/env python3
"""Validazione unica delle anteprime delle slide.

La pagina del riepilogo riceve le anteprime dall'HTML e dalla cache
``anteprime_slide``. Entrambi sono dati su disco o dal report, quindi ogni
valore si valida prima dell'uso. Le regole vivono qui, in un modulo senza
dipendenze pesanti, così ``pipeline_verifica`` e ``riepilogo`` applicano lo
stesso controllo.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

# Stessa forma che il generatore produce: JPEG (o PNG) in data URI base64.
ANTEPRIMA_RE = re.compile(r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=]+")
ANTEPRIMA_MAX_LEN = 200_000


def dato_anteprima_valido(dato: object) -> bool:
    """True se ``dato`` è un data URI immagine ammesso, non troppo lungo."""
    return (
        isinstance(dato, str)
        and len(dato) <= ANTEPRIMA_MAX_LEN
        and ANTEPRIMA_RE.fullmatch(dato) is not None
    )


def anteprime_valide(valore: object) -> dict[int, str]:
    """Solo anteprime ``data:image/...;base64`` con chiave intera positiva."""
    if not isinstance(valore, Mapping):
        return {}
    fuori: dict[int, str] = {}
    for chiave, dato in valore.items():
        if isinstance(chiave, bool):
            continue
        if isinstance(chiave, int):
            numero = chiave
        elif isinstance(chiave, str):
            testo = chiave.strip()
            if not (testo.isascii() and testo.isdigit()):
                continue
            numero = int(testo)
        else:
            continue
        if numero <= 0:
            continue
        if dato_anteprima_valido(dato):
            fuori[numero] = dato
    return fuori


def riusabili_da_cache(dati: object) -> dict[str, tuple[int, int, str]]:
    """Anteprime riusabili lette dalla cache ``anteprime_slide``.

    La cache è un file su disco: ogni campo si valida prima di usarlo. Una
    forma vecchia o corrotta (manca ``fonti``, firma non numerica, dato non
    valido) si ignora del tutto e si ricalcola, senza far fallire la run.
    La firma è ``(byte, mtime_ns)`` del file della slide.
    """
    if not isinstance(dati, Mapping):
        return {}
    mini = dati.get("anteprime")
    fonti = dati.get("fonti")
    if not isinstance(mini, Mapping) or not isinstance(fonti, Mapping):
        return {}
    riusabili: dict[str, tuple[int, int, str]] = {}
    for chiave, firma in fonti.items():
        dato = mini.get(chiave)
        if (
            dato_anteprima_valido(dato)
            and isinstance(firma, list)
            and len(firma) == 2
            and all(
                isinstance(valore, int) and not isinstance(valore, bool)
                for valore in firma
            )
        ):
            riusabili[str(chiave)] = (firma[0], firma[1], str(dato))
    return riusabili
