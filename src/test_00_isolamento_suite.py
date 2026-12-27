#!/usr/bin/env python3
"""Isola l'intera suite dalla cache vera del progetto.

Perche' esiste: la suite e' fatta di test isolati uno per uno (ognuno sposta la
propria `CACHE_DIR`), ma un test nuovo che dimentica di farlo scrive nella cache
dell'utente. E' successo davvero: la suite ha sovrascritto `sync_report.json` di
una run vera (3617 -> 83 byte) e ha cambiato i file di trascrizione in `.cache/`,
cioe' il lavoro di minuti di Whisper.

Come funziona: `unittest discover` importa i moduli in ordine alfabetico, quindi
questo file (``test_00_...``) e' il PRIMO. Qui si imposta
``SYNC_VIDEO_CACHE_DIR`` su una cartella temporanea prima che qualsiasi altro
test importi `config`: tutti i moduli che leggono la cache all'import
(`config`, `hardware`, `main`, `pipeline_cache`, `transcription`, ...) trovano
la cartella temporanea. La cartella si cancella alla fine del processo.

Se la variabile e' gia' impostata a una cartella diversa (uno script che lancia
la suite), si rispetta: il punto e' non finire in `.cache/` del progetto, non
imporre un percorso.

La guardia che verifica il risultato e' in ``test_zz_cache_vera_intatta.py``.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import unittest
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
CACHE_VERA = (RADICE / ".cache").resolve()

_richiesta = os.environ.get("SYNC_VIDEO_CACHE_DIR", "").strip()
if not _richiesta or Path(_richiesta).expanduser().resolve() == CACHE_VERA:
    _richiesta = tempfile.mkdtemp(prefix="sync-video-suite-cache-")
    os.environ["SYNC_VIDEO_CACHE_DIR"] = _richiesta
    # La cartella temporanea non deve restare dopo la suite (una per run).
    atexit.register(shutil.rmtree, _richiesta, ignore_errors=True)

# Import dopo l'ambiente, di proposito: config legge CACHE_DIR all'import.
import config  # noqa: E402

CACHE_SUITE = Path(config.CACHE_DIR).resolve()


class TestSuiteIsolata(unittest.TestCase):
    """La suite gira su una cache temporanea, non su quella dell'utente."""

    def setUp(self) -> None:
        # Se un altro modulo (es. `python -m unittest test_docs test_00_...`) ha
        # gia' importato `config`, la variabile impostata qui arriva troppo
        # tardi e la cache resta quella vera: l'isolamento non e' applicabile a
        # questo processo. Meglio dirlo che far fallire un run parziale.
        if Path(config.CACHE_DIR).resolve() == CACHE_VERA:
            self.skipTest(
                "config era gia' stato importato prima di questo modulo: "
                "esegui la suite completa con `unittest discover -s src`"
            )

    def test_la_cache_della_suite_non_e_quella_del_progetto(self) -> None:
        import hardware

        self.assertNotEqual(CACHE_SUITE, CACHE_VERA)
        self.assertEqual(Path(hardware.CACHE_DIR).resolve(), CACHE_SUITE)

    def test_la_cartella_della_suite_e_scrivibile(self) -> None:
        prova = CACHE_SUITE / "sonde_suite.txt"
        prova.write_text("ok", encoding="utf-8")
        self.assertTrue(prova.exists())
        prova.unlink()


if __name__ == "__main__":
    unittest.main()
