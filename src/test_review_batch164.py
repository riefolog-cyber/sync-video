#!/usr/bin/env python3
"""Batch 164: copertura dei test misurata (report notturno, soglia 80%).

Verifica:
- `coverage` e' in requirements-dev.txt (strumento di sviluppo, non del
  bootstrap) e i dati di coverage sono ignorati da git;
- il job notturno della CI esegue `python -m coverage run` + `report` sulla
  suite veloce con `--fail-under=80`, quindi fallisce sotto soglia;
- l'eccezione di parita' in test_controlli (moduli eseguiti solo dalla CI) e'
  usata davvero: `coverage` compare fra i moduli della CI;
- la doc dice come lanciare lo stesso report in locale.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import test_controlli

ROOT = Path(__file__).resolve().parent.parent


class TestCopertura(unittest.TestCase):
    def test_coverage_in_requirements_dev(self) -> None:
        testo = (ROOT / "strumenti" / "requirements-dev.txt").read_text(encoding="utf-8")
        self.assertRegex(testo, r"(?m)^coverage>=?[0-9]")
        # Non e' un pacchetto del programma: il bootstrap non lo installa.
        import config

        self.assertNotIn("coverage", config._REQUIRED_PACKAGES)

    def test_dati_coverage_ignorati(self) -> None:
        righe = {
            r.strip() for r in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        }
        self.assertIn(".coverage", righe)
        self.assertIn("htmlcov/", righe)

    def test_step_notturno_blocca_sotto_soglia(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        notturno = testo.split("nightly-full:", 1)[1]
        self.assertIn("python -m coverage run", notturno)
        self.assertIn("python -m coverage report", notturno)
        self.assertIn("--skip-covered", notturno)
        self.assertIn("--fail-under=80", notturno)
        self.assertNotIn("|| true", notturno)
        self.assertIn('SYNC_VIDEO_RUN_SLOW: "0"', notturno)

    def test_eccezione_di_parita_usata_davvero(self) -> None:
        self.assertEqual(set(test_controlli.MODULI_SOLO_CI), {"coverage"})
        moduli_ci = test_controlli._moduli_ci()
        self.assertIn("coverage", moduli_ci)

    def test_doc_mostra_il_comando(self) -> None:
        doc = (ROOT / "docs" / "struttura.md").read_text(encoding="utf-8")
        self.assertIn("python -m coverage run --source=src", doc)
        self.assertIn("python -m coverage report --show-missing", doc)
        self.assertIn("--fail-under=80", doc)


if __name__ == "__main__":
    unittest.main()
