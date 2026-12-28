#!/usr/bin/env python3
"""Batch 147: accessori della run fuori dal repo e pulizia; `_incolla` snello.

Sottotitoli (``.srt``) e capitoli (``.capitoli.txt``) sono prodotti accanto al
video: per il nome predefinito li toglie `pulisci.bat`, e per qualunque nome
sono ignorati da git.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import sottotitoli

RADICE = Path(__file__).resolve().parent.parent


class TestAccessoriFuoriDalRepo(unittest.TestCase):
    def test_gitignore_ignora_srt_e_capitoli(self) -> None:
        righe = {
            r.strip()
            for r in (RADICE / ".gitignore").read_text(encoding="utf-8").splitlines()
        }
        self.assertIn("*.srt", righe)
        self.assertIn("*.capitoli.txt", righe)

    def test_pulisci_rimuove_gli_accessori_del_video_predefinito(self) -> None:
        testo = (RADICE / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")
        # Lista chiusa del `for %%F in (...)` che cancella i prodotti della run.
        self.assertIn('"video_finale.srt"', testo)
        self.assertIn('"video_finale.capitoli.txt"', testo)
        # E nomi elencati prima della conferma.
        self.assertIn("video_finale.srt", testo.split("Procedi?", 1)[0])


class TestIncolla(unittest.TestCase):
    def test_punteggiatura_singola_si_attacca(self) -> None:
        self.assertEqual(sottotitoli._incolla("ciao", "."), "ciao.")
        self.assertEqual(sottotitoli._incolla("ciao", ","), "ciao,")
        self.assertEqual(sottotitoli._incolla("ciao", "»"), "ciao»")
        self.assertEqual(sottotitoli._incolla("ciao", '"'), 'ciao"')

    def test_parola_normale_va_con_lo_spazio(self) -> None:
        self.assertEqual(sottotitoli._incolla("ciao", "mondo"), "ciao mondo")
        self.assertEqual(sottotitoli._incolla("", "ciao"), "ciao")
        self.assertEqual(sottotitoli._incolla("ciao", ""), "ciao")


if __name__ == "__main__":
    unittest.main()
