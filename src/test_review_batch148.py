#!/usr/bin/env python3
"""Restyling: indice delle lezioni e riquadro dei tempi (contratti comuni).

Verifica il contratto visivo nuovo senza un browser:
- l'indice delle lezioni usa gli stessi token del riepilogo (contrasto WCAG
  >= 4.5), tema chiaro/scuro dal sistema, griglia delle schede e la data
  dell'ultima modifica di ogni lezione;
- il riquadro dei tempi in console e' un rettangolo CHIUSO: ogni riga e' larga
  quanto il banner (anche coi colori accesi) e il tempo e' allineato a destra.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lezioni
import pipeline_report
import riepilogo
import ui


def _regola(css: str, inizio: str) -> dict[str, str]:
    """Variabili-colore (``--nome: #hex``) della PRIMA regola che inizia con ``inizio``."""
    i = css.index(inizio)
    blocco = css[i : css.index("}", i)]
    return dict(re.findall(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,6})", blocco))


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


class TestIndiceTema(unittest.TestCase):
    def _temi(self) -> tuple[dict[str, str], dict[str, str]]:
        css = lezioni._CSS_INDICE
        scuro = _regola(css, ":root {")
        chiaro = _regola(css[css.index("@media (prefers-color-scheme: light)") :], ":root {")
        return scuro, chiaro

    def test_palette_a_contrasto_sufficiente(self) -> None:
        scuro, chiaro = self._temi()
        self.assertTrue(scuro and chiaro, "palette dell'indice non trovate nella CSS")
        coppie = (
            ("testo", "bg"), ("testo", "pannello"),
            ("tenue", "bg"), ("tenue", "pannello"),
            ("accento", "bg"), ("accento", "pannello"),
            ("ok", "pannello"), ("attesa", "pannello"),
        )
        for nome, palette in (("scuro", scuro), ("chiaro", chiaro)):
            for primo, secondo in coppie:
                with self.subTest(tema=nome, coppia=f"{primo}/{secondo}"):
                    self.assertGreaterEqual(_contrasto(palette[primo], palette[secondo]), 4.5)

    def test_indice_autonomo_con_tema_di_sistema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cartella = base / "lezioni" / "storia"
            cartella.mkdir(parents=True)
            (cartella / "video_finale.mp4").write_bytes(b"v")
            pagina = lezioni.indice_html(base)
        self.assertIn('name="color-scheme" content="dark light"', pagina)
        scuro, chiaro = self._temi()
        self.assertIn(f'name="theme-color" content="{scuro["bg"]}"', pagina)
        self.assertIn(f'name="theme-color" content="{chiaro["bg"]}"', pagina)
        self.assertIn("grid-template-columns: repeat(auto-fill, minmax(250px, 1fr))", pagina)
        self.assertIn('aria-label="File presenti nella lezione"', pagina)
        self.assertNotIn("<script", pagina.lower())

    def test_data_dell_ultima_modifica_in_scheda(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cartella = base / "lezioni" / "storia"
            cartella.mkdir(parents=True)
            pagina = lezioni.indice_html(base)
            attesa = lezioni._data_cartella(cartella)
        self.assertRegex(attesa, r"^\d{2}/\d{2}/\d{4}$")
        self.assertIn(f'<p class="quando">{attesa}</p>', pagina)

    def test_data_di_una_cartella_sparita_e_vuota(self) -> None:
        self.assertEqual(lezioni._data_cartella(Path(tempfile.gettempdir()) / "non-esiste-xyz"), "")

    def test_nessuna_variabile_css_morta(self) -> None:
        css = lezioni._CSS_INDICE
        definite = set(re.findall(r"--([a-z0-9-]+)\s*:", css))
        usate = set(re.findall(r"var\(--([a-z0-9-]+)", css))
        self.assertEqual(sorted(definite - usate), [])

    def test_nessuna_classe_css_morta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            piena = base / "lezioni" / "storia"
            piena.mkdir(parents=True)
            (piena / "video_finale.mp4").write_bytes(b"v")
            (piena / "riepilogo.html").write_text("x", encoding="utf-8")
            (base / "lezioni" / "prova").mkdir()
            pagine = [lezioni.indice_html(base), lezioni.indice_html(base / "vuota")]
        usate: set[str] = set()
        for pagina in pagine:
            corpo = pagina.split("</style>", 1)[1]
            for gruppo in re.findall(r'class="([^"]+)"', corpo):
                usate.update(gruppo.split())
        definite = set(re.findall(r"\.([a-z][a-z0-9-]+)", lezioni._CSS_INDICE))
        self.assertEqual(
            sorted(definite - usate),
            [],
            "classi CSS dell'indice che nessuna scheda applica: si tolgono",
        )

    def test_stessi_token_del_riepilogo(self) -> None:
        """Due pagine, un'identita' sola: i colori condivisi sono gli stessi."""
        condividi = (
            "bg", "bg2", "pannello", "pannello-alto", "bordo", "bordo2",
            "testo", "tenue", "accento", "accento2", "ok", "attesa",
        )
        scuro_indice, chiaro_indice = self._temi()
        css = riepilogo._CSS_RIEPILOGO
        scuro_pagina = _regola(css, ":root {")
        chiaro_pagina = _regola(css[css.index("@media (prefers-color-scheme: light)") :], ":root {")
        for nome, indice, pagina in (
            ("scuro", scuro_indice, scuro_pagina),
            ("chiaro", chiaro_indice, chiaro_pagina),
        ):
            for token in condividi:
                with self.subTest(tema=nome, token=token):
                    self.assertEqual(indice[token], pagina[token])


class TestRiquadroTempiChiuso(unittest.TestCase):
    def _riquadro(self, colori: bool) -> list[str]:
        with (
            mock.patch.object(ui, "colori_attivi", return_value=colori),
            self.assertLogs("slide2video", level="INFO") as logs,
            tempfile.TemporaryDirectory() as tmp,
        ):
            pipeline_report.print_timing(
                8.0, 207.0, 3.0, 5.0, 2.0, 30.0, 218.0,
                history_fn=lambda *_a, **_k: None,
                cache_dir=Path(tmp),
                video_presente=True,
                video_encoder="h264_nvenc",
                t_verify=4.5,
            )
        righe: list[str] = []
        prefisso = "INFO:slide2video:"
        for record in logs.output:
            for riga in str(record).splitlines():
                if riga.startswith(prefisso):
                    riga = riga[len(prefisso) :]
                pulita = ui._ANSI.sub("", riga).lstrip("\n")
                if pulita.startswith(("╔", "║", "╠", "╚")):
                    righe.append(pulita)
        return righe

    def test_ogni_riga_e_chiusa_e_larga_come_il_banner(self) -> None:
        for colori in (False, True):
            with self.subTest(colori=colori):
                righe = self._riquadro(colori)
                self.assertGreaterEqual(len(righe), 6)
                for riga in righe:
                    self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
                    self.assertTrue(
                        riga.endswith(("╗", "╣", "╝", "║")),
                        f"riga senza bordo destro: {riga!r}",
                    )

    def test_tempi_allineati_a_destra(self) -> None:
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            righe = self._riquadro(False)
        self.assertTrue(any(riga.startswith("║ OCR / Slide") and riga.endswith("8s ║") for riga in righe))
        self.assertTrue(any(riga.startswith("║ TOTALE") and riga.endswith("3m38s ║") for riga in righe))
        self.assertTrue(any("└ Embedding" in riga for riga in righe))

    def test_tempo_assurdo_non_allarga_il_riquadro(self) -> None:
        with (
            mock.patch.object(ui, "colori_attivi", return_value=False),
            self.assertLogs("slide2video", level="INFO") as logs,
            tempfile.TemporaryDirectory() as tmp,
        ):
            pipeline_report.print_timing(
                1e9, 1e9, 1e9, 1e9, 1e9, 1e9, 1e9,
                history_fn=lambda *_a, **_k: None,
                cache_dir=Path(tmp),
            )
        for record in logs.output:
            for riga in str(record).splitlines():
                if riga.startswith(("║", "╔", "╠", "╚")):
                    self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA, riga)


class TestBloccoInterruzione(unittest.TestCase):
    """Il blocco "ESECUZIONE INTERROTTA" ha lo stesso riquadro del tema."""

    def _righe(self, messaggio: str) -> list[str]:
        import main

        with (
            mock.patch.object(main, "_invalida_artefatti_run"),
            mock.patch.object(main.pipeline_progress, "run_interrotta"),
            self.assertLogs("slide2video", level="ERROR") as logs,
            self.assertRaises(SystemExit),
        ):
            main._abort(messaggio)
        righe: list[str] = []
        prefisso = "ERROR:slide2video:"
        for record in logs.output:
            for riga in str(record).splitlines():
                if riga.startswith(prefisso):
                    riga = riga[len(prefisso) :]
                pulita = ui._ANSI.sub("", riga)
                if pulita.startswith(("╔", "║", "╠", "╚")):
                    righe.append(pulita)
        return righe

    def test_bordo_chiuso_e_larghezza_del_banner(self) -> None:
        messaggio = "Spazio disco insufficiente per il video: libera spazio e rilancia."
        righe = self._righe(messaggio)
        self.assertGreaterEqual(len(righe), 5)
        for riga in righe:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA, riga)
            self.assertTrue(riga.endswith(("╗", "╣", "╝", "║")), riga)
        self.assertTrue(righe[0].startswith("╔") and righe[-1].startswith("╚"))
        self.assertIn("ESECUZIONE INTERROTTA", righe[1])

    def test_messaggio_lungo_va_a_capo_senza_perdere_parole(self) -> None:
        import pipeline_slides

        messaggio = " ".join(f"parola{i}" for i in range(40))
        righe = pipeline_slides._righe_a_capo(messaggio, 62)
        self.assertGreater(len(righe), 1)
        for riga in righe:
            self.assertLessEqual(len(riga), 62)
        self.assertEqual(" ".join(righe), messaggio)

    def test_parola_lunghissima_spezzata(self) -> None:
        import pipeline_slides

        righe = pipeline_slides._righe_a_capo("C:\\" + "x" * 150, 62)
        self.assertTrue(all(len(riga) <= 62 for riga in righe))
        self.assertEqual("".join(righe), "C:\\" + "x" * 150)


if __name__ == "__main__":
    unittest.main()
