#!/usr/bin/env python3
"""Batch 150: tema Inchiostro (riepilogo e indice) e `quote` una volta sola.

Verifica:
- il tema "Inchiostro" e' davvero quello applicato: titoli in serif, testatina
  a doppio filetto sul riepilogo e sull'indice, e nessun nome di tema vecchio
  rimasto nei commenti delle due pagine;
- `_timeline` quota il nome del video UNA volta e non a ogni barra/orario
  (stesso href di `_href_tempo`, nome con spazi e parentesi compreso).
"""

from __future__ import annotations

import unittest
from unittest import mock
from urllib.parse import quote

import lezioni
import riepilogo


class TestTemaInchiostro(unittest.TestCase):
    def test_riepilogo_editoriale(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("/* \"Inchiostro\"", css)
        self.assertIn("ui-serif", css)
        self.assertIn("border-top: 4px double var(--accento);", css)
        self.assertIn("--raggio: 4px;", css)
        self.assertNotIn("Meridiana", css)

    def test_indice_editoriale(self) -> None:
        css = lezioni._CSS_INDICE
        self.assertIn("/* Tema \"Inchiostro\"", css)
        self.assertIn("ui-serif", css)
        self.assertIn("border-bottom: 3px double var(--bordo2);", css)
        self.assertNotIn("Meridiana", css)

    def test_pagina_senza_nomi_di_tema_vecchi(self) -> None:
        pagina = riepilogo.riepilogo_html({"segments": []}, "video_finale.mp4")
        for vecchio in ("Meridiana", "Faro", "Aurora", "Prisma"):
            self.assertNotIn(vecchio, pagina)

    def test_titolo_in_serif_sulla_pagina(self) -> None:
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertRegex(pagina, r"h1 \{ font: 700 [^}]*ui-serif")


class TestQuoteUnaVoltaSola(unittest.TestCase):
    def _segmenti(self, quanti: int) -> list[dict[str, object]]:
        return [
            {"slide": i + 1, "start": float(i * 10), "end": float((i + 1) * 10)}
            for i in range(quanti)
        ]

    def test_quote_chiamata_una_volta_per_la_riga_di_tempo(self) -> None:
        reale = quote
        chiamate = 0

        def contatore(
            string: str,
            safe: str = "/",
            encoding: str | None = None,
            errors: str | None = "strict",
        ) -> str:
            nonlocal chiamate
            chiamate += 1
            return reale(string, safe, encoding, errors)

        with mock.patch.object(riepilogo, "quote", side_effect=contatore):
            html = riepilogo._timeline(
                self._segmenti(40), [], [], 400.0, "video_finale.mp4"
            )
        self.assertEqual(chiamate, 1)
        self.assertIn('href="video_finale.mp4#t=0"', html)
        self.assertIn('href="video_finale.mp4#t=390"', html)

    def test_href_di_un_nome_con_spazi_e_parentesi(self) -> None:
        nome = "Lezione 1 [bozza] (2026).mp4"
        html = riepilogo._timeline(self._segmenti(3), [], [], 30.0, nome)
        atteso = f'href="{quote(nome)}#t=10"'
        self.assertIn(atteso, html)
        # Un nome non sicuro non produce alcun link al video.
        cattivo = riepilogo._timeline(self._segmenti(3), [], [], 30.0, "javascript:x.mp4")
        self.assertNotIn("#t=", cattivo)


if __name__ == "__main__":
    unittest.main()
