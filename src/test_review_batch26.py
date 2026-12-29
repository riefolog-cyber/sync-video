#!/usr/bin/env python3
"""Regressioni della revisione batch 26.

Nona revisione: acronimi, review coerente, parziali e wrapper concorrente.

Esegui con: python -m unittest test_review_batch26 -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import main
import pipeline_cache
import pipeline_review
import riepilogo
import semantic_sync
import transcription

ROOT = Path(__file__).resolve().parent.parent




class TestReviewCoerente(unittest.TestCase):
    def _cache(self, tmp: Path, report: dict[str, Any], video: Path) -> Path:
        cache = tmp / ".cache"
        cache.mkdir(parents=True, exist_ok=True)
        pipeline_cache.save_sync_report(report, cache_dir=cache)
        return cache

    def test_anteprima_morta_non_resta_nel_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video.mp4"
            video.write_bytes(b"video")
            vecchia = base / ".cache" / "review" / "confine_slide02_00.png"
            vecchia.parent.mkdir(parents=True)
            vecchia.write_bytes(b"png")
            report = {
                "segments": [{"slide": 1, "start": 0.0, "end": 60.0}],
                "anchors": {
                    "mentions_off": [
                        {"slide": 2, "mention": 30.0, "declared": 60.0, "preview": str(vecchia)}
                    ]
                },
            }
            cache = self._cache(base, report, video)
            with (
                mock.patch("main.boundary_review_sheet", return_value=None),
                mock.patch.object(pipeline_review, "scrivi_riepilogo"),
                self.assertLogs("slide2video", level="INFO"),
            ):
                codice = pipeline_review._review_boundary_doubts(video, cache_dir=cache)
            self.assertEqual(codice, 0)
            self.assertFalse(vecchia.exists())
            dati = json.loads((cache / "sync_report.json").read_text(encoding="utf-8"))
            self.assertNotIn("preview", dati["anchors"]["mentions_off"][0])

    def test_video_assente_rimuove_anteprime_e_collegamenti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vecchia = base / ".cache" / "review" / "confine_slide02_00.png"
            vecchia.parent.mkdir(parents=True)
            vecchia.write_bytes(b"png")
            report = {
                "segments": [{"slide": 1, "start": 0.0, "end": 60.0}],
                "anchors": {
                    "mentions_off": [{"slide": 2, "mention": 30.0, "declared": 60.0, "preview": str(vecchia)}]
                },
            }
            cache = self._cache(base, report, base / "video.mp4")
            with (
                mock.patch.object(pipeline_review, "scrivi_riepilogo"),
                self.assertLogs("slide2video", level="INFO"),
            ):
                pipeline_review._review_boundary_doubts(base / "video.mp4", cache_dir=cache)
            self.assertFalse(vecchia.exists())
            dati = json.loads((cache / "sync_report.json").read_text(encoding="utf-8"))
            self.assertNotIn("preview", dati["anchors"]["mentions_off"][0])

    def test_report_sporco_non_crasha_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video.mp4"
            video.write_bytes(b"video")
            for rotto in (
                {"segments": [{"slide": "x", "start": 0.0, "end": 1.0}], "anchors": {}},
                {"segments": [{"slide": 1, "start": 0.0}], "anchors": ["x"]},
                {"segments": [{"slide": 1, "start": 0.0, "end": float("inf")}], "anchors": {}},
            ):
                with self.subTest(rotto=rotto):
                    cache = self._cache(base, rotto, video)
                    with self.assertLogs("slide2video", level="WARNING"):
                        codice = pipeline_review._review_boundary_doubts(video, cache_dir=cache)
                    self.assertIn(codice, (1, 3))

    def test_scrittura_report_fallita_non_esce_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video.mp4"
            video.write_bytes(b"video")
            report = {
                "segments": [{"slide": 1, "start": 0.0, "end": 60.0}],
                "anchors": {"mentions_off": [{"slide": 2, "mention": 30.0, "declared": 60.0}]},
            }
            cache = self._cache(base, report, video)
            with (
                mock.patch.object(pipeline_review, "save_sync_report", side_effect=OSError("ro")),
                mock.patch.object(pipeline_review, "scrivi_riepilogo", return_value=None),
                mock.patch("main.boundary_review_sheet", return_value=None),
                self.assertLogs("slide2video", level="ERROR"),
            ):
                codice = pipeline_review._review_boundary_doubts(video, cache_dir=cache)
            self.assertNotEqual(codice, 0)


class TestRiepilogoEStato(unittest.TestCase):
    def test_solo_riepilogo_preserva_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video.mp4"
            video.write_bytes(b"vecchio video")
            report = {
                "segments": [{"slide": 1, "start": 0.0, "end": 60.0}],
                "senza_video": True,
            }
            pipeline_cache.save_sync_report(report, cache_dir=base)
            self.assertEqual(riepilogo.rigenera(base, video), 0)
            testo = (base / "riepilogo.html").read_text(encoding="utf-8")
            self.assertIn("nessun video generato", testo)

    def test_refine_ultima_decisione_vince(self) -> None:
        semantic_sync.reset_refine_diagnostics()
        try:
            semantic_sync._record_refine(4, 4, decision="vecchia")
            semantic_sync._record_refine(3, 4, decision="nuova")
            voci = semantic_sync.refine_diagnostics()
            self.assertEqual(len(voci), 1)
            self.assertEqual(voci[0]["decision"], "nuova")
        finally:
            semantic_sync.reset_refine_diagnostics()

    def test_wrapper_blocco_e_per_thread(self) -> None:
        # Due main() in thread diversi non devono rilasciarsi il blocco
        # a vicenda: lo stato e' thread-local, non un global condiviso.
        self.assertTrue(hasattr(main, "_STATO_RUN"))
        self.assertFalse(hasattr(main, "_BLOCCO_ATTIVO"))

    def test_parziale_di_altro_audio_scartato(self) -> None:
        # Lo stato di ripresa e' thread-local: senza azzerarlo un test lascia
        # firme attaccate al thread e il successivo legge un audio "aperto".
        transcription.azzera_ripresa()
        self.addCleanup(transcription.azzera_ripresa)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            a = base / "lezione.m4a"
            b = base / "altra" / "lezione.m4a"
            b.parent.mkdir()
            a.write_bytes(b"audio")
            b.write_bytes(b"audio")
            with (
                mock.patch.object(transcription, "CACHE_DIR", base),
                mock.patch.object(transcription, "_taglia_audio", return_value=base / "cut.flac"),
            ):
                transcription._salva_parziale(
                    a, [{"word": "SOLO_A", "start": 1.0}], coperto_fino=10.0, params=None
                )
                iniziali, _sorgente, _offset = transcription._prepara_ripresa(b, params=None)
            self.assertEqual(iniziali, [])

    def test_parziale_timestamp_sporco_scartato(self) -> None:
        transcription.azzera_ripresa()
        self.addCleanup(transcription.azzera_ripresa)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio")
            with (
                mock.patch.object(transcription, "CACHE_DIR", base),
                mock.patch.object(transcription, "_taglia_audio", return_value=base / "cut.flac"),
            ):
                percorso = transcription.percorso_parziale(audio)
                percorso.parent.mkdir(parents=True, exist_ok=True)
                percorso.write_text(
                    json.dumps({"audio": str(audio), "words": [{"word": "x", "start": "n/d"}], "coperto_fino": 10.0}),
                    encoding="utf-8",
                )
                iniziali, sorgente, offset = transcription._prepara_ripresa(audio, params=None)
            self.assertEqual((iniziali, sorgente, offset), ([], audio, 0.0))


if __name__ == "__main__":
    unittest.main()
