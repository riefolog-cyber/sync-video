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

Secondo compito: tenere i temporanei FUORI dal progetto. Quando la cartella
temporanea di sistema non e' utilizzabile, `tempfile` ripiega sulla cartella di
lavoro, e i test che creano cartelle temporanee (`sync_zone_*`, `ripresa_*`,
`tmp*`) le lasciavano nella radice del progetto invece che sparire a fine test.
La cartella di lavoro e' scrivibile, quindi una sonda sulla sola scrittura non
basta: il segnale che qualcosa non va e' `tempfile.gettempdir()` DENTRO il
progetto.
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
# Dove finiscono i temporanei quando quelli di sistema non vanno. Nella radice
# per necessita': creare cartelle fuori dal progetto, su questa macchina, resta
# appeso (filtro antivirus). Il nome comincia con "tmp", quindi `.gitignore`
# (`tmp*/`) lo copre, e la cartella sparisce a fine processo.
TEMP_RIPIEGO = (RADICE / "tmp-suite").resolve()


def temp_in_progetto(cartella: str | Path) -> bool:
    """True se ``cartella`` sta dentro il progetto.

    E' il sintomo da correggere: se `tempfile` sceglie una cartella del
    progetto (tipicamente la cartella di lavoro, quando TEMP non e'
    utilizzabile) i temporanei dei test restano li' e sporcano il repository.
    """
    try:
        return Path(cartella).resolve().is_relative_to(RADICE)
    except OSError:
        return False


def _prepara_temp() -> None:
    """Sposta la cartella temporanea fuori dalla radice, se `tempfile` ci e' finito.

    Un solo ripiego, `tmp-suite` nella radice (ignorata da git) e cancellata a
    fine processo. Non si prova la cartella temporanea standard del profilo: su
    una macchina con un filtro antivirus che blocca quella cartella, un
    `mkdtemp` li' resta appeso per minuti (verificato: la suite non partiva
    piu'), mentre dentro il progetto la creazione e' immediata.

    `tempfile.tempdir` va impostato a mano: `gettempdir()` mette in cache la
    prima risposta e non rilegge TEMP.
    """
    if not temp_in_progetto(tempfile.gettempdir()):
        return
    try:
        TEMP_RIPIEGO.mkdir(parents=True, exist_ok=True)
    except OSError:
        return  # niente ripiego: i test diranno cosa non va
    os.environ["TEMP"] = os.environ["TMP"] = str(TEMP_RIPIEGO)
    os.environ.pop("TMPDIR", None)
    tempfile.tempdir = str(TEMP_RIPIEGO)
    atexit.register(shutil.rmtree, str(TEMP_RIPIEGO), ignore_errors=True)


_prepara_temp()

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

    def test_la_cartella_temporanea_non_e_quella_del_progetto(self) -> None:
        # Il ripiego di `tempfile` sulla cartella di lavoro e' proprio quello
        # che lasciava `sync_zone_*` e `ripresa_*` nella radice del progetto.
        attuale = Path(tempfile.gettempdir()).resolve()
        self.assertTrue(
            attuale == TEMP_RIPIEGO or not attuale.is_relative_to(RADICE),
            f"tempfile usa {attuale}: i temporanei dei test finirebbero nel progetto",
        )


class TestTempInProgetto(unittest.TestCase):
    """Il sintomo che questo file corregge prima che parta la suite."""

    def test_la_radice_e_nel_progetto(self) -> None:
        self.assertTrue(temp_in_progetto(RADICE))

    def test_una_sottocartella_e_nel_progetto(self) -> None:
        self.assertTrue(temp_in_progetto(RADICE / "src"))

    def test_una_cartella_fuori_non_e_nel_progetto(self) -> None:
        self.assertFalse(temp_in_progetto(RADICE.parent))

    def test_una_cartella_inesistente_fuori_non_e_nel_progetto(self) -> None:
        self.assertFalse(temp_in_progetto(RADICE.parent / "mai-vista"))


if __name__ == "__main__":
    unittest.main()
