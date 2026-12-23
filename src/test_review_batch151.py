#!/usr/bin/env python3
"""Batch 151: la diagnostica hardware non resta appesa su ffmpeg/ffprobe.

Verifica:
- ogni `subprocess.run` di `_debug_hardware.py` dichiara un `timeout` (come
  gia' faceva mypy cross-platform): un binario bloccato non deve tenere ferma
  la diagnostica ne' il passo CI;
- `_probe_video` degrada a stringa vuota se il probe scade, e se ffprobe scade
  ripiega su `ffmpeg -i` invece di propagare l'eccezione.
"""

from __future__ import annotations

import ast
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import _debug_hardware as dh

RADICE = Path(__file__).resolve().parent


def _chiamate_subprocess_run() -> list[ast.Call]:
    albero = ast.parse((RADICE / "_debug_hardware.py").read_text(encoding="utf-8"))
    return [
        nodo
        for nodo in ast.walk(albero)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and nodo.func.attr == "run"
        and isinstance(nodo.func.value, ast.Name)
        and nodo.func.value.id == "subprocess"
    ]


class TestTimeoutDiagnostica(unittest.TestCase):
    def test_ogni_subprocess_ha_un_timeout(self) -> None:
        chiamate = _chiamate_subprocess_run()
        self.assertGreaterEqual(len(chiamate), 4)
        senza = [
            c.lineno
            for c in chiamate
            if not any(kw.arg == "timeout" for kw in c.keywords)
        ]
        self.assertEqual(senza, [], "chiamate subprocess.run senza timeout in _debug_hardware.py")

    def test_probe_video_regge_il_timeout(self) -> None:
        scaduto = subprocess.TimeoutExpired(["ffmpeg"], dh._FFMPEG_TIMEOUT)
        with (
            mock.patch.object(dh.shutil, "which", return_value=None),
            mock.patch.object(dh.subprocess, "run", side_effect=scaduto),
        ):
            self.assertEqual(dh._probe_video(Path("video.mp4")), "")

    def test_probe_video_ripiega_su_ffmpeg_se_ffprobe_scade(self) -> None:
        scaduto = subprocess.TimeoutExpired(["ffprobe"], dh._FFMPEG_TIMEOUT)
        esito = subprocess.CompletedProcess(["ffmpeg"], 0, stdout="h264,640,360", stderr="")
        with (
            mock.patch.object(dh.shutil, "which", return_value="C:/ffprobe.exe"),
            mock.patch.object(dh.subprocess, "run", side_effect=[scaduto, esito]) as run,
        ):
            info = dh._probe_video(Path("video.mp4"))
        self.assertIn("h264", info)
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
