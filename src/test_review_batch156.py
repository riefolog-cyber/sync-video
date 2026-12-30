#!/usr/bin/env python3
"""Batch 156: foglio anteprime della lezione (``<video>.anteprime.png``).

Verifica:
- `anteprime.foglio_anteprime` costruisce la griglia (colonne x righe), salta
  le slide illeggibili, rispetta `max_slide`, e non esplode con durate sporche;
- `pipeline_accessori._scrivi_foglio_anteprime` scrive il PNG accanto al video e un errore
  resta un avviso (accessorio: mai fatale).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import anteprime
import pipeline_accessori


def _slide(base: Path, nome: str, size: tuple[int, int] = (320, 180)) -> str:
    percorso = base / nome
    Image.new("RGB", size, (30, 60, 40)).save(percorso)
    return str(percorso)


class TestFoglioAnteprime(unittest.TestCase):
    def test_griglia_dimensioni(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = [_slide(base, f"s{i}.png") for i in range(5)]
            out = base / "foglio.png"
            scritto = anteprime.foglio_anteprime(
                slide, out, slide_ids=[1, 2, 3, 4, 5],
                durations=[10.0, 10.0, 10.0, 10.0, 10.0],
                colonne=2, larghezza_cella=200,
            )
            self.assertEqual(scritto, out)
            with Image.open(out) as img:
                self.assertEqual(img.format, "PNG")
                # 5 slide su 2 colonne = 3 righe; cella 200 x (112 + 34).
                self.assertEqual(img.size, (400, 3 * 146))

    def test_slide_illeggibile_saltata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            buona = _slide(base, "buona.png")
            rotta = base / "rotta.png"
            rotta.write_bytes(b"non e' un'immagine")
            out = base / "foglio.png"
            scritto = anteprime.foglio_anteprime([str(rotta), buona], out, colonne=4)
            self.assertEqual(scritto, out)
            with Image.open(out) as img:
                self.assertEqual(img.width, 4 * anteprime.LARGHEZZA_CELLA)

    def test_niente_da_disegnare(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(anteprime.foglio_anteprime([], base / "f.png"))
            rotta = base / "rotta.png"
            rotta.write_bytes(b"x")
            self.assertIsNone(anteprime.foglio_anteprime([str(rotta)], base / "f.png"))

    def test_limite_slide_e_colonne_minime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = [_slide(base, f"s{i}.png") for i in range(4)]
            out = base / "foglio.png"
            scritto = anteprime.foglio_anteprime(
                slide, out, colonne=0, max_slide=2, larghezza_cella=100
            )
            self.assertEqual(scritto, out)
            with Image.open(out) as img:
                # colonne<=0 vale 1: una colonna, due righe.
                self.assertEqual(img.width, 100)
                self.assertEqual(img.height, 2 * (round(180 * 100 / 320) + 34))

    def test_durate_sporche_non_rompono(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = [_slide(base, "a.png"), _slide(base, "b.png")]
            out = base / "foglio.png"
            scritto = anteprime.foglio_anteprime(
                slide, out, durations=["rotto", 5.0],  # type: ignore[list-item]
            )
            self.assertEqual(scritto, out)


class TestMainFoglioAnteprime(unittest.TestCase):
    def test_scrive_accanto_al_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            slide = [_slide(base, "a.png"), _slide(base, "b.png")]
            with self.assertLogs("slide2video", level="INFO") as logs:
                pipeline_accessori._scrivi_foglio_anteprime(video, [1, 2], [10.0, 10.0], slide)
            self.assertTrue((base / "video_finale.anteprime.png").is_file())
        self.assertIn("Foglio anteprime", "\n".join(str(r) for r in logs.output))

    def test_errore_resta_avviso(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            anteprime, "foglio_anteprime", side_effect=RuntimeError("disco pieno")
        ), self.assertLogs("slide2video", level="WARNING") as logs:
            pipeline_accessori._scrivi_foglio_anteprime(Path(tmp) / "v.mp4", [1], [1.0], ["a.png"])
        self.assertIn("non scritto", "\n".join(str(r) for r in logs.output))


if __name__ == "__main__":
    unittest.main()
