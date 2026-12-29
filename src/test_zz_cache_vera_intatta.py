#!/usr/bin/env python3
"""Guardia di fine suite: la cache vera, la radice e lo stato di ripresa non cambiano.

`test_00_isolamento_suite.py` sposta la cache della suite in una cartella
temporanea. Questa guardia verifica il RISULTATO, non la teoria: prende una
firma di `.cache/` e dei file di primo livello del progetto all'import di
questo modulo (che, per il nome ``test_zz_...``, avviene dopo tutti gli altri e
prima che qualsiasi test giri) e la confronta quando il test viene eseguito,
cioe' alla fine. Lo stato di ripresa, invece, deve essere quello pulito:
nessun test deve lasciare attaccato al thread un punto di ripresa.

Se un test scrive nella cache vera o nella radice, o lascia lo stato di ripresa
sporco, qui si vede subito: il nome del file o il valore cambiato finisce nel
messaggio d'errore.
"""

from __future__ import annotations

import unittest
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
CACHE_VERA = RADICE / ".cache"

# Cartelle di primo livello che non sono "materiale del progetto": non le
# guardiamo (cambiano per motivi loro: git, venv, cache degli strumenti).
_ESCLUSE = frozenset({".git", ".venv", ".cache", ".freebuff", "__pycache__"})


def _firma(
    cartella: Path, escluse: frozenset[str] = frozenset(), solo_file: bool = False
) -> dict[str, tuple[int, int]]:
    """nome -> (dimensione, mtime_ns) per le voci di primo livello.

    Per una cartella la dimensione non ha senso: si usa -1 (cio' che conta e'
    che il nome ci sia ancora).
    """
    firma: dict[str, tuple[int, int]] = {}
    try:
        voci = list(cartella.iterdir())
    except OSError:
        return firma
    for voce in voci:
        if voce.name in escluse:
            continue
        try:
            if solo_file and not voce.is_file():
                continue
            stato = voce.lstat()
        except OSError:
            continue
        firma[voce.name] = (stato.st_size if voce.is_file() else -1, stato.st_mtime_ns)
    return firma


_FIRMA_CACHE = _firma(CACHE_VERA)
_FIRMA_RADICE = _firma(RADICE, _ESCLUSE | {".env"}, solo_file=True)


def _differenze(prima: dict[str, tuple[int, int]], dopo: dict[str, tuple[int, int]]) -> list[str]:
    righe: list[str] = []
    for nome in sorted(set(prima) - set(dopo)):
        righe.append(f"rimosso: {nome}")
    for nome in sorted(set(dopo) - set(prima)):
        righe.append(f"creato: {nome}")
    for nome in sorted(set(prima) & set(dopo)):
        if prima[nome] != dopo[nome]:
            righe.append(f"modificato: {nome} ({prima[nome]} -> {dopo[nome]})")
    return righe


# Lo stato di un thread senza ripresa: attributo mai scritto o azzerato
# valgono lo stesso, quindi si normalizza a 0.0/None.
_STATO_PULITO = {
    "coperto": 0.0,
    "coperto_iniziale": 0.0,
    "firma_inizio": None,
    "firma_audio": None,
}


def _stato_ripresa() -> dict[str, object]:
    """Lo stato thread-local della ripresa, come lo vede il thread dei test."""
    from transcription import _STATO_RIPRESA

    return {
        "coperto": float(getattr(_STATO_RIPRESA, "coperto", 0.0) or 0.0),
        "coperto_iniziale": float(getattr(_STATO_RIPRESA, "coperto_iniziale", 0.0) or 0.0),
        "firma_inizio": getattr(_STATO_RIPRESA, "firma_inizio", None),
        "firma_audio": getattr(_STATO_RIPRESA, "firma_audio", None),
    }


class TestStatoRipresaPulito(unittest.TestCase):
    def test_nessun_test_lascia_lo_stato_di_ripresa_al_thread(self) -> None:
        attuale = _stato_ripresa()
        self.assertEqual(
            attuale,
            _STATO_PULITO,
            "un test ha lasciato lo stato di ripresa attaccato al thread: "
            f"{attuale} invece di {_STATO_PULITO}. "
            "Ogni test che chiama _prepara_ripresa o scrive _STATO_RIPRESA "
            "deve aggiungere self.addCleanup(transcription.azzera_ripresa).",
        )


class TestCacheVeraIntatta(unittest.TestCase):
    def test_la_cache_del_progetto_non_e_stata_toccata(self) -> None:
        differenze = _differenze(_FIRMA_CACHE, _firma(CACHE_VERA))
        self.assertEqual(
            differenze,
            [],
            "la suite ha scritto nella cache vera del progetto:\n"
            + "\n".join(differenze)
            + "\nOgni test deve usare una cache temporanea (vedi aiuti_test).",
        )

    def test_la_radice_del_progetto_non_e_stata_toccata(self) -> None:
        differenze = _differenze(_FIRMA_RADICE, _firma(RADICE, _ESCLUSE | {".env"}, solo_file=True))
        self.assertEqual(
            differenze,
            [],
            "la suite ha scritto nella cartella del progetto:\n" + "\n".join(differenze),
        )


if __name__ == "__main__":
    unittest.main()
