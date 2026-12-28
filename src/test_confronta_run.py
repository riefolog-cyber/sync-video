#!/usr/bin/env python3
"""Test dello script `scripts/confronta_run.py` (confronto fra due report).

Lo script serve a vedere, slide per slide, di quanto si e' spostato un confine
fra due run. Qui si verificano le due cose che possono mentire: il confronto
vero (un confine spostato si vede) e i report che NON sono una timeline (i
marcatori di run interrotta), che prima passavano per "timeline identica".

Esegui con: python -m unittest test_confronta_run -v
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

# Il modulo e' in scripts/ (non e' un pacchetto: si esegue come script), quindi
# la sua cartella va aggiunta al sys.path per poterlo importare da qui.
sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

import confronta_run


def _report(segmenti: list[dict[str, Any]], refine: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    dati: dict[str, Any] = {"segments": segmenti}
    if refine is not None:
        dati["refine"] = refine
    return dati


class TestConfronto(unittest.TestCase):
    def test_confine_spostato_col_verso_e_la_decisione(self) -> None:
        vecchio = _report([{"slide": 1, "start": 0.0}, {"slide": 2, "start": 60.0}])
        nuovo = _report(
            [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 72.5}],
            refine=[{"slide": 2, "decision": "spostato"}],
        )
        righe = confronta_run.confronta(vecchio, nuovo)
        self.assertEqual(len(righe), 1)
        self.assertIn("slide  2: 01:00 -> 01:12", righe[0])
        self.assertIn("(12.5s dopo)", righe[0])
        self.assertIn("[spostato]", righe[0])

    def test_sotto_la_soglia_non_e_uno_spostamento(self) -> None:
        vecchio = _report([{"slide": 2, "start": 60.0}])
        nuovo = _report([{"slide": 2, "start": 60.4}])
        self.assertEqual(confronta_run.confronta(vecchio, nuovo), [])


class TestReportNonTimeline(unittest.TestCase):
    def _esegui(self, vecchio: dict[str, Any], nuovo: dict[str, Any]) -> str:
        """Il messaggio con cui `main` si ferma (SystemExit)."""
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "vecchio.json"
            b = Path(tmp) / "nuovo.json"
            a.write_text(json.dumps(vecchio), encoding="utf-8")
            b.write_text(json.dumps(nuovo), encoding="utf-8")
            with self.assertRaises(SystemExit) as ctx:
                confronta_run.main([str(a), str(b)])
        return str(ctx.exception.code)

    def test_segmenti_vuoti_sono_un_marcatore_di_abort(self) -> None:
        # `_abort` puo' lasciare `segments: []`: prima lo script rispondeva
        # "le due run hanno la stessa timeline", che e' falso.
        messaggio = self._esegui(
            {"segments": [], "motivo_interruzione": "spazio_disco_insufficiente"},
            {"segments": [{"slide": 1, "start": 0.0}]},
        )
        self.assertIn("non contiene segmenti", messaggio)

    def test_segmenti_assenti_sono_un_marcatore_di_abort(self) -> None:
        messaggio = self._esegui(
            {"motivo_interruzione": "trascrizione_troncata"},
            {"segments": [], "senza_video": True},
        )
        self.assertIn("non contiene segmenti", messaggio)


class TestTimelineIdentica(unittest.TestCase):
    def test_due_report_diversi_senza_spostamenti(self) -> None:
        vecchio = _report([{"slide": 1, "start": 0.0}], refine=[])
        nuovo = _report([{"slide": 1, "start": 0.0}])
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "vecchio.json"
            b = Path(tmp) / "nuovo.json"
            a.write_text(json.dumps(vecchio), encoding="utf-8")
            b.write_text(json.dumps(nuovo), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                codice = confronta_run.main([str(a), str(b)])
        self.assertEqual(codice, 0)
        self.assertIn("stessa timeline", out.getvalue())


if __name__ == "__main__":
    unittest.main()
