#!/usr/bin/env python3
"""Test delle correzioni manuali della timeline estratte in pipeline_override."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import pipeline_override as fase


class _Abort(AssertionError):
    pass


class TestApplicaCorrezioniTimeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.file = self.base / "timeline_override.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _call(
        self,
        timeline: dict[int, float] | None = None,
        *,
        override: str = "",
        fix: list[str] | None = None,
        anchors: dict[int, float] | None = None,
        notes: dict[str, object] | None = None,
        total: float = 40.0,
        min_seconds: float = 3.0,
    ) -> tuple[dict[int, float], dict[str, object], list[tuple[str, Path]]]:
        timeline = {1: 0.0, 2: 10.0, 3: 20.0} if timeline is None else timeline
        anchors = {} if anchors is None else anchors
        notes = {} if notes is None else notes
        args = SimpleNamespace(
            timeline_override=override,
            fix_slide=fix or [],
            output_video=str(self.base / "video.mp4"),
        )
        chiamate: list[tuple[str, Path]] = []

        def percorso(indicato: str, output: Path) -> Path:
            chiamate.append((indicato, output))
            return self.file

        def abort(messaggio: str) -> NoReturn:
            raise _Abort(messaggio)

        esito = fase.applica_correzioni_timeline(
            args,
            timeline,
            total,
            min_seconds,
            anchors,
            notes,
            percorso_override=percorso,
            abort=abort,
        )
        return esito, notes, chiamate

    def test_senza_override_ne_fix_non_tocca_la_timeline(self) -> None:
        esito, notes, chiamate = self._call()
        self.assertEqual(esito, {1: 0.0, 2: 10.0, 3: 20.0})
        self.assertEqual(notes, {})
        self.assertEqual(chiamate, [("", self.base / "video.mp4")])

    def test_override_indicato_ma_assente_avvisa(self) -> None:
        with self.assertLogs("slide2video", level="WARNING") as logs:
            esito, notes, _ = self._call(override="manca.json")
        self.assertEqual(esito, {1: 0.0, 2: 10.0, 3: 20.0})
        self.assertEqual(notes, {})
        self.assertIn("Override indicato ma non trovato", "\n".join(logs.output))

    def test_fix_slide_crea_il_file_e_sposta_il_confine(self) -> None:
        with self.assertLogs("slide2video", level="INFO") as logs:
            esito, notes, _ = self._call(fix=["2=12"])
        self.assertEqual(esito, {1: 0.0, 2: 12.0, 3: 20.0})
        self.assertTrue(self.file.is_file())
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), {"2": 12.0})
        self.assertEqual(
            notes["fix_slide"],
            {"file": "timeline_override.json", "slides": [2], "total": 1},
        )
        self.assertEqual(
            notes["timeline_override"],
            {
                "file": "timeline_override.json",
                "moved": [{"slide": 2, "before": 10.0, "after": 12.0}],
                "over_anchors": [],
            },
        )
        testo = "\n".join(logs.output)
        self.assertIn("--fix-slide: 1 correzioni scritte", testo)
        self.assertIn("Timeline override", testo)

    def test_fix_slide_si_somma_al_file_esistente(self) -> None:
        self.file.write_text(json.dumps({"2": 12.0}), encoding="utf-8")
        with self.assertLogs("slide2video", level="INFO"):
            esito, notes, _ = self._call(fix=["3=25"])
        self.assertEqual(esito, {1: 0.0, 2: 12.0, 3: 25.0})
        self.assertEqual(
            json.loads(self.file.read_text(encoding="utf-8")),
            {"2": 12.0, "3": 25.0},
        )
        self.assertEqual(
            notes["fix_slide"],
            {"file": "timeline_override.json", "slides": [3], "total": 2},
        )

    def test_fix_slide_non_valido_interrompe_senza_scrivere(self) -> None:
        with self.assertRaises(_Abort) as esito:
            self._call(fix=["5-252"])
        self.assertIn("--fix-slide non valido", str(esito.exception))
        self.assertFalse(self.file.exists())

    def test_fix_slide_non_applicabile_non_modifica_il_file(self) -> None:
        with self.assertRaises(_Abort) as esito:
            self._call(fix=["2=39"])
        self.assertIn("--fix-slide non applicabile", str(esito.exception))
        self.assertIn("non e' stato modificato", str(esito.exception))
        self.assertFalse(self.file.exists())

    def test_override_non_valido_interrompe(self) -> None:
        self.file.write_text(json.dumps({"2": -5.0}), encoding="utf-8")
        with self.assertRaises(_Abort) as esito:
            self._call()
        self.assertIn("Timeline override non valido", str(esito.exception))
        self.assertIn("fuori dall'audio", str(esito.exception))

    def test_override_su_ancora_avvisa_e_annota(self) -> None:
        self.file.write_text(json.dumps({"2": 14.0}), encoding="utf-8")
        with self.assertLogs("slide2video", level="INFO") as logs:
            esito, notes, _ = self._call(anchors={2: 10.0})
        self.assertEqual(esito, {1: 0.0, 2: 14.0, 3: 20.0})
        self.assertEqual(
            notes["timeline_override"],
            {
                "file": "timeline_override.json",
                "moved": [{"slide": 2, "before": 10.0, "after": 14.0}],
                "over_anchors": [2],
            },
        )
        self.assertIn(
            "Override su slide con un'ancora pronunciata", "\n".join(logs.output)
        )

    def test_override_senza_ancore_non_avvisa(self) -> None:
        self.file.write_text(json.dumps({"2": 14.0}), encoding="utf-8")
        with self.assertLogs("slide2video", level="INFO") as logs:
            esito, notes, _ = self._call()
        self.assertEqual(esito[2], 14.0)
        self.assertEqual(
            notes["timeline_override"],
            {
                "file": "timeline_override.json",
                "moved": [{"slide": 2, "before": 10.0, "after": 14.0}],
                "over_anchors": [],
            },
        )
        self.assertFalse(
            any(r.levelname == "WARNING" for r in logs.records)
        )


if __name__ == "__main__":
    unittest.main()
