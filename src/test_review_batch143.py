#!/usr/bin/env python3
"""Batch 143: spazio disco prima del video e pulizia dei backup (precedente)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import main
import video
from aiuti_test import isola_cache_di_main


class TestSpazioPrimaDelVideo(unittest.TestCase):
    def test_abort_senza_video_se_poco_spazio(self) -> None:
        # L'abort scrive `sync_report.json` e `run_progress.json` nella
        # CACHE_DIR del processo: senza isolamento sovrascrive il report della
        # run vera dell'utente (verificato: il file passava da 3617 a 83 byte
        # eseguendo solo questo test).
        isola_cache_di_main(self)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "video_finale.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            report: dict[str, object] = {}
            with (
                mock.patch.object(main, "disk_free_bytes", return_value=100 * 1024 * 1024),
                self.assertRaises(SystemExit) as esito,
            ):
                main._build_video_con_gestione(
                    report,
                    ["slide.png"],
                    [1.0],
                    Path(tmp) / "podcast.m4a",
                    out,
                    engine="moviepy",
                    encoder="libx264",
                    transitions=0.0,
                    reuse=False,
                    encoder_out=[],
                    reused_out=[],
                )
            self.assertEqual(esito.exception.code, 1)
            self.assertTrue(report.get("senza_video"))
            self.assertEqual(report.get("motivo_interruzione"), "spazio_disco_insufficiente")

    def test_procede_se_spazio_sufficiente(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "video_finale.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            report: dict[str, object] = {}
            with (
                mock.patch.object(main, "disk_free_bytes", return_value=2 * 1024 ** 3),
                mock.patch.object(main, "build_video"),
            ):
                main._build_video_con_gestione(
                    report,
                    ["slide.png"],
                    [1.0],
                    Path(tmp) / "podcast.m4a",
                    out,
                    engine="moviepy",
                    encoder="libx264",
                    transitions=0.0,
                    reuse=False,
                    encoder_out=[],
                    reused_out=[],
                )
            self.assertNotIn("senza_video", report)


class TestPulisciBackupVideo(unittest.TestCase):
    def test_rimuove_i_backup_vecchi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "video_finale (precedente).mp4").write_bytes(b"x")
            (base / "lezioni" / "storia").mkdir(parents=True)
            (base / "lezioni" / "storia" / "video_finale (precedente).mp4").write_bytes(b"y")
            (base / "video_finale.mp4").write_bytes(b"z")
            rimossi = video.pulisci_backup_video(base)
            self.assertEqual(len(rimossi), 2)
            self.assertFalse((base / "video_finale (precedente).mp4").exists())
            self.assertTrue((base / "video_finale.mp4").exists())

    def test_rispetta_la_soglia_ore(self) -> None:
        import time as _time

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vecchio = base / "video_finale (precedente).mp4"
            vecchio.write_bytes(b"x")
            # Forza mtime vecchio.
            vecchio.touch()
            import os

            os.utime(vecchio, (_time.time() - 10 * 86400, _time.time() - 10 * 86400))
            recente = base / "altro (precedente).mp4"
            recente.write_bytes(b"y")
            rimossi = video.pulisci_backup_video(base, ore=7 * 24)
            self.assertEqual([p.name for p in rimossi], [vecchio.name])
            self.assertTrue(recente.exists())


class TestCliPulisciBackup(unittest.TestCase):
    def test_flag_parser(self) -> None:
        args = config.parse_args(["--pulisci-backup"])
        self.assertTrue(args.pulisci_backup)

    def test_main_rimuove_i_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "video_finale (precedente).mp4").write_bytes(b"x")
            with (
                mock.patch.object(config, "BASE_DIR", base),
                mock.patch.object(main, "BASE_DIR", base),
                mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                self.assertLogs("slide2video", level="INFO") as logs,
            ):
                main.main(["--pulisci-backup"])
            self.assertFalse((base / "video_finale (precedente).mp4").exists())
            self.assertIn("Rimossi 1", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
