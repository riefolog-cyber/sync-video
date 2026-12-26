#!/usr/bin/env python3
"""Batch 157: ``--solo-accessori`` riscrive SRT, capitoli e foglio anteprime.

Verifica:
- `latest_slides_cache` prende la cache slide più recente con i file ancora
  presenti, saltando JSON rotti o parziali;
- `main._rigenera_accessori` scrive i tre accessori dal report e dalle cache
  con le stesse funzioni della run; esce 1 senza report o senza nulla in cache;
- il flag e' esclusivo degli altri comandi a uscita anticipata, e' nel
  fast-path "senza effetti" e `main(["--solo-accessori", ...])` esce 0.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import config
import main
import pipeline_cache


def _png(base: Path, nome: str) -> str:
    percorso = base / nome
    Image.new("RGB", (160, 90), (20, 60, 40)).save(percorso)
    return str(percorso)


def _report() -> dict[str, object]:
    return {
        "schema_report": 1,
        "transcript_cache_key": "transcript_prova",
        "segments": [
            {"slide": 1, "start": 0.0, "end": 5.0},
            {"slide": 2, "start": 5.0, "end": 12.0},
        ],
    }


def _cache_pronta(base: Path) -> Path:
    cache = base / "cache"
    cache.mkdir()
    (cache / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
    (cache / "transcript_prova.json").write_text(
        json.dumps(
            {
                "words_raw": [
                    {"word": " Ciao", "start": 0.0, "end": 0.5},
                    {"word": " mondo", "start": 0.6, "end": 1.0},
                ]
            }
        ),
        encoding="utf-8",
    )
    slides = [_png(base, "s1.png"), _png(base, "s2.png")]
    (cache / "slides_prova_300_ita.json").write_text(
        json.dumps({"slide_files": slides, "slide_texts": ["Apertura", "Tema"]}),
        encoding="utf-8",
    )
    return cache


class TestLatestSlidesCache(unittest.TestCase):
    def test_salta_cache_senza_file_e_usa_la_buona(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            buona = _png(base, "a.png")
            (cache / "slides_vecchia.json").write_text(
                json.dumps({"slide_files": [buona], "slide_texts": ["A"]}), encoding="utf-8"
            )
            (cache / "slides_nuova.json").write_text(
                json.dumps({"slide_files": [str(base / "sparita.png")], "slide_texts": ["B"]}),
                encoding="utf-8",
            )
            (cache / "slides_rotta.json").write_text("{non json", encoding="utf-8")
            files, texts = pipeline_cache.latest_slides_cache(cache)
        self.assertEqual(files, [buona])
        self.assertEqual(texts, ["A"])

    def test_nessuna_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pipeline_cache.latest_slides_cache(Path(tmp)), ([], []))


class TestRigeneraAccessori(unittest.TestCase):
    def test_scrive_gli_accessori(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = _cache_pronta(base)
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            with self.assertLogs("slide2video", level="INFO") as logs:
                codice = main._rigenera_accessori(video, cache_dir=cache)
            srt = base / "video_finale.srt"
            vtt = base / "video_finale.vtt"
            capitoli = base / "video_finale.capitoli.txt"
            foglio = base / "video_finale.anteprime.png"
            self.assertEqual(codice, 0)
            self.assertIn("Ciao", srt.read_text(encoding="utf-8"))
            self.assertTrue(vtt.read_text(encoding="utf-8").startswith("WEBVTT"))
            testo_cap = capitoli.read_text(encoding="utf-8")
            self.assertIn("00:00 Slide 1 — Apertura", testo_cap)
            self.assertIn("00:05 Slide 2 — Tema", testo_cap)
            self.assertEqual(foglio.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn("Accessori rigenerati", "\n".join(str(r) for r in logs.output))

    def test_senza_report_esce_uno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertLogs("slide2video", level="ERROR"):
            codice = main._rigenera_accessori(Path(tmp) / "video.mp4", cache_dir=Path(tmp))
        self.assertEqual(codice, 1)

    def test_report_senza_parole_ne_slide_esce_uno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": []}),
                encoding="utf-8",
            )
            with self.assertLogs("slide2video", level="WARNING") as logs:
                codice = main._rigenera_accessori(base / "video.mp4", cache_dir=cache)
        self.assertEqual(codice, 1)
        self.assertIn("Nessun accessorio rigenerato", "\n".join(str(r) for r in logs.output))

    def test_solo_report_produce_i_capitoli_senza_titoli(self) -> None:
        """Senza parole/slide restano i capitoli «Slide N» dal report."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 1, "start": 0.0, "end": 4.0}]}),
                encoding="utf-8",
            )
            codice = main._rigenera_accessori(base / "video.mp4", cache_dir=cache)
            self.assertEqual(codice, 0)
            self.assertIn(
                "00:00 Slide 1",
                (base / "video.capitoli.txt").read_text(encoding="utf-8"),
            )


class TestCliSoloAccessori(unittest.TestCase):
    def test_flag_e_help(self) -> None:
        self.assertTrue(config.parse_args(["--solo-accessori"]).solo_accessori)
        self.assertIn("--solo-accessori", config.build_parser().format_help())
        self.assertTrue(main._comando_senza_effetti(["--solo-accessori"]))

    def test_esclusivo_degli_altri_comandi(self) -> None:
        # Stesso gruppo argparse dei comandi a uscita anticipata.
        for coppia in (
            ["--solo-accessori", "--solo-riepilogo"],
            ["--solo-accessori", "--review"],
        ):
            with self.subTest(coppia=coppia), self.assertRaises(SystemExit) as ctx:
                config.parse_args(coppia)
            self.assertEqual(ctx.exception.code, 2)
        # Contro --clean-cache il conflitto lo segnala config (nessuna pulizia).
        with (
            self.assertLogs("slide2video", level="ERROR"),
            self.assertRaises(SystemExit) as ctx,
        ):
            config.parse_args(["--solo-accessori", "--clean-cache"])
        self.assertEqual(ctx.exception.code, 2)

    def test_tutte_le_lezioni_rifiuta_solo_accessori(self) -> None:
        with self.assertLogs("slide2video", level="ERROR"), self.assertRaises(SystemExit) as ctx:
            config.parse_args(["--tutte-le-lezioni", "--solo-accessori"])
        self.assertEqual(ctx.exception.code, 2)

    def test_main_esce_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = _cache_pronta(base)
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            vecchia = main.CACHE_DIR
            main.CACHE_DIR = cache
            try:
                with (
                    mock.patch.object(main.pipeline_progress, "run_completata"),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    main.main(["--solo-accessori", "--output", str(video)])
            finally:
                main.CACHE_DIR = vecchia
            self.assertEqual(ctx.exception.code, 0)
            self.assertTrue((base / "video_finale.srt").is_file())


if __name__ == "__main__":
    unittest.main()
