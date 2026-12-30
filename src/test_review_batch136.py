#!/usr/bin/env python3
"""Batch 136: confronto tempi robusto, cache senza symlink, link ai dubbi, annulla fix.

Verifica:
- lo storico dei tempi non tratta una fase mancante come 0 secondi;
- --cache-du non segue i symlink (ne' in cartella ne' in cima);
- \"Cosa guardare a mano\" apre il video al punto del dubbio, solo se il video c'e';
- --annulla-fix ripristina il backup o rimuove un override creato da zero.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

import cache_maintenance
import config
import riepilogo
import timeline_override


def _report(mentions_off: list[dict[str, object]] | None = None) -> dict[str, object]:
    return {
        "schema_report": "2",
        "segments": [
            {"slide": 1, "start": 0.0, "end": 120.0, "duration": 120.0},
            {"slide": 2, "start": 120.0, "end": 150.0, "duration": 30.0},
        ],
        "anchors": {
            "transitions": 1,
            "anchored": 1,
            "unanchored_slides": [],
            "mentions_off": mentions_off or [],
        },
        "notes": {"tempi": {"ocr": 8, "trascrizione": 207, "sincronizzazione": 3}},
    }


class TestConfrontoTempi(unittest.TestCase):
    def _cache(self, tmp: str, voce: dict[str, object]) -> Path:
        cache = Path(tmp)
        (cache / "timing_history.jsonl").write_text(
            json.dumps(voce) + "\n", encoding="utf-8"
        )
        return cache

    def test_fase_mancante_non_diventa_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._cache(tmp, {"ocr": 8.0, "transcribe": None})
            confronto = riepilogo._confronto_tempi(
                {"ocr": 8.0, "trascrizione": 207.0}, cache
            )
            self.assertEqual(confronto, "")

    def test_fase_sporca_non_diventa_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._cache(tmp, {"ocr": 8.0, "transcribe": "boh"})
            confronto = riepilogo._confronto_tempi(
                {"ocr": 8.0, "trascrizione": 207.0}, cache
            )
            self.assertEqual(confronto, "")

    def test_confronto_valido_resta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._cache(tmp, {"ocr": 8.0, "transcribe": 197.0})
            confronto = riepilogo._confronto_tempi(
                {"ocr": 8.0, "trascrizione": 207.0}, cache
            )
            self.assertIn("trascrizione +10 s", confronto)


class TestCacheSenzaSymlink(unittest.TestCase):
    def _symlink(self, link: Path, target: Path) -> bool:
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            return False
        return True

    def test_dir_size_ignora_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fuori = base / "fuori.bin"
            fuori.write_bytes(b"x" * 5000)
            cartella = base / "cache"
            cartella.mkdir()
            (cartella / "vero.bin").write_bytes(b"y" * 10)
            if not self._symlink(cartella / "link.bin", fuori):
                self.skipTest("symlink non disponibili")
            self.assertEqual(cache_maintenance._dir_size(cartella), 10)

    def test_cache_du_non_segue_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fuori = base / "fuori.bin"
            fuori.write_bytes(b"x" * 5000)
            cache = base / "cache"
            cache.mkdir()
            if not self._symlink(cache / "link.bin", fuori):
                self.skipTest("symlink non disponibili")
            righe = dict(cache_maintenance.cache_disk_usage_completo(cache)[0])
            self.assertLess(righe["link.bin"], 1000)


class TestLinkDubbi(unittest.TestCase):
    DUBBIO: ClassVar[list[dict[str, object]]] = [
        {"slide": 2, "mention": 60.0, "declared": 75.0}
    ]

    def test_dubbio_apre_il_video_al_secondo(self) -> None:
        pagina = riepilogo.riepilogo_html(_report(self.DUBBIO), "video_finale.mp4")
        self.assertIn('href="video_finale.mp4#t=75"', pagina)
        self.assertIn("Guarda il punto a 1m15s", pagina)

    def test_senza_video_o_condiviso_nessun_link(self) -> None:
        secco = riepilogo.riepilogo_html(
            _report(self.DUBBIO), "video_finale.mp4", dry_run=True
        )
        self.assertNotIn("#t=75", secco)
        condiviso = riepilogo.riepilogo_html(
            _report(self.DUBBIO), "video_finale.mp4", condiviso=True
        )
        self.assertNotIn("#t=75", condiviso)


class TestAnnullaFix(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.path = self.base / "timeline_override.json"

    def test_creato_da_zero_viene_rimosso(self) -> None:
        timeline_override.aggiorna_file(self.path, {5: 252.0})
        self.assertTrue(self.path.exists())
        self.assertEqual(timeline_override.annulla_file(self.path), "rimosso")
        self.assertFalse(self.path.exists())
        self.assertFalse(Path(str(self.path) + ".bak").exists())

    def test_file_manuale_viene_ripristinato(self) -> None:
        self.path.write_text('{"5": 252.0}\n', encoding="utf-8")
        timeline_override.aggiorna_file(self.path, {9: 431.0})
        self.assertEqual(timeline_override.annulla_file(self.path), "ripristinato")
        self.assertEqual(timeline_override.leggi_override(self.path), {5: 252.0})
        # Un secondo annulla non cancella il file ripristinato.
        self.assertEqual(timeline_override.annulla_file(self.path), "niente")
        self.assertTrue(self.path.exists())

    def test_cli_e_dispatch(self) -> None:
        self.assertFalse(config.parse_args([]).annulla_fix)
        self.assertTrue(config.parse_args(["--annulla-fix"]).annulla_fix)
        with self.assertRaises(SystemExit):
            config.parse_args(["--annulla-fix", "--solo-riepilogo"])
        self.path.write_text('{"5": 252.0}\n', encoding="utf-8")
        timeline_override.aggiorna_file(self.path, {9: 431.0})
        import main as m

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            m.main(["--annulla-fix", "--timeline-override", str(self.path)])
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(timeline_override.leggi_override(self.path), {5: 252.0})


if __name__ == "__main__":
    unittest.main()
