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

    def test_aggiorna_sostituisce_la_stessa_data(self) -> None:
        testo = (
            "| data | slide | ancore | durata minima | fiducia | dubbi |\n"
            "|---|---|---|---|---|---|\n"
            "| 30/12/2026 | 1 | 0 | 45s | STIMATA | 0 |\n"
        )
        nuova = "| 30/12/2026 | 2 | 1/1 | 30s | ALTO | 0 |"
        risultato = riga_baseline.aggiorna(testo, nuova, "30/12/2026")
        self.assertEqual(risultato.count("| 30/12/2026 |"), 1)
        self.assertIn(nuova, risultato)

    def test_aggiorna_aggiunge_in_fondo_senza_toccare_altre_tabelle(self) -> None:
        testo = (
            "| data | slide | ancore | durata minima | fiducia | dubbi |\n"
            "|---|---|---|---|---|---|\n"
            "| 30/12/2026 | 1 | 0 | 45s | STIMATA | 0 |\n\n"
            "| altra | tabella |\n"
        )
        nuova = "| 31/12/2026 | 1 | 1/1 | 45s | ALTO | 0 |"
        risultato = riga_baseline.aggiorna(testo, nuova, "31/12/2026")
        righe = risultato.splitlines()
        indice = righe.index(nuova)
        self.assertEqual(righe[indice - 1].split("|")[1].strip(), "30/12/2026")
        self.assertIn("| altra | tabella |", risultato)

    def test_aggiorna_senza_tabella_solleva(self) -> None:
        with self.assertRaises(ValueError):
            riga_baseline.aggiorna("testo senza tabella", "| x |", "31/12/2026")

    def test_ultima_e_confronto(self) -> None:
        righe = [
            "| data | slide | ancore | durata minima | fiducia | dubbi |",
            "|---|---|---|---|---|---|",
            "| 30/12/2026 | 1 | 0 | 45s | STIMATA | 0 |",
            "| 31/12/2026 | 2 | 1/1 | 1h05m00s | ALTO | 1 |",
        ]
        vecchia = riga_baseline.ultima(righe)
        assert vecchia is not None
        self.assertEqual(vecchia[0], "31/12/2026")
        differenze = riga_baseline.confronto(
            vecchia, ["31/12/2026", "3", "1/1", "1m30s", "ALTO", "0"]
        )
        self.assertTrue(any("durata minima" in d and "-3810s" in d for d in differenze))
        self.assertEqual(
            riga_baseline.confronto(vecchia, vecchia), []
        )


class TestAnalysisSync(unittest.TestCase):
    def test_slide_di_altro_deck(self) -> None:
        import analysis_sync

        elementi = [{"slide": 1}, {"slide": 5}, {"slide": "x"}, "non dict"]
        self.assertEqual(analysis_sync.slide_di_altro_deck(elementi, 4), [5])
        self.assertEqual(analysis_sync.slide_di_altro_deck(elementi, 5), [])


if __name__ == "__main__":
    unittest.main()
