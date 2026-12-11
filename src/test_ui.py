#!/usr/bin/env python3
"""Il tema di console: geometria fissa e niente ANSI fuori da un terminale.

Il tema e' puro testo, quindi i test possono verificarlo senza un terminale
vero: quello che conta e' che il riquadro resti allineato (anche con i colori)
e che un log rediretto su file non contenga codici ESC.

Esegui con: python -m unittest test_ui -v
"""

from __future__ import annotations

import logging
import os
import unittest
from unittest import mock

import config
import ui


class _TerminaleFinto:
    """Uno stdout che dice di essere un terminale (isatty True)."""

    def isatty(self) -> bool:
        return True

    def write(self, testo: str) -> int:
        return len(testo)

    def flush(self) -> None:
        return


class TestColori(unittest.TestCase):
    def test_senza_terminale_niente_ansi(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            self.assertEqual(ui.colora("ciao", ui.CIANO), "ciao")

    def test_terminale_vero_mette_e_toglie(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=True):
            self.assertEqual(ui.colora("ciao", ui.CIANO), ui.CIANO + "ciao" + ui.RESET)

    def test_no_color_spegne(self) -> None:
        with (
            mock.patch.dict(os.environ, {"NO_COLOR": "1"}, clear=False),
            mock.patch.object(ui.sys, "stdout", _TerminaleFinto()),
            mock.patch.object(ui, "_abilita_vt_su_windows"),
        ):
            self.assertFalse(ui.colori_attivi())

    def test_output_rediretto_spegne(self) -> None:
        """Il caso dei test e dei log su file: nessun ESC nel testo."""
        import io

        with (
            mock.patch.dict(os.environ, {"NO_COLOR": ""}, clear=False),
            mock.patch.object(ui.sys, "stdout", io.StringIO()),
        ):
            self.assertFalse(ui.colori_attivi())


class TestBanner(unittest.TestCase):
    def _banner(self, *args: object) -> list[str]:
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            return ui.banner(*args).splitlines()  # type: ignore[arg-type]

    def test_tutte_le_righe_sono_larghe_uguali(self) -> None:
        righe = self._banner("Sync Video", "slide → audio", ["versione 1", "modalita' run"])
        self.assertGreaterEqual(len(righe), 6)
        for riga in righe:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)

    def test_contiene_titolo_sottotitolo_e_dettagli(self) -> None:
        testo = "\n".join(self._banner("Sync Video", "slide → audio", ["versione 1"]))
        for atteso in ("Sync Video", "slide → audio", "versione 1"):
            self.assertIn(atteso, testo)

    def test_un_dettaglio_lungo_viene_troncato(self) -> None:
        """Il riquadro non deve andare a capo in un terminale stretto."""
        righe = self._banner("Titolo", "", ["x" * 200])
        for riga in righe:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn("…", "\n".join(righe))

    def test_con_i_colori_i_bordi_restano_allineati(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=True):
            righe = ui.banner("Sync Video", "prova", ["dettaglio"]).splitlines()
        for riga in righe:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)


class TestSezione(unittest.TestCase):
    def test_larghezza_fissa_e_titolo(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            riga = ui.sezione("RIEPILOGO")
        self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn("RIEPILOGO", riga)
        self.assertTrue(riga.startswith("── "))


class TestLogColorato(unittest.TestCase):
    """Il livello del log si colora solo su un terminale: un file non deve avere ESC."""

    def _record(self, livello: int) -> logging.LogRecord:
        return logging.LogRecord("x", livello, __file__, 1, "ciao", None, None)

    def test_output_rediretto_nessun_escape(self) -> None:
        formatter = config._LivelloColorato(config.FORMATO_LOG)
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            testo = formatter.format(self._record(logging.WARNING))
        self.assertNotIn("\033", testo)
        self.assertIn("WARNING", testo)

    def test_terminale_colora_il_livello_e_lascia_pulito_il_record(self) -> None:
        formatter = config._LivelloColorato(config.FORMATO_LOG)
        record = self._record(logging.ERROR)
        with mock.patch.object(ui, "colori_attivi", return_value=True):
            testo = formatter.format(record)
        self.assertIn(ui.ROSSO, testo)
        # Il record e' condiviso col file handler: deve restare senza ANSI.
        self.assertEqual(record.levelname, "ERROR")


if __name__ == "__main__":
    unittest.main()
