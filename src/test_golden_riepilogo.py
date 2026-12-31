#!/usr/bin/env python3
"""Golden test per l'HTML e il JSON del riepilogo.

Il report, la data e le anteprime sono fissi: se cambia una parola, un
attributo o l'ordine dei campi, il confronto con i file in
``src/test_fixtures/`` fallisce. Per aggiornare i riferimenti dopo una
modifica voluta:

    SYNC_VIDEO_AGGIORNA_GOLDEN=1 python -m unittest test_golden_riepilogo
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import riepilogo

FIXTURES = Path(__file__).resolve().parent / "test_fixtures"
DATA_FISSA = "01/01/2026"
ANTEPRIME = {
    1: "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
}
REPORT: dict[str, object] = {
    "schema_report": 2,
    "versione": "golden-1",
    "sorgenti": {"pdf": "lezione.pdf", "audio": "lezione.m4a"},
    "segments": [
        {
            "slide": 1,
            "start": 0.0,
            "end": 12.5,
            "duration": 12.5,
            "verdict": "ok",
        },
        {
            "slide": 2,
            "start": 12.5,
            "end": 40.0,
            "duration": 27.5,
            "verdict": "ok",
        },
    ],
    "anchors": {
        "transitions": 1,
        "anchored": 1,
        "unanchored_slides": [],
        "mentions_off": [],
    },
    "frame_check": {"checked": 2, "coherent": 2, "mismatches": []},
    "notes": {
        "dpi_effettivo": 150,
        "engine": "embedding",
        "tempi": {"ocr": 10.0, "trascrizione": 5.0, "sync": 2.0},
    },
}


def _genera(cartella: Path) -> tuple[str, str]:
    """Genera HTML e JSON con input fissi e restituisce i due testi."""
    cache = cartella / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    output = cartella / "lezione.mp4"
    esito = riepilogo.scrivi_riepilogo(
        dict(REPORT),
        output,
        data=DATA_FISSA,
        dry_run=False,
        video_presente=True,
        cache_dir=cache,
        anteprime=ANTEPRIME,
    )
    assert esito is not None, "scrivi_riepilogo non ha scritto la pagina"
    html = (cartella / "riepilogo.html").read_text(encoding="utf-8")
    dati = (cartella / "riepilogo.json").read_text(encoding="utf-8")
    return html, dati


class TestGoldenRiepilogo(unittest.TestCase):
    def test_html_e_json_corrispondono_ai_riferimenti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            html, dati = _genera(Path(tmp))
        fixture_html = FIXTURES / "riepilogo_golden.html"
        fixture_json = FIXTURES / "riepilogo_golden.json"
        if os.environ.get("SYNC_VIDEO_AGGIORNA_GOLDEN") == "1":
            FIXTURES.mkdir(parents=True, exist_ok=True)
            fixture_html.write_text(html, encoding="utf-8")
            fixture_json.write_text(dati, encoding="utf-8")
            self.skipTest("riferimenti golden aggiornati")
        self.assertEqual(
            html,
            fixture_html.read_text(encoding="utf-8"),
            "HTML del riepilogo cambiato: aggiorna i golden solo se e' voluto",
        )
        self.assertEqual(
            dati,
            fixture_json.read_text(encoding="utf-8"),
            "JSON del riepilogo cambiato: aggiorna i golden solo se e' voluto",
        )


if __name__ == "__main__":
    unittest.main()
