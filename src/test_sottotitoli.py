#!/usr/bin/env python3
"""Test di sottotitoli (.srt) e capitoli del video."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import main
import sottotitoli
from sottotitoli import (
    capitoli_da_segmenti,
    capitoli_txt,
    didascalie_da_parole,
    nomi_file_accessori,
    srt_da_parole,
)


class TestSottotitoli(unittest.TestCase):
    def test_srt_formato_e_punteggiatura(self) -> None:
        parole = [
            {"word": " Ciao", "start": 0.0, "end": 0.5},
            {"word": " mondo", "start": 0.6, "end": 1.0},
            {"word": ".", "start": 1.0, "end": 1.2},
            {"word": " Passiamo", "start": 2.5, "end": 2.9},
            {"word": " alla", "start": 3.0, "end": 3.2},
            {"word": " slide", "start": 3.2, "end": 3.5},
            {"word": " due.", "start": 3.5, "end": 4.0},
        ]
        srt = srt_da_parole(parole, durata=30.0)
        self.assertIn("1\n00:00:00,000 --> 00:00:01,200\nCiao mondo.\n", srt)
        self.assertIn("2\n00:00:02,500 --> 00:00:04,000\nPassiamo alla slide due.\n", srt)
        self.assertTrue(srt.endswith("\n"))

    def test_senza_parole_nessun_file(self) -> None:
        self.assertEqual(srt_da_parole([]), "")
        self.assertEqual(didascalie_da_parole([{"word": "", "start": 0.0}]), [])

    def test_frase_lunga_spezza_senza_sprechi(self) -> None:
        parole = [
            {"word": f"parola{i}", "start": i * 0.4, "end": i * 0.4 + 0.3}
            for i in range(60)
        ]
        didascalie = didascalie_da_parole(parole)
        self.assertGreater(len(didascalie), 1)
        for _, _, testo in didascalie:
            self.assertLessEqual(len(testo), sottotitoli.MAX_CARATTERI_RIGA)
            self.assertNotIn("  ", testo)

    def test_fine_frase_chiude_la_didascalia(self) -> None:
        parole = [
            {"word": "Questa", "start": 0.0, "end": 0.3},
            {"word": " e", "start": 0.3, "end": 0.4},
            {"word": " una", "start": 0.4, "end": 0.6},
            {"word": " frase", "start": 0.6, "end": 0.9},
            {"word": " completa", "start": 0.9, "end": 1.2},
            {"word": ".", "start": 1.2, "end": 1.3},
            {"word": " Poi", "start": 1.4, "end": 1.6},
            {"word": " continua", "start": 1.6, "end": 2.0},
        ]
        didascalie = didascalie_da_parole(parole)
        self.assertEqual(len(didascalie), 2)
        self.assertEqual(didascalie[0][2], "Questa e una frase completa.")

    def test_didascalie_non_si_sovrappongono(self) -> None:
        # La prima parola chiude la didascalia (punto), ma il minimo di 0,25s
        # spingerebbe la fine oltre l'inizio della successiva: senza il taglio
        # i due sottotitoli si vedrebbero insieme.
        parole = [
            {"word": "Questa e una frase molto lunga.", "start": 0.0, "end": 0.1},
            {"word": " Poi", "start": 0.15, "end": 0.4},
        ]
        didascalie = didascalie_da_parole(parole)
        self.assertEqual(len(didascalie), 2)
        self.assertLessEqual(didascalie[0][1], didascalie[1][0])

    def test_srt_manda_a_capo_le_didascalie_lunghe(self) -> None:
        parole = [
            {"word": f"parola{i}", "start": i * 0.4, "end": i * 0.4 + 0.3}
            for i in range(12)
        ]
        srt = srt_da_parole(parole)
        blocchi = [b for b in srt.strip().split("\n\n") if b]
        self.assertTrue(blocchi)
        righe_con_a_capo = 0
        for blocco in blocchi:
            righe = blocco.splitlines()[2:]
            self.assertLessEqual(len(righe), 2, blocco)
            for riga in righe:
                self.assertLessEqual(len(riga), sottotitoli.MAX_CARATTERI_RIGA_SRT, blocco)
            righe_con_a_capo += len(righe) == 2
        self.assertGreater(righe_con_a_capo, 0, "nessuna didascalia lunga mandata a capo")

    def test_dati_sporchi_tollerati(self) -> None:
        parole: list[dict[str, Any]] = [
            {"word": " ok", "start": "0.5"},
            {"word": " rotto", "start": "Infinity"},
            {"word": " tardi", "start": 1.0, "end": 0.8},
            {"word": " fine", "start": 2.0},
        ]
        didascalie = didascalie_da_parole(parole)
        self.assertTrue(didascalie)
        self.assertIn("ok", didascalie[0][2])

    def test_durata_limita_la_fine(self) -> None:
        parole = [{"word": "ciao", "start": 1.0, "end": 1.5}]
        srt = srt_da_parole(parole, durata=1.2)
        self.assertIn("00:00:01,000 --> 00:00:01,200", srt)

    def test_parole_senza_fine_usano_la_successiva(self) -> None:
        parole = [
            {"word": "uno", "start": 0.0},
            {"word": "due", "start": 0.4},
        ]
        didascalie = didascalie_da_parole(parole)
        # La prima parola finisce dove inizia la seconda; l'ultima senza
        # timestamp di fine riceve un prolungamento minimo di 0,25s.
        self.assertEqual(didascalie[0][0], 0.0)
        self.assertGreaterEqual(didascalie[0][1], 0.4)
        self.assertAlmostEqual(didascalie[0][1], 0.65)


class TestCapitoli(unittest.TestCase):
    def test_un_capitolo_per_cambio_slide(self) -> None:
        segmenti = [
            {"slide": 1, "start": 0.0},
            {"slide": 2, "start": 75.4},
            {"slide": 2, "start": 90.0},
            {"slide": 3, "start": 125.0},
        ]
        capitoli = capitoli_da_segmenti(segmenti, {1: "Apertura", 2: "Il tema"})
        self.assertEqual(
            capitoli,
            [(0.0, "Slide 1 — Apertura"), (75.4, "Slide 2 — Il tema"), (125.0, "Slide 3")],
        )

    def test_primo_inizio_dopo_zero_aggiunge_introduzione(self) -> None:
        capitoli = capitoli_da_segmenti([{"slide": 2, "start": 5.0}])
        self.assertEqual(capitoli, [(0.0, "Introduzione"), (5.0, "Slide 2")])

    def test_capitoli_txt_oltre_l_ora_e_minuti(self) -> None:
        segmenti = [
            {"slide": 1, "start": 0.0},
            {"slide": 2, "start": 65.0},
            {"slide": 3, "start": 3661.0},
        ]
        testo = capitoli_txt(segmenti)
        self.assertEqual(testo, "00:00 Slide 1\n01:05 Slide 2\n1:01:01 Slide 3\n")

    def test_segmenti_sporchi_ignorati(self) -> None:
        self.assertEqual(
            capitoli_da_segmenti(
                [
                    {"slide": "x", "start": 1.0},
                    {"slide": 0, "start": 1.0},
                    {"slide": 1, "start": "Infinity"},
                ]
            ),
            [],
        )


class TestFileAccessori(unittest.TestCase):
    def test_nomi_accanto_al_video(self) -> None:
        srt, capitoli = nomi_file_accessori(Path("cartella/video_finale.mp4"))
        self.assertEqual(srt, Path("cartella/video_finale.srt"))
        self.assertEqual(capitoli, Path("cartella/video_finale.capitoli.txt"))

    def test_main_scrive_srt_e_capitoli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            parole = [{"word": " Ciao", "start": 0.0, "end": 0.5}]
            main._scrivi_file_accessori(video, parole, [1, 2], [30.0, 40.0], ["Apertura", "Tema"])
            srt, capitoli = nomi_file_accessori(video)
            self.assertTrue(srt.exists())
            self.assertTrue(capitoli.exists())
            self.assertIn("Ciao", srt.read_text(encoding="utf-8"))
            testo_cap = capitoli.read_text(encoding="utf-8")
            self.assertIn("00:00 Slide 1 — Apertura", testo_cap)
            self.assertIn("00:30 Slide 2 — Tema", testo_cap)

    def test_errore_di_scrittura_non_rovina_la_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            with (
                mock.patch.object(main, "atomic_write_text", side_effect=OSError("disco pieno")),
                self.assertLogs("slide2video", level="WARNING") as logs,
            ):
                main._scrivi_file_accessori(
                    video, [{"word": "Ciao", "start": 0.0}], [1], [10.0], ["Apertura"]
                )
        self.assertIn("non scritti", "\n".join(logs.output))

    def test_sottotitoli_modulo_non_scrive_se_stesso(self) -> None:
        # Le funzioni pure non toccano il disco: lo fa solo main dopo il rendering.
        self.assertFalse(hasattr(sottotitoli, "scrivi"))


if __name__ == "__main__":
    unittest.main()
