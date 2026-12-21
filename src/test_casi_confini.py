#!/usr/bin/env python3
"""Test dei casi fissi di regressione dei confini."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

import casi_confini


class TestCasiConfini(unittest.TestCase):
    def test_tutti_i_casi_sono_rispettati(self) -> None:
        self.assertEqual(casi_confini.main([]), 0)

    def test_quattro_casi_con_confini_attesi(self) -> None:
        nomi = [caso["nome"] for caso in casi_confini.CASI]
        self.assertEqual(
            nomi, ["richiamo", "conteggio", "prossima_slide", "pagina_saltata"]
        )
        for caso in casi_confini.CASI:
            self.assertEqual(casi_confini.verifica_caso(caso), [], caso["nome"])

    def test_pagina_saltata_non_ha_ancora(self) -> None:
        caso = next(c for c in casi_confini.CASI if c["nome"] == "pagina_saltata")
        self.assertNotIn(3, caso["attese"])
        self.assertEqual(set(caso["attese"]), {2, 4})

    def test_un_confine_sbagliato_fa_fallire_il_caso(self) -> None:
        caso = copy.deepcopy(casi_confini.CASI[0])
        caso["attese"][2] = 99.0
        problemi = casi_confini.verifica_caso(caso)
        self.assertTrue(problemi)
        self.assertIn("slide 2", problemi[0])

    def test_ancora_inattesa_fa_fallire_il_caso(self) -> None:
        caso = copy.deepcopy(casi_confini.CASI[0])
        caso["attese"] = {}
        problemi = casi_confini.verifica_caso(caso)
        self.assertTrue(any("inattesa" in p for p in problemi))

    def test_esito_con_fallimento_e_uno(self) -> None:
        caso = copy.deepcopy(casi_confini.CASI[0])
        caso["attese"][2] = 99.0
        casi_originali = casi_confini.CASI
        casi_confini.CASI = [caso]
        try:
            self.assertEqual(casi_confini.main([]), 1)
        finally:
            casi_confini.CASI = casi_originali


if __name__ == "__main__":
    unittest.main()
