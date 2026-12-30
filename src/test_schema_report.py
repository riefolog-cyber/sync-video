#!/usr/bin/env python3
"""Test della versione dello schema del report e dell'avviso nel riepilogo."""

from __future__ import annotations

import unittest
from pathlib import Path

import pipeline_report
import pipeline_verifica
import riepilogo


def _report_minimo(schema: object = None, *, presente: bool = True) -> dict[str, object]:
    report: dict[str, object] = {
        "audio_duration": 10.0,
        "segments": [{"slide": 1, "start": 0.0, "end": 10.0, "duration": 10.0}],
        "sorgenti": {"pdf": "deck.pdf", "audio": "podcast.m4a"},
    }
    if presente:
        report["schema_report"] = schema
    return report


class TestSchemaReport(unittest.TestCase):
    def test_il_report_nuovo_dichiara_lo_schema(self) -> None:
        report = pipeline_verifica._build_sync_report([10.0, 20.0], [1, 2], 30.0)
        self.assertEqual(report["schema_report"], pipeline_report.SCHEMA_REPORT)

    def test_schema_uguale_nessun_avviso(self) -> None:
        html = riepilogo.riepilogo_html(
            _report_minimo(pipeline_report.SCHEMA_REPORT), "video_finale.mp4", "21/12/2026"
        )
        self.assertNotIn('class="avviso"', html)
        self.assertNotIn("--preview", html)

    def test_schema_assente_mostra_avviso_e_comando(self) -> None:
        html = riepilogo.riepilogo_html(
            _report_minimo(presente=False), "video_finale.mp4", "21/12/2026"
        )
        self.assertIn('class="avviso"', html)
        self.assertIn("versione precedente", html)
        self.assertIn("python src/main.py --preview", html)

    def test_schema_vecchio_mostra_avviso(self) -> None:
        html = riepilogo.riepilogo_html(_report_minimo(0), "video_finale.mp4")
        self.assertIn('class="avviso"', html)
        self.assertIn("controlli nuovi possono mancare", html)

    def test_schema_futuro_lo_dice(self) -> None:
        html = riepilogo.riepilogo_html(_report_minimo(999), "video_finale.mp4")
        self.assertIn('class="avviso"', html)
        self.assertIn("versione più nuova", html)
        self.assertIn("python src/main.py --preview", html)

    def test_schema_booleano_non_valido(self) -> None:
        html = riepilogo.riepilogo_html(_report_minimo(True), "video_finale.mp4")
        self.assertIn('class="avviso"', html)

    def test_la_classe_avviso_ha_uno_stile(self) -> None:
        self.assertIn(".avviso {", riepilogo._CSS_RIEPILOGO)
        self.assertIn(
            "_avviso_schema", Path(riepilogo.__file__).read_text(encoding="utf-8")
        )


if __name__ == "__main__":
    unittest.main()
