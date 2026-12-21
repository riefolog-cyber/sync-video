#!/usr/bin/env python3
"""Test della correzione guidata dei confini in --review."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pipeline_review


class TestSecondiDaTesto(unittest.TestCase):
    def test_formati_accettati(self) -> None:
        self.assertEqual(pipeline_review._secondi_da_testo("12.5"), 12.5)
        self.assertEqual(pipeline_review._secondi_da_testo("2,5"), 2.5)
        self.assertEqual(pipeline_review._secondi_da_testo("2:05"), 125.0)
        self.assertEqual(pipeline_review._secondi_da_testo("1:02:05"), 3725.0)
        self.assertEqual(pipeline_review._secondi_da_testo(" 0:30 "), 30.0)

    def test_formati_rifiutati(self) -> None:
        for brutto in ("abc", "-1", "2:99", "1:60:00", "1:2:3:4", "Infinity"):
            with self.subTest(brutto=brutto), self.assertRaises(ValueError):
                pipeline_review._secondi_da_testo(brutto)


class TestCorrezioneInterattiva(unittest.TestCase):
    def _items(self) -> list[dict[str, object]]:
        return [
            {"slide": 2, "mention": 10.0, "declared": 20.0, "parola": "slide"},
            {"slide": 3, "mention": 50.0, "declared": 60.0, "parola": "slide"},
        ]

    def _starts(self) -> dict[int, float]:
        return {1: 0.0, 2: 20.0, 3: 60.0, 4: 90.0}

    def test_correzione_valida_scritta_nell_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            risposte = iter(["sbagliato", "0:30", ""])
            with self.assertLogs("slide2video", level="INFO") as logs:
                fatte = pipeline_review._correggi_confini_interattivo(
                    video,
                    self._items(),
                    self._starts(),
                    120.0,
                    input_fn=lambda _prompt: next(risposte),
                )
            self.assertEqual(fatte, {2: 30.0})
            override = video.parent / "timeline_override.json"
            self.assertEqual(json.loads(override.read_text(encoding="utf-8")), {"2": 30.0})
            testo = "\n".join(logs.output)
            self.assertIn("Correzione non valida", testo)
            self.assertIn("Salvate 1 correzioni", testo)

    def test_invio_lascia_tutto_come_prima(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            with self.assertLogs("slide2video", level="INFO"):
                fatte = pipeline_review._correggi_confini_interattivo(
                    video, self._items(), self._starts(), 120.0, input_fn=lambda _prompt: ""
                )
            self.assertEqual(fatte, {})
            self.assertFalse((video.parent / "timeline_override.json").exists())

    def test_valore_fuori_ordine_rifiutato_e_richiesto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            # 100s: dopo la slide 3 (60s) non va; poi Invio su entrambi i dubbi.
            risposte = iter(["1:40", "", ""])
            with self.assertLogs("slide2video", level="WARNING") as logs:
                fatte = pipeline_review._correggi_confini_interattivo(
                    video,
                    self._items(),
                    self._starts(),
                    120.0,
                    input_fn=lambda _prompt: next(risposte),
                )
            self.assertEqual(fatte, {})
            self.assertIn("Correzione non valida", "\n".join(logs.output))
            self.assertFalse((video.parent / "timeline_override.json").exists())

    def test_override_esistenti_preservati(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            override = video.parent / "timeline_override.json"
            override.write_text(json.dumps({"4": 95.0}), encoding="utf-8")
            with self.assertLogs("slide2video", level="INFO"):
                fatte = pipeline_review._correggi_confini_interattivo(
                    video,
                    self._items()[:1],
                    self._starts(),
                    120.0,
                    input_fn=lambda _prompt: "25.0",
                )
            self.assertEqual(fatte, {2: 25.0})
            self.assertEqual(
                json.loads(override.read_text(encoding="utf-8")), {"2": 25.0, "4": 95.0}
            )

    def test_override_illeggibile_non_si_sovrascrive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            override = video.parent / "timeline_override.json"
            override.write_text("{rotto", encoding="utf-8")
            with self.assertLogs("slide2video", level="ERROR") as logs:
                fatte = pipeline_review._correggi_confini_interattivo(
                    video,
                    self._items(),
                    self._starts(),
                    120.0,
                    input_fn=lambda _prompt: "25.0",
                )
            self.assertEqual(fatte, {})
            self.assertEqual(override.read_text(encoding="utf-8"), "{rotto")
            self.assertIn("non leggibile", "\n".join(logs.output))

    def test_review_chiama_la_correzione_solo_se_interattivo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            video = cache / "video_finale.mp4"
            report = {
                "audio_duration": 120.0,
                "segments": [
                    {"slide": 1, "start": 0.0, "end": 20.0},
                    {"slide": 2, "start": 20.0, "end": 120.0},
                ],
                "anchors": {
                    "mentions_off": [
                        {"slide": 2, "mention": 10.0, "declared": 20.0, "parola": "slide"}
                    ]
                },
            }
            (cache / "sync_report.json").write_text(json.dumps(report), encoding="utf-8")
            finto_tty = SimpleNamespace(isatty=lambda: True)
            with (
                mock.patch.object(pipeline_review, "_salva_report_e_riepilogo", return_value=True),
                mock.patch.object(pipeline_review, "_write_boundary_previews"),
                mock.patch.object(pipeline_review, "_correggi_confini_interattivo", return_value={}) as correggi,
                mock.patch.object(pipeline_review, "sys", SimpleNamespace(stdin=finto_tty, stdout=finto_tty)),
                self.assertLogs("slide2video", level="INFO"),
            ):
                codice = pipeline_review._review_boundary_doubts(
                    video, cache_dir=cache, interattivo=True
                )
            self.assertEqual(codice, 0)
            correggi.assert_called_once()
            argomenti = correggi.call_args.args
            self.assertEqual(argomenti[0], video)
            self.assertEqual(argomenti[1][0]["slide"], 2)
            self.assertEqual(argomenti[2], {1: 0.0, 2: 20.0})
            self.assertEqual(argomenti[3], 120.0)

    def test_review_non_interattivo_non_chiede_nulla(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            video = cache / "video_finale.mp4"
            report = {
                "audio_duration": 120.0,
                "segments": [
                    {"slide": 1, "start": 0.0, "end": 20.0},
                    {"slide": 2, "start": 20.0, "end": 120.0},
                ],
                "anchors": {
                    "mentions_off": [
                        {"slide": 2, "mention": 10.0, "declared": 20.0, "parola": "slide"}
                    ]
                },
            }
            (cache / "sync_report.json").write_text(json.dumps(report), encoding="utf-8")
            with (
                mock.patch.object(pipeline_review, "_salva_report_e_riepilogo", return_value=True),
                mock.patch.object(pipeline_review, "_write_boundary_previews"),
                mock.patch.object(pipeline_review, "_correggi_confini_interattivo") as correggi,
                mock.patch("builtins.input", side_effect=AssertionError("non deve chiedere")),
                self.assertLogs("slide2video", level="INFO"),
            ):
                codice = pipeline_review._review_boundary_doubts(video, cache_dir=cache)
            self.assertEqual(codice, 0)
            correggi.assert_not_called()


if __name__ == "__main__":
    unittest.main()
