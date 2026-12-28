#!/usr/bin/env python3
"""Batch 142: indice statico delle lezioni in ``lezioni/index.html``.

Verifica:
- la pagina e' autonoma (niente script, niente URL esterni) e i nomi delle
  lezioni sono escapati;
- ``scrivi_indice`` scrive solo se ``lezioni/`` esiste, e in modo atomico;
- la fine di una run con ``--lezione`` e la fine di ``--tutte-le-lezioni``
  aggiornano l'indice (best-effort).
"""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import lezioni
import lezioni_batch
import main


def _cartella_lezione(base: Path, nome: str, *, video: str | None = "video_finale.mp4") -> Path:
    cartella = base / "lezioni" / nome
    cartella.mkdir(parents=True, exist_ok=True)
    if video:
        (cartella / video).write_bytes(b"v")
    return cartella


class TestIndiceHtml(unittest.TestCase):
    def test_pagina_autonoma_con_link_e_badge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            storia = _cartella_lezione(base, "storia")
            (storia / "riepilogo.html").write_text("x", encoding="utf-8")
            (storia / ".cache").mkdir()
            (storia / ".cache" / "sync_report.json").write_text("{}", encoding="utf-8")
            _cartella_lezione(base, "prova", video=None)
            pagina = lezioni.indice_html(base)
        bassa = pagina.lower()
        self.assertNotIn("<script", bassa)
        self.assertNotIn("http://", bassa)
        self.assertNotIn("https://", bassa)
        self.assertNotIn("javascript:", bassa)
        self.assertIn('href="storia/video_finale.mp4"', pagina)
        self.assertIn('href="storia/riepilogo.html"', pagina)
        self.assertIn("prova", pagina)
        self.assertIn("2 lezione/i", pagina)
        self.assertIn('class="badge si">video', pagina)
        self.assertIn('class="badge no">video', pagina)

    def test_nome_escapato(self) -> None:
        voci = [
            lezioni.LezioneInfo(
                nome='<script>alert("x")</script>',
                video="video_finale.mp4",
                riepilogo=False,
                report=False,
            )
        ]
        with mock.patch.object(lezioni, "elenca", return_value=voci):
            pagina = lezioni.indice_html(Path("."))
        self.assertNotIn("<script>alert", pagina)
        self.assertIn("&lt;script&gt;", pagina)
        self.assertIn("&quot;x&quot;", pagina)

    def test_elenco_vuoto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "lezioni").mkdir()
            pagina = lezioni.indice_html(base)
        self.assertIn("Nessuna lezione", pagina)
        self.assertIn("--lezione NOME", pagina)

    def test_scrivi_indice_solo_se_esiste_lezioni(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(lezioni.scrivi_indice(base))
            self.assertFalse((base / "lezioni").exists())
            _cartella_lezione(base, "storia")
            scritto = lezioni.scrivi_indice(base)
            self.assertEqual(scritto, base / "lezioni" / "index.html")
            assert scritto is not None
            self.assertIn("storia", scritto.read_text(encoding="utf-8"))
            self.assertEqual(list((base / "lezioni").glob("*.tmp")), [])


class TestIndiceAggiornato(unittest.TestCase):
    def test_fine_blocco_aggiorna_indice(self) -> None:
        def runner(comando: list[str], cwd: Path, emetti: object) -> tuple[int, list[str]]:
            nome = comando[comando.index("--lezione") + 1]
            _cartella_lezione(cwd, nome)
            return 0, []

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _cartella_lezione(base, "alfa", video=None)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(base, [], runner=runner)
            indice = base / "lezioni" / "index.html"
            self.assertTrue(indice.is_file())
            self.assertIn("alfa", indice.read_text(encoding="utf-8"))
            self.assertIn("video_finale.mp4", indice.read_text(encoding="utf-8"))
        self.assertEqual(codice, 0)

    def test_finally_di_main_aggiorna_indice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _cartella_lezione(base, "storia")

            def finto(argv: list[str] | None = None) -> None:
                main._STATO_RUN.lezione_base = base

            try:
                with (
                    mock.patch.object(main, "_main_impl", side_effect=finto),
                    mock.patch.object(main.pipeline_progress, "run_interrotta"),
                ):
                    main.main([])
                indice = base / "lezioni" / "index.html"
                self.assertTrue(indice.is_file())
                self.assertIn("storia", indice.read_text(encoding="utf-8"))
            finally:
                main._STATO_RUN.lezione_base = None

    def test_prepara_lezione_arma_l_indice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # La lista dei moduli la sa `config`: sono sei, non tre.
            prima = config.cache_dir_per_modulo()
            try:
                with mock.patch.object(config, "BASE_DIR", base), mock.patch.object(
                    main, "BASE_DIR", base
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual(main._STATO_RUN.lezione_base, base)
                self.assertNotEqual(main.CACHE_DIR, prima["main"])
            finally:
                config.ripristina_cache_dir(prima)
                main._STATO_RUN.lezione_base = None
            # Nessun modulo deve restare puntato alla cache della lezione:
            # e' quella che faceva ricomparire la cartella dopo la pulizia.
            self.assertEqual(config.cache_dir_per_modulo(), prima)


if __name__ == "__main__":
    unittest.main()
