#!/usr/bin/env python3
"""Batch 150: contratto del tema grafico (riepilogo e indice) e `quote` una volta.

Verifica:
- il tema "Bauhaus" e' quello applicato: titoli in maiuscolo pesante, blocco
  colorato in cima al hero, testatina spessa sull'indice, e nessun nome di
  tema vecchio rimasto nel CSS o nella pagina;
- `_timeline` quota il nome del video UNA volta e non a ogni barra/orario
  (stesso href di `_href_tempo`, nome con spazi e parentesi compreso).
"""

from __future__ import annotations

import re
import unittest
from unittest import mock
from urllib.parse import quote

import lezioni
import riepilogo


class TestTemaBauhaus(unittest.TestCase):
    def test_riepilogo_a_blocchi(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("/* \"Bauhaus\"", css)
        self.assertIn("border-top: 10px solid var(--accento);", css)
        self.assertIn("--raggio: 0px;", css)
        self.assertNotIn("Inchiostro", css)

    def test_indice_a_blocchi(self) -> None:
        css = lezioni._CSS_INDICE
        self.assertIn("/* Tema \"Bauhaus\"", css)
        self.assertIn("border-bottom: 6px solid var(--bordo);", css)
        self.assertIn("text-transform: uppercase;", css)
        self.assertNotIn("Inchiostro", css)

    def test_pagina_senza_nomi_di_tema_vecchi(self) -> None:
        pagina = riepilogo.riepilogo_html({"segments": []}, "video_finale.mp4")
        for vecchio in ("Inchiostro", "Meridiana", "Faro", "Aurora", "Prisma"):
            self.assertNotIn(vecchio, pagina)

    def test_titolo_in_maiuscolo_pesante(self) -> None:
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertRegex(
            pagina,
            re.compile(r"h1 \{[^}]*font-weight: 900; text-transform: uppercase;", re.S),
        )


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
