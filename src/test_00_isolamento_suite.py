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

Una suite PARZIALE (`python -m unittest test_x`) non importa questo modulo: li'
la cache la sceglie `config._cache_della_run`, che vede `unittest` caricato e
usa una temporanea. I test di `TestSuiteParziale` lo verificano in un processo
figlio, che e' l'unico modo di provare l'avvio da zero.

Secondo compito: tenere i temporanei FUORI dalla radice. Quando la cartella
temporanea di sistema non e' utilizzabile, `tempfile` ripiega sulla cartella di
lavoro, e i test che creano cartelle temporanee (`sync_zone_*`, `ripresa_*`) le
lasciavano nel progetto invece che sparire a fine test. La cartella di lavoro e'
scrivibile, quindi il segnale del problema non e' una scrittura fallita: e'
`tempfile.gettempdir()` DENTRO il progetto.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
CACHE_VERA = RADICE / ".cache"
# Ripiego per i temporanei, quando quelli di sistema non vanno. Sta nella radice
# per necessita': su questa macchina creare cartelle fuori dal progetto resta
# appeso (filtro antivirus). Il nome comincia con "tmp", quindi `.gitignore`
# (`tmp*/`) lo copre, e la cartella sparisce a fine processo.
TEMP_SUITE = RADICE / "tmp-suite"


def _prepara_temp() -> None:
    """Sposta i temporanei in `tmp-suite/` se `tempfile` e' finito nel progetto.

    `tempfile.tempdir` va impostato a mano: `gettempdir()` mette in cache la
    prima risposta e non rilegge TEMP.
    """
    if not Path(tempfile.gettempdir()).resolve().is_relative_to(RADICE):
        return
    TEMP_SUITE.mkdir(exist_ok=True)
    os.environ["TMPDIR"] = os.environ["TEMP"] = os.environ["TMP"] = str(TEMP_SUITE)
    tempfile.tempdir = str(TEMP_SUITE)
    atexit.register(shutil.rmtree, str(TEMP_SUITE), ignore_errors=True)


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

    def test_i_temporanei_non_stanno_nel_progetto(self) -> None:
        # Il ripiego di `tempfile` sulla cartella di lavoro e' proprio quello
        # che lasciava `sync_zone_*` e `ripresa_*` nella radice del progetto.
        attuale = Path(tempfile.gettempdir()).resolve()
        self.assertTrue(
            attuale == TEMP_SUITE or not attuale.is_relative_to(RADICE),
            f"tempfile usa {attuale}: i temporanei dei test finirebbero nel progetto",
        )

    def test_la_cartella_di_ripiego_e_ignorata_da_git(self) -> None:
        # Se non lo fosse, ogni suite lascerebbe decine di file non tracciati.
        ignore = (RADICE / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("tmp*/", ignore)


class TestSuiteParziale(unittest.TestCase):
    """Anche `python -m unittest test_x` deve girare su una cache temporanea.

    In quel caso questo modulo non viene importato, quindi la cache la sceglie
    `config._cache_della_run`: vede `unittest` caricato e usa una temporanea.
    """

    def _senza_variabile(self) -> dict[str, str]:
        ambiente = dict(os.environ)
        ambiente.pop("SYNC_VIDEO_CACHE_DIR", None)
        return ambiente

    def _cache_di_un_figlio(self, *preludio: str) -> Path:
        codice = "; ".join([*preludio, "import config", "print(config.CACHE_DIR)"])
        esito = subprocess.run(
            [sys.executable, "-c", codice],
            cwd=str(Path(__file__).resolve().parent),
            env=self._senza_variabile(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(esito.returncode, 0, esito.stderr[-2000:])
        return Path(esito.stdout.strip().splitlines()[-1])

    def test_un_solo_modulo_usa_una_cache_temporanea(self) -> None:
        # Non si controlla DOVE sia (se la cartella di sistema non va, il
        # ripiego la mette in tmp-suite/): conta che non sia quella vera.
        cartella = self._cache_di_un_figlio("import unittest")
        self.assertNotEqual(cartella.resolve(), CACHE_VERA)

    def test_la_cache_temporanea_sparisce_a_fine_processo(self) -> None:
        cartella = self._cache_di_un_figlio("import unittest")
        self.assertFalse(cartella.exists(), "la cache temporanea del figlio e' rimasta")

    def test_una_run_vera_resta_sulla_cache_del_progetto(self) -> None:
        # Il ripiego non deve scattare per il programma: solo per i test.
        cartella = self._cache_di_un_figlio()
        self.assertEqual(cartella.resolve(), CACHE_VERA)


if __name__ == "__main__":
    unittest.main()
