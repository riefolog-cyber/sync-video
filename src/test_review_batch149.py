#!/usr/bin/env python3
"""Batch 149: indice parole riusato nel refine, LRU degli hash, guardia OCR.

Verifica:
- `_window_words` con un `TimeIndex` da' lo stesso testo della versione senza
  indice (parole ordinate e non ordinate): l'ordine si controlla una volta
  sola, non a ogni finestra (2 per candidato, fino a ~50 candidati/confine);
- `_refine_wins_under_perturbation` accetta l'indice e decide come prima;
- `monotonic_alignment` regge candidati non ordinati (normalizza e usa bisect);
- la cache degli hash file scarta la voce PIU' VECCHIA e l'accesso la rinnova;
- il fallback PPTX->PDF non nomina un `doc` mai aperto e chiude il documento
  anche quando il salvataggio fallisce.
"""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

import numpy as np

import ocr
import pipeline_cache
import semantic_sync
from chunks import TimeIndex, Word


class TestWindowWordsConIndice(unittest.TestCase):
    def test_parole_ordinate_stesso_testo(self) -> None:
        words: list[Word] = [{"word": f"w{i}", "start": 0.5 * i} for i in range(20)]
        times = [w["start"] for w in words]
        index = TimeIndex(words)
        for start, end in ((0.0, 3.0), (2.5, 9.0), (9.9, 10.0), (100.0, 200.0)):
            with self.subTest(start=start, end=end):
                self.assertEqual(
                    semantic_sync._window_words(words, times, start, end),
                    semantic_sync._window_words(words, times, start, end, index=index),
                )

    def test_parole_non_ordinate_stesso_testo(self) -> None:
        words: list[Word] = [
            {"word": "prima", "start": 5.0},
            {"word": "seconda", "start": 1.0},
            {"word": "terza", "start": 3.0},
        ]
        times = [w["start"] for w in words]
        index = TimeIndex(words)
        self.assertFalse(index.ordered)
        con_indice = semantic_sync._window_words(words, times, 0.0, 4.0, index=index)
        self.assertEqual(con_indice, semantic_sync._window_words(words, times, 0.0, 4.0))
        self.assertEqual(con_indice, "seconda terza")


class TestPerturbazioneConIndice(unittest.TestCase):
    def test_stessa_decisione_con_e_senza_indice(self) -> None:
        words: list[Word] = [
            {"word": "alfa", "start": 0.0},
            {"word": "beta", "start": 2.0},
            {"word": "gamma", "start": 4.0},
            {"word": "delta", "start": 6.0},
        ]
        times = [w["start"] for w in words]
        slide_emb = np.eye(2, dtype=np.float32)

        def embed(testi: Sequence[str]) -> np.ndarray:
            out = np.zeros((len(testi), 2), dtype=np.float32)
            for i, testo in enumerate(testi):
                out[i, 0 if "alfa" in testo else 1] = 1.0
            return out

        argomenti = (words, times, 0, 1, 4.0, 2.0, slide_emb, embed, 2.0)
        senza = semantic_sync._refine_wins_under_perturbation(*argomenti)
        con = semantic_sync._refine_wins_under_perturbation(
            *argomenti, index=TimeIndex(words)
        )
        self.assertEqual(senza, con)


class TestAllineamentoMonotono(unittest.TestCase):
    def test_candidati_non_ordinati_e_duplicati(self) -> None:
        sim = np.array(
            [[0.9, 0.1], [0.8, 0.2], [0.1, 0.9], [0.0, 0.8]], dtype=np.float64
        )
        starts = semantic_sync.monotonic_alignment(sim, [[0], [3, 1, 2, 2]], min_gap=1)
        self.assertEqual(starts, [0, 2])


class TestCacheHashLru(unittest.TestCase):
    def setUp(self) -> None:
        pipeline_cache._HASH_CACHE.clear()

    def _chiave(self, path: Path) -> tuple[str, int, int]:
        stat = path.stat()
        return (str(path), stat.st_size, stat.st_mtime_ns)

    def test_scarta_la_voce_piu_vecchia(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            a = base / "a.bin"
            a.write_bytes(b"a")
            b = base / "b.bin"
            b.write_bytes(b"b")
            pipeline_cache.file_hash(a)
            pipeline_cache.file_hash(b)
            pipeline_cache.file_hash(a)  # rilettura: `a` torna in fondo, `b` e' la piu' vecchia
            for i in range(pipeline_cache._HASH_CACHE_MAX - 2):
                f = base / f"z{i}.bin"
                f.write_bytes(bytes([i]))
                pipeline_cache.file_hash(f)
            self.assertEqual(
                len(pipeline_cache._HASH_CACHE), pipeline_cache._HASH_CACHE_MAX
            )
            extra = base / "extra.bin"
            extra.write_bytes(b"e")
            pipeline_cache.file_hash(extra)  # fa scattare l'eviction
            self.assertEqual(
                len(pipeline_cache._HASH_CACHE), pipeline_cache._HASH_CACHE_MAX
            )
            self.assertIn(self._chiave(a), pipeline_cache._HASH_CACHE)
            self.assertNotIn(self._chiave(b), pipeline_cache._HASH_CACHE)


class TestFallbackPptxDoc(unittest.TestCase):
    def _modulo_pptx(self, presentazione: object) -> types.ModuleType:
        modulo = types.ModuleType("pptx")
        modulo.Presentation = lambda *_a, **_k: presentazione  # type: ignore[attr-defined]
        return modulo

    def test_fitz_open_fallito_restituisce_false(self) -> None:
        finta = mock.Mock()
        finta.slides = []
        with (
            mock.patch.dict(sys.modules, {"pptx": self._modulo_pptx(finta)}),
            mock.patch.object(ocr.fitz, "open", side_effect=RuntimeError("rotto")),
        ):
            self.assertFalse(ocr._pptx_fallback_to_pdf(Path("x.pptx"), Path("x.pdf")))

    def test_documento_chiuso_anche_se_save_fallisce(self) -> None:
        finta = mock.Mock()
        finta.slides = []
        doc = mock.Mock()
        doc.save.side_effect = RuntimeError("disco pieno")
        with (
            mock.patch.dict(sys.modules, {"pptx": self._modulo_pptx(finta)}),
            mock.patch.object(ocr.fitz, "open", return_value=doc),
        ):
            self.assertFalse(ocr._pptx_fallback_to_pdf(Path("x.pptx"), Path("x.pdf")))
        doc.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
