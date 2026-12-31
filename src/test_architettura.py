#!/usr/bin/env python3
"""Coerenza del diagramma di architettura (Archify) con JSON e HTML."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JSON_DIAGRAMMA = ROOT / "docs" / "sync-video-architecture.json"
HTML_DIAGRAMMA = ROOT / "docs" / "sync-video-architecture.html"
ARCHIFY = Path.home() / "archify" / "archify" / "bin" / "archify.mjs"


class TestArchitettura(unittest.TestCase):
    def setUp(self) -> None:
        self.dati = json.loads(JSON_DIAGRAMMA.read_text(encoding="utf-8"))
        self.html = HTML_DIAGRAMMA.read_text(encoding="utf-8")

    def test_titolo_e_componenti_presenti_nell_html(self) -> None:
        self.assertIn(str(self.dati["meta"]["title"]), self.html)
        componenti = self.dati["components"]
        self.assertTrue(componenti, "diagramma senza componenti")
        for componente in componenti:
            with self.subTest(componente=componente.get("id")):
                etichetta = componente["label"]
                self.assertIn(str(etichetta).splitlines()[0], self.html)
                sottotitolo = componente.get("sublabel")
                if sottotitolo:
                    self.assertIn(str(sottotitolo).splitlines()[0], self.html)

    def test_viste_presenti_nell_html(self) -> None:
        for vista in self.dati["meta"].get("views", []):
            with self.subTest(vista=vista.get("id")):
                self.assertIn(str(vista["label"]), self.html)

    def test_archify_valida_il_diagramma_se_disponibile(self) -> None:
        node = shutil.which("node")
        if not node or not ARCHIFY.is_file():
            self.skipTest("archify non installato su questa macchina")
        with tempfile.TemporaryDirectory(prefix="archify-test-") as tmp:
            # Su questa macchina il TEMP di sistema puo' non essere scrivibile:
            # archify crea una cartella temporanea e fallirebbe con EPERM.
            ambiente = {**os.environ, "TMP": tmp, "TEMP": tmp}
            esito = subprocess.run(
                [
                    node,
                    str(ARCHIFY),
                    "validate",
                    "architecture",
                    str(JSON_DIAGRAMMA),
                    "--quality",
                    "showcase",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
                env=ambiente,
            )
        self.assertEqual(
            esito.returncode,
            0,
            f"archify validate fallito:\n{esito.stdout}\n{esito.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
