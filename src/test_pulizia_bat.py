#!/usr/bin/env python3
"""Pulizia assistita di pulisci.bat in un solo processo Python (pulizia_bat).

``esegui`` misura lo spazio, chiede la conferma e svuota la cache. Qui si
verifica il contratto con il launcher: domande e default giusti, sonda
scritta, annullamento senza cancellare nulla, exit code per cmd.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pulizia_bat


class TestEsegui(unittest.TestCase):
    def _cache(self, tmp: str) -> tuple[Path, Path]:
        base = Path(tmp)
        cache = base / ".cache"
        modello = cache / "embedding_model"
        modello.mkdir(parents=True)
        (modello / "pesi.onnx").write_bytes(b"x" * 100)
        (cache / "slides.json").write_text("{}", encoding="utf-8")
        return base, cache

    def _esegui(self, stdin: str, **kwargs: object) -> tuple[int, str, io.StringIO]:
        uscita = io.StringIO()
        with (
            mock.patch("sys.stdin", io.StringIO(stdin)),
            mock.patch("sys.stdout", uscita),
        ):
            codice = pulizia_bat.esegui(**kwargs)  # type: ignore[arg-type]
        return codice, uscita.getvalue(), uscita

    def test_forza_salta_domande_e_svuota_tenendo_i_modelli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base, cache = self._cache(tmp)
            sonda = base / "sonda.txt"
            with (
                mock.patch("config.BASE_DIR", base),
                mock.patch("config.CACHE_DIR", cache),
            ):
                codice, testo, _ = self._esegui(
                    "", tieni_modelli=True, forza=True, chiedi_modelli=False,
                    sonda=str(sonda),
                )
            self.assertEqual(codice, 0)
            self.assertNotIn("Procedi?", testo)
            self.assertIn("--- cache ---", testo)
            self.assertEqual(
                sonda.read_text(encoding="utf-8"),
                f"{cache}|",
            )
            self.assertFalse((cache / "slides.json").exists())
            self.assertTrue((cache / "embedding_model" / "pesi.onnx").is_file())

    def test_conferma_no_non_cancella(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base, cache = self._cache(tmp)
            sonda = base / "sonda.txt"
            with (
                mock.patch("config.BASE_DIR", base),
                mock.patch("config.CACHE_DIR", cache),
            ):
                codice, testo, _ = self._esegui(
                    "n\n", tieni_modelli=True, forza=False, chiedi_modelli=False,
                    sonda=str(sonda),
                )
            self.assertEqual(codice, 2)
            self.assertIn("Spazio che verra' liberato:", testo)
            self.assertIn("Procedi? [S/n] ", testo)
            self.assertTrue((cache / "slides.json").exists())
            self.assertTrue(sonda.is_file())

    def test_invio_vuoto_procede(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base, cache = self._cache(tmp)
            with (
                mock.patch("config.BASE_DIR", base),
                mock.patch("config.CACHE_DIR", cache),
            ):
                codice, _, _ = self._esegui(
                    "\n", tieni_modelli=True, forza=False, chiedi_modelli=False
                )
            self.assertEqual(codice, 0)
            self.assertFalse((cache / "slides.json").exists())

    def test_modelli_default_no(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base, cache = self._cache(tmp)
            with (
                mock.patch("config.BASE_DIR", base),
                mock.patch("config.CACHE_DIR", cache),
            ):
                vuoto, testo, _ = self._esegui(
                    "\n", tieni_modelli=False, forza=False, chiedi_modelli=True
                )
                si, _, _ = self._esegui(
                    "s\n", tieni_modelli=False, forza=False, chiedi_modelli=True
                )
            self.assertEqual(vuoto, 2)
            self.assertIn("Confermi la rimozione dei modelli ML?", testo)
            self.assertEqual(si, 0)
            self.assertFalse((cache / "embedding_model").exists())


if __name__ == "__main__":
    unittest.main()
