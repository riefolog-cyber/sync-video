#!/usr/bin/env python3
"""Batch 162: i token del tema in un posto solo (`src/tema.py`).

Verifica:
- riepilogo e indice partono dai blocchi generati da `tema.py`;
- il CSS nasce dai dizionari: cambiando un valore in `tema.SCURO`, cambia
  anche l'output (nessuna copia "cotta" da qualche parte);
- i tre temi del riepilogo coprono gli stessi token colorati, e l'indice ha i
  token condivisi piu' i due sfondi delle pillole;
- i meta `theme-color` delle due pagine vengono dagli stessi dizionari;
- nel corpo del CSS delle pagine non restano colori di palette scritti a mano.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

import lezioni
import riepilogo
import tema


def _colorati(palette: dict[str, str]) -> set[str]:
    return {k for k, v in palette.items() if re.fullmatch(r"#[0-9a-fA-F]{3,6}", v)}


class TestTemaUnico(unittest.TestCase):
    def test_le_pagine_partono_dai_blocchi_di_tema(self) -> None:
        self.assertTrue(riepilogo._CSS_RIEPILOGO.startswith(tema.blocco_riepilogo()))
        self.assertTrue(lezioni._CSS_INDICE.startswith(tema.blocco_indice()))

    def test_token_generati_dai_dizionari(self) -> None:
        riep = tema.blocco_riepilogo()
        self.assertIn(f"--bg: {tema.SCURO['bg']};", riep)
        self.assertIn(f"--bg: {tema.CHIARO['bg']};", riep)
        self.assertIn(f"--accento: {tema.CONTRASTO['accento']};", riep)
        self.assertIn(f"--raggio: {tema.CONTRASTO['raggio']};", riep)
        # L'indice non usa raggio/ombra/colori semantici: non devono finirci.
        self.assertNotIn("--raggio:", tema.blocco_indice())
        self.assertNotIn("--ko:", tema.blocco_indice())

    def test_indice_ha_i_condivisi_piu_gli_sfondi(self) -> None:
        indice = tema.blocco_indice()
        for nome in tema.TOKEN_CONDIVISI:
            with self.subTest(token=nome):
                self.assertIn(f"--{nome}: {tema.SCURO[nome]};", indice)
        self.assertIn(f"--ok-sfondo: {tema.SFONDI_INDICE_SCURO['ok-sfondo']};", indice)
        self.assertIn(
            f"--attesa-sfondo: {tema.SFONDI_INDICE_CHIARO['attesa-sfondo']};", indice
        )

    def test_i_tre_temi_hanno_gli_stessi_token_colorati(self) -> None:
        base = _colorati(tema.SCURO)
        self.assertTrue(base)
        self.assertEqual(_colorati(tema.CHIARO), base)
        self.assertEqual(_colorati(tema.CONTRASTO), base)

    def test_cambiare_la_palette_cambia_il_css(self) -> None:
        originale = tema.SCURO["pannello-alto"]
        try:
            tema.SCURO["pannello-alto"] = "#123456"
            self.assertIn("--pannello-alto: #123456;", tema.blocco_riepilogo())
            self.assertIn("--pannello-alto: #123456;", tema.blocco_indice())
        finally:
            tema.SCURO["pannello-alto"] = originale
        self.assertNotIn("--pannello-alto: #123456;", tema.blocco_riepilogo())


class TestPagineUsanoIlTema(unittest.TestCase):
    def test_theme_color_dai_dizionari(self) -> None:
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertIn(f'content="{tema.SCURO["bg"]}"', pagina)
        self.assertIn(f'content="{tema.CHIARO["bg"]}"', pagina)
        with tempfile.TemporaryDirectory() as tmp:
            indice = lezioni.indice_html(Path(tmp))
        self.assertIn(f'content="{tema.SCURO["bg"]}"', indice)
        self.assertIn(f'content="{tema.CHIARO["bg"]}"', indice)

    def test_corpo_del_css_senza_palette_scritta_a_mano(self) -> None:
        distintivi = (
            tema.SCURO["pannello-alto"],
            tema.SCURO["accento"],
            tema.CHIARO["pannello-alto"],
            tema.CHIARO["accento"],
            tema.SCURO["pannello"],
            tema.CHIARO["pannello"],
        )
        corpo = riepilogo._CSS_RIEPILOGO[len(tema.blocco_riepilogo()) :]
        corpo_indice = lezioni._CSS_INDICE[len(tema.blocco_indice()) :]
        for valore in distintivi:
            with self.subTest(valore=valore):
                self.assertNotIn(valore, corpo)
                self.assertNotIn(valore, corpo_indice)


if __name__ == "__main__":
    unittest.main()
