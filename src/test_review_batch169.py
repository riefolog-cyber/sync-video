#!/usr/bin/env python3
"""Batch 169: il test end-to-end cerca il modello dove la CI lo salva.

`test_00_isolamento_suite` sposta `config.CACHE_DIR` in una cartella
temporanea. Il test end-to-end leggeva `config.DEFAULT_EMBEDDING_CACHE_DIR`,
che segue `CACHE_DIR`: il modello scaricato dalla CI in `.cache/embedding_model`
risultava assente e il job notturno falliva su tre test (run 52276941229, tutti
e tre i Python della matrice).

Qui si ferma il difetto: la "cartella vera" del modello e'
`.cache/embedding_model` del progetto, o quella di `EMBEDDING_CACHE_DIR`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
from test_end_to_end_minimo import _cartella_embedding_reale


class TestCartellaModello(unittest.TestCase):
    def test_il_default_e_quella_del_progetto(self) -> None:
        ambiente = {k: v for k, v in os.environ.items() if k != "EMBEDDING_CACHE_DIR"}
        with mock.patch.dict(os.environ, ambiente, clear=True):
            cartella = Path(_cartella_embedding_reale())
        self.assertEqual(cartella, Path(config.BASE_DIR) / ".cache" / "embedding_model")

    def test_l_isolamento_della_suite_non_cambia_la_cartella(self) -> None:
        # E' il caso che ha rotto il notturno: cache della suite altrove, modello
        # nel progetto.
        with tempfile.TemporaryDirectory() as tmp:
            ambiente = {k: v for k, v in os.environ.items() if k != "EMBEDDING_CACHE_DIR"}
            ambiente["SYNC_VIDEO_CACHE_DIR"] = tmp
            with mock.patch.dict(os.environ, ambiente, clear=True):
                cartella = Path(_cartella_embedding_reale())
        self.assertEqual(cartella, Path(config.BASE_DIR) / ".cache" / "embedding_model")
        self.assertNotIn(tmp, str(cartella))

    def test_la_variabile_ha_la_precedenza(self) -> None:
        with mock.patch.dict(os.environ, {"EMBEDDING_CACHE_DIR": "  /tmp/modello  "}):
            # Confronto fra Path: la stessa stringa si normalizza diversamente
            # su Windows (`\tmp\modello`).
            self.assertEqual(Path(_cartella_embedding_reale()), Path("/tmp/modello"))


if __name__ == "__main__":
    unittest.main()
