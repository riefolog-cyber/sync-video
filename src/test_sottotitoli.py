#!/usr/bin/env python3
"""Test di sottotitoli (.srt) e capitoli del video."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import pipeline_accessori
import sottotitoli
from sottotitoli import (
    capitoli_da_segmenti,
    didascalie_da_parole,
    formatta_capitoli,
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

    def test_parola_oltre_la_durata_non_crea_cue_a_durata_zero(self) -> None:
        # L'ASR puo' sbordare oltre la durata dichiarata dell'audio: una cue
        # clampata su `durata` avrebbe inizio == fine (`10,000 --> 10,000`),
        # che i lettori saltano o mostrano per un fotogramma.
        parole = [{"word": " ciao", "start": 12.0, "end": 12.4}]
        self.assertEqual(srt_da_parole(parole, durata=10.0), "")
        self.assertEqual(sottotitoli.vtt_da_parole(parole, durata=10.0), "")
        self.assertEqual(didascalie_da_parole(parole, durata=10.0), [])

    def test_le_cue_valide_restano_quelle_oltre_la_durata_no(self) -> None:
        parole = [
            {"word": " dentro", "start": 1.0, "end": 1.4},
            {"word": " fuori", "start": 12.0, "end": 12.4},
        ]
        didascalie = didascalie_da_parole(parole, durata=10.0)
        self.assertEqual([t for _, _, t in didascalie], ["dentro"])
        for inizio, fine, _ in didascalie:
            self.assertLess(inizio, fine)

    def test_timestamp_duplicati_non_perdono_parole(self) -> None:
        # Trascrizione ricucita da una ripresa (o zona ritrascritta): molti
        # token con lo STESSO timestamp. Le cue possono partire insieme, ma
        # nessuna parola va persa e nessuna cue puo' avere durata zero.
        parole = [
            {"word": " prima", "start": 0.08, "end": 0.33},
            {"word": " seconda", "start": 0.08, "end": 3.0},
            {"word": " terza", "start": 3.1, "end": 3.5},
        ]
        didascalie = didascalie_da_parole(parole)
        testo = " ".join(t for _, _, t in didascalie)
        for parola in ("prima", "seconda", "terza"):
            self.assertIn(parola, testo)
        for inizio, fine, _ in didascalie:
            self.assertLess(inizio, fine)


    def test_srt_mai_una_cue_a_durata_zero(self) -> None:
        import random

        rng = random.Random(3)
        for _ in range(300):
            t = 0.0
            parole: list[dict[str, Any]] = []
            for _ in range(rng.randint(0, 12)):
                t += rng.choice([0.0, 0.05, 0.4, 1.5])
                parole.append({"word": " parola", "start": t, "end": t + rng.choice([0.0, 0.2])})
            durata = rng.choice([0.0, 1.0, 5.0, 30.0])
            for inizio, fine, _ in didascalie_da_parole(parole, durata):
                self.assertLess(inizio, fine, (parole, durata))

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

    def test_capitoli_oltre_l_ora_e_minuti(self) -> None:
        segmenti = [
            {"slide": 1, "start": 0.0},
            {"slide": 2, "start": 65.0},
            {"slide": 3, "start": 3661.0},
        ]
        testo = formatta_capitoli(capitoli_da_segmenti(segmenti))
        self.assertEqual(testo, "00:00 Slide 1\n01:05 Slide 2\n1:01:01 Slide 3\n")

    def test_segmenti_fuori_ordine_diventano_crescenti(self) -> None:
        segmenti = [
            {"slide": 3, "start": 20.0},
            {"slide": 1, "start": 0.0},
            {"slide": 2, "start": 10.0},
        ]
        self.assertEqual(
            capitoli_da_segmenti(segmenti),
            [(0.0, "Slide 1"), (10.0, "Slide 2"), (20.0, "Slide 3")],
        )

    def test_un_capitolo_solo_per_istante(self) -> None:
        # Due segmenti allo stesso secondo: la descrizione non puo' contenere
        # due capitoli sullo stesso istante, e i capitoli dentro l'MP4 ne
        # tengono uno solo. Il file .txt deve dire la stessa cosa.
        segmenti = [
            {"slide": 1, "start": 0.0},
            {"slide": 2, "start": 5.5},
            {"slide": 3, "start": 5.5},
            {"slide": 4, "start": 9.0},
        ]
        capitoli = capitoli_da_segmenti(segmenti)
        self.assertEqual(
            capitoli, [(0.0, "Slide 1"), (5.5, "Slide 2"), (9.0, "Slide 4")]
        )
        self.assertEqual(capitoli, sorted(capitoli))
        ff = sottotitoli.capitoli_ffmetadata(capitoli, 20.0)
        self.assertEqual(ff.count("[CHAPTER]"), len(capitoli))

    def test_capitoli_youtube_validi_non_segnalano_niente(self) -> None:
        capitoli = [(0.0, "Introduzione"), (10.0, "Slide 1"), (25.0, "Slide 2")]
        self.assertEqual(sottotitoli.problemi_capitoli_youtube(capitoli, 40.0), [])

    def test_capitoli_youtube_pochi_o_tardi(self) -> None:
        problemi = sottotitoli.problemi_capitoli_youtube(
            [(5.0, "Introduzione"), (25.0, "Slide 2")], 40.0
        )
        testo = " ".join(problemi)
        self.assertIn("0:00", testo)
        self.assertIn("almeno 3 capitoli", testo)

    def test_capitoli_youtube_troppo_corti(self) -> None:
        capitoli = [(0.0, "Introduzione"), (30.0, "Slide 1"), (35.0, "Slide 2")]
        problemi = sottotitoli.problemi_capitoli_youtube(capitoli, 36.0)
        self.assertTrue(any("Slide 2" in p for p in problemi), problemi)
        self.assertTrue(any("Slide 1" in p for p in problemi), problemi)

    def test_capitoli_youtube_senza_durata_controlla_solo_gli_inizi(self) -> None:
        capitoli = [(0.0, "Introduzione"), (10.0, "Slide 1"), (20.0, "Slide 2")]
        self.assertEqual(sottotitoli.problemi_capitoli_youtube(capitoli, float("nan")), [])
        self.assertEqual(sottotitoli.problemi_capitoli_youtube([], 30.0), [])

    def test_main_avvisa_sui_capitoli_non_adatti_a_youtube(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            with self.assertLogs("slide2video", level="WARNING") as logs:
                pipeline_accessori._scrivi_file_accessori(
                    video, [{"word": "Ciao", "start": 0.0}], [1, 2], [5.0, 5.0], ["A", "B"]
                )
        self.assertIn("Capitoli (YouTube)", "\n".join(logs.output))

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
            pipeline_accessori._scrivi_file_accessori(video, parole, [1, 2], [30.0, 40.0], ["Apertura", "Tema"])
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
                mock.patch.object(pipeline_accessori, "atomic_write_text", side_effect=OSError("disco pieno")),
                self.assertLogs("slide2video", level="WARNING") as logs,
            ):
                pipeline_accessori._scrivi_file_accessori(
                    video, [{"word": "Ciao", "start": 0.0}], [1], [10.0], ["Apertura"]
                )
        self.assertIn("non scritti", "\n".join(logs.output))

    def test_sottotitoli_modulo_non_scrive_se_stesso(self) -> None:
        # Le funzioni pure non toccano il disco: lo fa solo main dopo il rendering.
        self.assertFalse(hasattr(sottotitoli, "scrivi"))


if __name__ == "__main__":
    unittest.main()
