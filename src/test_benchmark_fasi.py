#!/usr/bin/env python3
"""Test minimi per lo script di benchmark delle fasi."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import benchmark_fasi  # noqa: E402


class TestBenchmarkFasi(unittest.TestCase):
    def test_formatta_tabella(self) -> None:
        risultati = [
            benchmark_fasi.Risultato(fase="corta", cold_ms=1.5, warm_ms=0.5),
            benchmark_fasi.Risultato(fase="fase lunga", cold_ms=12.25, warm_ms=3.0),
        ]
        testo = benchmark_fasi.formatta_tabella(risultati)
        self.assertIn("fase", testo)
        self.assertIn("cold (ms)", testo)
        self.assertIn("warm (ms)", testo)
        self.assertIn("corta", testo)
        self.assertIn("1.500", testo)
        self.assertIn("12.250", testo)
        self.assertIn("fase lunga", testo)

    def test_esegui_benchmark_restituisce_tutte_le_fasi(self) -> None:
        risultati = benchmark_fasi.esegui_benchmark(ripetizioni=1)
        nomi = [r.fase for r in risultati]
        self.assertIn("riepilogo html (pura)", nomi)
        self.assertIn("cache report", nomi)
        self.assertIn("cache trascrizione", nomi)
        for r in risultati:
            self.assertGreaterEqual(r.cold_ms, 0.0)
            self.assertGreaterEqual(r.warm_ms, 0.0)

    def test_ripetizioni_non_valide(self) -> None:
        with self.assertRaises(ValueError):
            benchmark_fasi.esegui_benchmark(ripetizioni=0)

    def test_cli_json(self) -> None:
        uscita = io.StringIO()
        with contextlib.redirect_stdout(uscita):
            codice = benchmark_fasi.main(["--ripetizioni", "1", "--json"])
        self.assertEqual(codice, 0)
        dati = json.loads(uscita.getvalue())
        self.assertIsInstance(dati, list)
        self.assertTrue(any(voce["fase"] == "cache report" for voce in dati))


if __name__ == "__main__":
    unittest.main()
