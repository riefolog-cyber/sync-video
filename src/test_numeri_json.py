#!/usr/bin/env python3
"""Test per la validazione numerica JSON condivisa."""

from __future__ import annotations

import unittest

from numeri_json import float_sicuro, intero_sicuro, numero_finito


class TestNumeroFinito(unittest.TestCase):
    def test_accetta_int_e_float(self) -> None:
        self.assertEqual(numero_finito(3), 3.0)
        self.assertEqual(numero_finito(2.5), 2.5)
        self.assertEqual(numero_finito(0), 0.0)

    def test_rifiuta_bool(self) -> None:
        self.assertIsNone(numero_finito(True))
        self.assertIsNone(numero_finito(False))

    def test_rifiuta_non_finiti(self) -> None:
        self.assertIsNone(numero_finito(float("nan")))
        self.assertIsNone(numero_finito(float("inf")))
        self.assertIsNone(numero_finito(float("-inf")))

    def test_rifiuta_intero_enorme(self) -> None:
        self.assertIsNone(numero_finito(10**400))
        self.assertIsNone(numero_finito(-(10**400)))

    def test_stringhe_solo_se_richiesto(self) -> None:
        self.assertIsNone(numero_finito("0.5"))
        self.assertEqual(numero_finito("0.5", stringhe=True), 0.5)
        self.assertEqual(numero_finito(" 12 ", stringhe=True), 12.0)
        self.assertIsNone(numero_finito("Infinity", stringhe=True))
        self.assertIsNone(numero_finito("nan", stringhe=True))
        self.assertIsNone(numero_finito("abc", stringhe=True))

    def test_tipi_sporchi(self) -> None:
        for valore in (None, [], {}, object()):
            with self.subTest(valore=valore):
                self.assertIsNone(numero_finito(valore))


class TestInteroSicuro(unittest.TestCase):
    def test_valori_validi(self) -> None:
        self.assertEqual(intero_sicuro(7), 7)
        self.assertEqual(intero_sicuro(7.9), 7)
        self.assertEqual(intero_sicuro("9", stringhe=True), 9)

    def test_default_su_sporco(self) -> None:
        self.assertEqual(intero_sicuro(None), 0)
        self.assertEqual(intero_sicuro("abc"), 0)
        self.assertEqual(intero_sicuro(float("inf")), 0)
        self.assertEqual(intero_sicuro(10**400), 0)
        self.assertEqual(intero_sicuro(None, default=5), 5)


class TestFloatSicuro(unittest.TestCase):
    def test_valori_validi(self) -> None:
        self.assertEqual(float_sicuro(1.25), 1.25)
        self.assertEqual(float_sicuro("2.5", stringhe=True), 2.5)

    def test_default_su_sporco(self) -> None:
        self.assertEqual(float_sicuro(None), 0.0)
        self.assertEqual(float_sicuro(float("nan")), 0.0)
        self.assertEqual(float_sicuro(10**400), 0.0)
        self.assertEqual(float_sicuro(object(), default=3.5), 3.5)


if __name__ == "__main__":
    unittest.main()
