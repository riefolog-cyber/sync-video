#!/usr/bin/env python3
"""Le precondizioni dei test, provate: se mentono, mentono a tutti.

`aiuti_test` decide l'ambiente di chi testa (Tesseract, cache isolata,
"progetto finto" per i test sui percorsi). Un helper sbagliato qui non fa
fallire UN test: ne fa passare un altro per il motivo sbagliato, che e' il
modo peggiore di avere una suite verde.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aiuti_test


class TestProgettoFintoAccanto(unittest.TestCase):
    """Il BASE_DIR finto non deve contenere (ne' stare in) le cartelle di prova.

    E' la condizione che rende deterministico il ramo "fuori dal progetto"
    delle guardie sui percorsi, qualunque sia la posizione del temp (vedi
    `aiuti_test.progetto_finto_accanto` e il batch 108: due test rossi in una
    sandbox dove il temp finisce dentro il progetto).
    """

    def test_ne_contiene_ne_sta_dentro_la_cartella_di_prova(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prova = Path(td) / "documenti"
            prova.mkdir()
            finto = aiuti_test.progetto_finto_accanto(td).resolve()
            self.assertFalse(prova.resolve().is_relative_to(finto))
            self.assertFalse(finto.is_relative_to(prova.resolve()))
            # ...e resta nel temp del test, non in una cartella condivisa.
            self.assertTrue(finto.is_relative_to(Path(td).resolve()))

    def test_non_crea_niente_su_disco(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            finto = aiuti_test.progetto_finto_accanto(td)
            self.assertFalse(finto.exists(), "un BASE_DIR finto che si crea da solo sporca il temp")


class TestTesseractComeLoTrovaIlProgramma(unittest.TestCase):
    """La ricerca deve essere QUELLA del programma, non solo il PATH.

    Se il test guardasse solo `shutil.which`, su un Windows col Tesseract
    installato in `C:\\Program Files\\Tesseract-OCR` si salterebbe un test su
    una macchina dove il programma funziona benissimo.
    """

    def test_usa_il_path_quando_c_e(self) -> None:
        with mock.patch("shutil.which", return_value="/usr/bin/tesseract"):
            self.assertEqual(aiuti_test.eseguibile_tesseract(), "/usr/bin/tesseract")

    def test_ripiega_sulle_cartelle_note_del_programma(self) -> None:
        import config

        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "tesseract.exe"
            exe.write_bytes(b"finto")
            with (
                mock.patch("shutil.which", return_value=None),
                mock.patch.object(config, "_TESSERACT_CANDIDATE", [str(exe)]),
            ):
                self.assertEqual(aiuti_test.eseguibile_tesseract(), str(exe))

    def test_senza_niente_risponde_none(self) -> None:
        import config

        with (
            mock.patch("shutil.which", return_value=None),
            mock.patch.object(config, "_TESSERACT_CANDIDATE", []),
        ):
            self.assertIsNone(aiuti_test.eseguibile_tesseract())


if __name__ == "__main__":
    unittest.main()
