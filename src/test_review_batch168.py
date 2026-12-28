#!/usr/bin/env python3
"""Batch 168: la cartella temporanea del render non resta sul disco.

`TemporaryDirectory` ignora gli errori di permesso alla chiusura: su Windows un
handle appena chiuso da ffmpeg (o dall'antivirus) fa fallire `rmtree` e la
cartella resta in giro con i PNG dentro. Visto sul campo: una `s2v_render_*` per
ogni render e una `syncvideo_fr_*` per ogni verifica dei frame, tutte nella
cartella del progetto. `_CartellaTemporanea` riprova e, se non basta, lo dice
nel log.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import video


class TestCartellaTemporanea(unittest.TestCase):
    def test_riprova_e_alla_fine_cancella(self) -> None:
        vero_rmtree = shutil.rmtree
        chiamate: list[str] = []

        def a_volte_fallisce(percorso: str) -> None:
            chiamate.append(percorso)
            if len(chiamate) == 1:
                raise PermissionError(13, "in uso", percorso)
            vero_rmtree(percorso)

        with tempfile.TemporaryDirectory() as esterna:
            cartella = Path(esterna) / "lavoro"
            cartella.mkdir()
            (cartella / "seg_0000.png").write_bytes(b"x")
            with mock.patch.object(video.shutil, "rmtree", side_effect=a_volte_fallisce):
                video._CartellaTemporanea._rmtree(str(cartella))
            self.assertFalse(cartella.exists())
        self.assertEqual(len(chiamate), 2)

    def test_se_fallisce_sempre_avvisa_e_non_solleva(self) -> None:
        with (
            mock.patch.object(
                video.shutil, "rmtree", side_effect=PermissionError(13, "in uso")
            ),
            self.assertLogs("slide2video", level="WARNING") as log,
        ):
            video._CartellaTemporanea._rmtree("cartella-che-resta")
        self.assertTrue(any("Cartella temporanea non rimossa" in r for r in log.output))
        self.assertEqual(len(log.output), 1)

    def test_uscita_pulita_cancella_la_cartella(self) -> None:
        with video._CartellaTemporanea(prefix="s2v_render_test_") as tmp:
            lavoro = Path(tmp)
            (lavoro / "concat.txt").write_text("x", encoding="utf-8")
            self.assertTrue(lavoro.is_dir())
        self.assertFalse(lavoro.exists())

    def test_render_e_verifica_usano_la_cartella_che_riprova(self) -> None:
        # Il punto del batch: render, verifica dei frame e anteprime devono
        # usare questa classe, non `TemporaryDirectory` che tace sugli errori.
        sorgente = Path(video.__file__).read_text(encoding="utf-8")
        for prefisso in ("s2v_render_", "syncvideo_ref_", "syncvideo_fr_", "syncvideo_preview_"):
            self.assertIn(f'"{prefisso}"', sorgente)
            self.assertNotIn(f'tempfile.TemporaryDirectory(prefix="{prefisso}"', sorgente)
        # La cartella del WAV di ripiego si cancella all'uscita: stesso helper,
        # cosi' anche li' i ritentativi contano.
        self.assertIn("atexit.register(_CartellaTemporanea._rmtree", sorgente)
        self.assertNotIn("atexit.register(shutil.rmtree", sorgente)


if __name__ == "__main__":
    unittest.main()
