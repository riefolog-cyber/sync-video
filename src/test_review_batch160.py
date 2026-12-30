#!/usr/bin/env python3
"""Batch 160: finestra Python 3.11-3.13 e 3.13 preferito su x86-64.

Verifica:
- `hardware.PYTHON_MIN` e' (3, 11): il 3.10 e' fuori supporto (2026-10-01) e
  non e' piu' nella matrice CI;
- la matrice CI non contiene 3.10 e contiene 3.11, 3.12, 3.13;
- `_python.bat` preferisce 3.13 su x86-64 (`_PY_VERSION`, `_PY_ORDINE`,
  `_PY_FULL`) e resta su 3.11 su ARM64; nessun percorso `Python310`;
- i messaggi di `verifica_pc` e di `config` dicono 3.11-3.13 e indicano il
  3.13 da installare;
- le doc parlano di 3.11-3.13, non piu' di 3.10-3.13.
"""

from __future__ import annotations

import re
import sys
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

import config
import hardware
import verifica_pc

ROOT = Path(__file__).resolve().parent.parent
_VersionInfo = namedtuple("_VersionInfo", "major minor micro releaselevel serial")


def _bat() -> str:
    return (ROOT / "strumenti" / "_python.bat").read_text(encoding="utf-8", errors="replace")


class TestFinestra311(unittest.TestCase):
    def test_minimo_e_311(self) -> None:
        self.assertEqual(hardware.PYTHON_MIN, (3, 11))
        self.assertEqual(config.PYTHON_MAX, hardware.PYTHON_MAX)

    def test_ci_senza_310(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        matrici = re.findall(r"python-version:\s*\[([^\]]+)\]", testo)
        self.assertTrue(matrici, "nessuna matrice python-version nella CI")
        for matrice in matrici:
            versioni = [v.strip().strip('"').strip("'") for v in matrice.split(",")]
            with self.subTest(matrice=matrice):
                self.assertNotIn("3.10", versioni)
                self.assertIn("3.11", versioni)
                self.assertIn("3.13", versioni)


class TestLauncherPreferisce313(unittest.TestCase):
    def test_x86_64_preferisce_313(self) -> None:
        testo = _bat()
        self.assertIn('set "_PY_VERSION=3.13"', testo)
        self.assertIn('set "_PY_ORDINE=3.13 3.12 3.11"', testo)
        self.assertIn('set "_PY_FULL=3.13.17"', testo)

    def test_arm64_resta_311_emulato(self) -> None:
        testo = _bat()
        # Il blocco ARM ricalca la scelta: 3.11 con Python x86-64 emulato.
        self.assertIn('set "_PY_ORDINE=3.11 3.12 3.13"', testo)
        self.assertIn('if /i "%_ARCH%"=="ARM64" set "_PY_FULL=3.11.9"', testo)
        self.assertIn("x86-64", testo)

    def test_nessun_percorso_python310(self) -> None:
        # Uscito dalla finestra: non va ne' cercato ne' proposto.
        testo = _bat()
        self.assertNotIn("Python310", testo)
        self.assertNotIn("pp310", testo)
        self.assertNotIn("3.10 - 3.13", testo)
        self.assertIn("3.11 - 3.13", testo)


class TestMessaggi(unittest.TestCase):
    def test_verifica_pc_310_troppo_vecchio(self) -> None:
        r = verifica_pc.Relazione()
        with mock.patch.object(sys, "version_info", _VersionInfo(3, 10, 22, "final", 0)):
            verifica_pc.prova_python(r)
        esito = next(e for e in r.esiti if e.nome == "Python")
        self.assertEqual(esito.stato, verifica_pc.KO)
        self.assertIn("3.11", esito.rimedio)

    def test_verifica_pc_314_dice_cosa_installare(self) -> None:
        r = verifica_pc.Relazione()
        with mock.patch.object(sys, "version_info", _VersionInfo(3, 14, 0, "final", 0)):
            verifica_pc.prova_python(r)
        esito = next(e for e in r.esiti if e.nome == "Python")
        self.assertEqual(esito.stato, verifica_pc.KO)
        self.assertIn("3.11-3.13", esito.rimedio)
        self.assertIn("Python 3.13", esito.rimedio)
        self.assertNotIn("3.10", esito.rimedio)

    def test_config_su_314_parla_di_313(self) -> None:
        with (
            mock.patch.object(config.log, "error") as errore,
            mock.patch.object(sys, "version_info", _VersionInfo(3, 14, 0, "final", 0)),
            self.assertRaises(SystemExit),
        ):
            config._rifiuta_python_troppo_recente()
        testo = " ".join(str(c.args[0]) for c in errore.call_args_list if c.args)
        self.assertIn("3.11, 3.12, 3.13", testo)
        self.assertIn("Python 3.13", testo)
        self.assertNotIn("Python 3.10", testo)


class TestDocumentazione(unittest.TestCase):
    def test_doc_senza_310(self) -> None:
        for nome in ("setup.md", "troubleshooting.md"):
            testo = (ROOT / "docs" / nome).read_text(encoding="utf-8")
            with self.subTest(doc=nome):
                self.assertNotIn("3.10\u20133.13", testo)
                self.assertNotIn("3.10-3.13", testo)
        setup = (ROOT / "docs" / "setup.md").read_text(encoding="utf-8")
        self.assertIn("3.11\u20133.13", setup)
        self.assertIn("Python 3.13", setup)
        readme = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
        self.assertIn("3.13 su x86-64", readme)


if __name__ == "__main__":
    unittest.main()
