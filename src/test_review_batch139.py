#!/usr/bin/env python3
"""Review batch 139: hash non crittografici e lettura cache senza stat.

- Gli hash di cache/impronta non sono sicurezza: vanno dichiarati tali
  (`usedforsecurity=False`) come gia' fa transcription, altrimenti su un
  Python/OpenSSL in modalita' FIPS sollevano.
- `load_cache` leggeva `path.exists()` prima di `read_text()`: una syscall in
  piu' e una corsa fra controllo e lettura.
- In riepilogo la regola "nessun dubbio" era scritta due volte.
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import ocr
import pipeline_cache
import riepilogo
import semantic_sync
import video_riuso


class TestHashNonSicuri(unittest.TestCase):
    def test_file_hash_dichiara_non_sicuro(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            percorso = Path(tmp) / "dati.bin"
            percorso.write_bytes(b"contenuto di prova")
            vero = hashlib.md5
            chiamate: list[dict[str, object]] = []

            def finto(*args: Any, **kwargs: Any) -> Any:
                chiamate.append(dict(kwargs))
                return vero(*args, **kwargs)

            pipeline_cache._HASH_CACHE.clear()
            with mock.patch.object(pipeline_cache.hashlib, "md5", side_effect=finto):
                esito = pipeline_cache.file_hash(percorso)
        self.assertEqual(esito, hashlib.md5(b"contenuto di prova").hexdigest())
        self.assertEqual(chiamate, [{"usedforsecurity": False}])
        pipeline_cache._HASH_CACHE.clear()

    def test_altri_hash_di_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            percorso = Path(tmp) / "v.m4a"
            percorso.write_bytes(b"audio")
            chiamate: list[dict[str, object]] = []
            vero = hashlib.sha1

            def finto(*args: Any, **kwargs: Any) -> Any:
                chiamate.append(dict(kwargs))
                return vero(*args, **kwargs)

            with mock.patch.object(video_riuso.hashlib, "sha1", side_effect=finto):
                video_riuso._sha1_file(percorso)
                video_riuso._percorso_marca(percorso, Path(tmp))
            self.assertEqual(len(chiamate), 2)
            self.assertTrue(all(c == {"usedforsecurity": False} for c in chiamate))

            with mock.patch.object(semantic_sync.hashlib, "sha1", side_effect=finto):
                semantic_sync._chiave_testo("ciao")
                semantic_sync._embed_cache_key("id", ["ciao"])
            self.assertEqual(len(chiamate), 4)

            with mock.patch.object(ocr.hashlib, "md5", side_effect=finto):
                ocr._file_md5(percorso)
            self.assertEqual(chiamate[-1], {"usedforsecurity": False})


class TestLoadCacheSenzaStat(unittest.TestCase):
    def test_file_assente_non_usa_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(Path, "exists", side_effect=AssertionError("stat inutile")):
                self.assertIsNone(pipeline_cache.load_cache("manca", cache_dir=base))

    def test_file_valido(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "chiave.json").write_text('{"a": 1}', encoding="utf-8")
            with mock.patch.object(Path, "exists", side_effect=AssertionError("stat inutile")):
                self.assertEqual(pipeline_cache.load_cache("chiave", cache_dir=base), {"a": 1})
            (base / "lista.json").write_text("[1, 2]", encoding="utf-8")
            self.assertIsNone(pipeline_cache.load_cache("lista", cache_dir=base))


class TestNessunDubbioHelper(unittest.TestCase):
    def test_regola_unica(self) -> None:
        self.assertTrue(riepilogo._e_nessun_dubbio(["Niente: tutti i confini sono quelli."]))
        self.assertTrue(riepilogo._e_nessun_dubbio(["Nessuna pagina: nessun confine."]))
        self.assertTrue(riepilogo._e_nessun_dubbio(["Una sola pagina: non c'e' nessun confine."]))
        self.assertFalse(riepilogo._e_nessun_dubbio([]))
        self.assertFalse(riepilogo._e_nessun_dubbio(["Niente", "Una cosa"]))
        self.assertFalse(riepilogo._e_nessun_dubbio(["Un confine da controllare a mano."]))

    def test_pagina_verde_coerente_col_verdetto(self) -> None:
        tutto_ok: dict[str, object] = {
            "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
            "anchors": {"transitions": 0, "anchored": 0, "unanchored_slides": []},
        }
        pagina = riepilogo.riepilogo_html(tutto_ok, "video.mp4")
        self.assertIn('class="dubbi nessuno"', pagina)
        self.assertIn("Tutto verificato", pagina)


if __name__ == "__main__":
    unittest.main()
