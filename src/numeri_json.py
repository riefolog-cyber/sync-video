#!/usr/bin/env python3
"""Conversioni numeriche sicure per dati JSON sporchi.

Un unico punto per leggere numeri da cache/report/trascrizioni: qui si
rifiutano bool, NaN/Infinity e interi enormi che fanno overflow in
``float()``. Nessuna dipendenza esterna (solo stdlib), cosi' il modulo e'
importabile anche da ``hardware.py`` senza creare cicli.
"""

from __future__ import annotations

import math


def numero_finito(valore: object, *, stringhe: bool = False) -> float | None:
    """Ritorna ``float(valore)`` solo se e' un numero finito, altrimenti ``None``.

    - ``bool`` e' escluso (e' un ``int`` in Python).
    - ``NaN`` e ``Infinity`` sono rifiutati.
    - Interi enormi che non stanno in un float (``OverflowError``) sono rifiutati.
    - Con ``stringhe=True`` accetta anche stringhe numeriche (es. ``"0.5"``).
    """
    if isinstance(valore, bool):
        return None
    if isinstance(valore, (int, float)):
        try:
            numero = float(valore)
        except OverflowError:
            return None
        return numero if math.isfinite(numero) else None
    if stringhe and isinstance(valore, str):
        try:
            numero = float(valore)
        except (TypeError, ValueError, OverflowError):
            return None
        return numero if math.isfinite(numero) else None
    return None


def intero_sicuro(valore: object, default: int = 0, *, stringhe: bool = False) -> int:
    """Intero da un valore JSON sporco, o ``default`` se non e' usabile.

    Usa ``numero_finito`` per scartare bool, non-finiti e overflow; poi
    converte a ``int``. ``default`` resta il valore di ripiego (compatibile
    con i chiamanti storici).
    """
    numero = numero_finito(valore, stringhe=stringhe)
    if numero is None:
        return default
    try:
        return int(numero)
    except (OverflowError, ValueError):
        return default


def float_sicuro(valore: object, default: float = 0.0, *, stringhe: bool = False) -> float:
    """Float finito da un valore JSON sporco, o ``default`` se non e' usabile."""
    numero = numero_finito(valore, stringhe=stringhe)
    return default if numero is None else numero
