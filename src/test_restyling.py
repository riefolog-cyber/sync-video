#!/usr/bin/env python3
"""Restyling "Prisma": console e pagina con una sola identita' visiva.

Verifica il contratto visivo nuovo senza un browser:
- banner: doppio bordo, titolo in evidenza, riga di separazione interna,
  pallini sui dettagli, larghezza 66 rispettata anche coi colori accesi;
- sezione: titolo in grassetto, testo identico a colori spenti;
- pagina "Prisma": marchio in CSS, theme-color allineato alla palette,
  forced-colors per l'alto contrasto, skip link, nessuna risorsa esterna;
- palette: contrasto WCAG >= 4.5 su testo, tenue, accento e stati in
  tutti i temi (scuro, chiaro, contrasto); nessuna variabile CSS morta.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import riepilogo
import ui


def _banner(
    titolo: str,
    sottotitolo: str = "",
    dettagli: tuple[str, ...] = (),
    *,
    colori: bool = False,
) -> str:
    with mock.patch.object(ui, "colori_attivi", return_value=colori):
        return ui.banner(titolo, sottotitolo, list(dettagli))


def _regola(css: str, inizio: str) -> dict[str, str]:
    """Variabili-colore (``--nome: #hex``) della PRIMA regola che inizia con ``inizio``."""
    i = css.index(inizio)
    blocco = css[i : css.index("}", i)]
    return dict(re.findall(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,6})", blocco))


def _temi() -> tuple[dict[str, str], dict[str, str]]:
    """(palette scura di :root, palette chiara di prefers-color-scheme)."""
    css = riepilogo._CSS_RIEPILOGO
    scuro = _regola(css, ":root {")
    chiaro_media = css[css.index("@media (prefers-color-scheme: light)") :]
    chiaro = _regola(chiaro_media, ":root {")
    return scuro, chiaro


def _tema_contrasto() -> dict[str, str]:
    """Palette del tema manuale "Contrasto"."""
    return _regola(riepilogo._CSS_RIEPILOGO, "html:has(#tema-contrasto:checked) {")


def _luminanza(colore: str) -> float:
    """Luminanza relativa WCAG di un colore #rgb / #rrggbb."""
    hex_ = colore.lstrip("#")
    if len(hex_) == 3:
        hex_ = "".join(c * 2 for c in hex_)
    canali = [int(hex_[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lineari = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in canali]
    return 0.2126 * lineari[0] + 0.7152 * lineari[1] + 0.0722 * lineari[2]


def _contrasto(a: str, b: str) -> float:
    """Rapporto di contrasto WCAG fra due colori (1:1 .. 21:1)."""
    la, lb = _luminanza(a), _luminanza(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


class TestBannerRestyling(unittest.TestCase):
    def test_titolo_evidenziato_e_separatore_interno(self) -> None:
        righe = _banner("Sync Video", "sottotitolo", ("dettaglio 1", "dettaglio 2")).splitlines()
        self.assertEqual(len(righe), 7)
        self.assertTrue(righe[0].startswith("╔") and righe[0].endswith("╗"))
        self.assertTrue(righe[3].startswith("╠") and righe[3].endswith("╣"))
        self.assertTrue(righe[6].startswith("╚") and righe[6].endswith("╝"))
        self.assertIn("• dettaglio 1", righe[4])
        self.assertIn("• dettaglio 2", righe[5])
        for riga in righe:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)

    def test_colori_non_spostano_i_bordi(self) -> None:
        colorato = _banner("Sync Video", "sub", ("dettaglio",), colori=True)
        for riga in colorato.splitlines():
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn(ui.CHIARO, colorato)
        self.assertIn(ui.GRASSETTO, colorato)

    def test_senza_dettagli_niente_separatore(self) -> None:
        righe = _banner("Titolo", "sub").splitlines()
        self.assertEqual(len(righe), 4)
        self.assertFalse([r for r in righe if r.startswith("╠")])


class TestSezioneRestyling(unittest.TestCase):
    def test_testo_identico_a_colori_spenti(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            riga = ui.sezione("RIEPILOGO TEMPI")
        testa = "══ RIEPILOGO TEMPI "
        self.assertEqual(riga, testa + "═" * (ui.LARGHEZZA - len(testa)))

    def test_titolo_in_grassetto_e_larghezza(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=True):
            riga = ui.sezione("TITOLO")
        self.assertIn(ui.GRASSETTO, riga)
        self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)

    def test_tabella_tempi_nel_riquadro(self) -> None:
        from pipeline_report import print_timing

        with tempfile.TemporaryDirectory() as tmp, self.assertLogs("slide2video", level="INFO") as logs:
            print_timing(
                8.0, 207.0, 3.0, 0.0, 0.0, 0.0, 218.0,
                history_fn=lambda *_a, **_k: None,
                cache_dir=Path(tmp),
            )
        testo = "\n".join(str(r) for r in logs.output)
        self.assertIn("RIEPILOGO TEMPI", testo)
        self.assertIn("TOTALE", testo)
        self.assertIn("╠", testo)
        self.assertIn("╚", testo)

    def test_newline_non_spezza_il_riquadro(self) -> None:
        testo = _banner("Titolo\ncon a capo", "sotto\ttitolo", ("dettaglio\nlungo",))
        righe = testo.splitlines()
        self.assertEqual(len(righe), 6)
        for riga in righe:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn("Titolo con a capo", testo)

    def test_sezione_tronca_un_titolo_lungo(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            riga = ui.sezione("X" * 300)
        self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn("…", riga)


class TestPalettePrisma(unittest.TestCase):
    def test_contrasto_minimo_sui_testi(self) -> None:
        scuro, chiaro = _temi()
        contrasto = _tema_contrasto()
        self.assertTrue(scuro and chiaro and contrasto, "palette non trovate nella CSS")
        coppie = (
            ("testo", "bg"), ("testo", "pannello"),
            ("tenue", "bg"), ("tenue", "pannello"),
            ("accento", "bg"), ("accento", "pannello"),
            ("ok", "pannello"), ("attesa", "pannello"),
            ("ko", "pannello"), ("prova", "pannello"),
            ("ancora", "su-ancora"),
        )
        for nome, palette in (("scuro", scuro), ("chiaro", chiaro), ("contrasto", contrasto)):
            for primo, secondo in coppie:
                with self.subTest(tema=nome, coppia=f"{primo}/{secondo}"):
                    self.assertGreaterEqual(_contrasto(palette[primo], palette[secondo]), 4.5)

    def test_nessuna_variabile_css_morta(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        definite = set(re.findall(r"--([a-z0-9-]+)\s*:", css))
        usate = set(re.findall(r"var\(--([a-z0-9-]+)", css))
        self.assertEqual(sorted(definite - usate), [])

    def test_i_temi_coprono_le_stesse_variabili(self) -> None:
        scuro, chiaro = _temi()
        self.assertEqual(sorted(set(chiaro) ^ set(scuro)), [])
        self.assertEqual(sorted(set(_tema_contrasto()) ^ set(scuro)), [])


class TestPaginaRestyling(unittest.TestCase):
    def test_marchio_in_css_e_in_pagina(self) -> None:
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertIn('class="marchio"', pagina)
        self.assertIn(".marchio {", riepilogo._CSS_RIEPILOGO)

    def test_skip_link_e_contenuto_principale(self) -> None:
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertIn('class="salta" href="#contenuto"', pagina)
        self.assertIn('<main id="contenuto">', pagina)
        self.assertIn(".salta {", riepilogo._CSS_RIEPILOGO)

    def test_tema_contrasto_nel_selettore(self) -> None:
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertIn('id="tema-contrasto"', pagina)
        self.assertIn("html:has(#tema-contrasto:checked)", pagina)

    def test_theme_color_coincide_col_fondo(self) -> None:
        scuro, chiaro = _temi()
        pagina = riepilogo.riepilogo_html({}, "video_finale.mp4")
        self.assertIn(f'name="theme-color" content="{scuro["bg"]}"', pagina)
        self.assertIn(f'name="theme-color" content="{chiaro["bg"]}"', pagina)

    def test_alto_contrasto_di_sistema(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("@media (forced-colors: active)", css)
        self.assertIn("CanvasText", css)

    def test_css_senza_risorse_esterne(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)


if __name__ == "__main__":
    unittest.main()
