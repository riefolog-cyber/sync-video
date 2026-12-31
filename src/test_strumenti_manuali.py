#!/usr/bin/env python3
"""Test minimi per gli strumenti manuali di analisi e baseline."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _debug_hardware

SCRIPTS = Path(__file__).resolve().parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import riga_baseline  # noqa: E402


class TestDebugHardware(unittest.TestCase):
    def test_encoding_ok_richiede_file_e_encoder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "video.mp4"
            out.write_bytes(b"video")
            self.assertTrue(
                _debug_hardware._encoding_ok(
                    out, "h264,640,360\n", ["h264_nvenc"], "h264_nvenc"
                )
            )
            self.assertFalse(
                _debug_hardware._encoding_ok(
                    out, "h264,640,360\n", ["libx264"], "h264_nvenc"
                )
            )
            self.assertFalse(
                _debug_hardware._encoding_ok(
                    Path(tmp) / "assente.mp4", "h264,640,360\n", ["h264_nvenc"], "h264_nvenc"
                )
            )

    def test_probe_video_ripiega_su_ffmpeg(self) -> None:
        esito = mock.Mock(returncode=0, stdout="", stderr="Video: h264, 640x360")
        with (
            mock.patch.object(_debug_hardware.shutil, "which", return_value=None),
            mock.patch.object(_debug_hardware.subprocess, "run", return_value=esito) as run,
        ):
            info = _debug_hardware._probe_video(Path("video.mp4"))
        self.assertEqual(info, "h264,640,360")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], "ffmpeg")


class TestRigaBaseline(unittest.TestCase):
    def test_riga_formatta_i_sei_campi(self) -> None:
        report = {
            "segments": [
                {"slide": 1, "duration": 30.0},
                {"slide": 2, "duration": 90.0},
            ],
            "anchors": {
                "transitions": 1,
                "anchored": 1,
                "mentions_off": [{"slide": 2}],
            },
        }
        self.assertEqual(
            riga_baseline.riga(report, "31/12/2026"),
            "| 31/12/2026 | 2 | 1/1 | 30s | ALTO | 1 |",
        )

    def test_riga_senza_ancore_e_stimata(self) -> None:
        report = {
            "segments": [{"slide": 1, "duration": 45.0}],
            "anchors": {"transitions": 0, "anchored": 0, "mentions_off": []},
        }
        self.assertEqual(
            riga_baseline.riga(report, "31/12/2026"),
            "| 31/12/2026 | 1 | 0 | 45s | STIMATA | 0 |",
        )


if __name__ == "__main__":
    unittest.main()
