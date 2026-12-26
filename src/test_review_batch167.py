#!/usr/bin/env python3
"""Batch 167: copertura dei rami scoperti di ui.py e verifica_pc.py.

Non cambia il codice: aggiunge i test che la mappa di copertura (batch 164)
aveva segnato come mancanti.
- ui: attivazione VT su Windows (riuscita, console che rifiuta, ctypes che
  esplode, non-Windows), TERM=dumb, il percorso "colori attivi", _tronca(0);
- verifica_pc: Tesseract assente / lingue illeggibili / senza italiano / con
  tessdata locale, ffmpeg assente e che non risponde, RAM non rilevabile,
  spazio disco non interrogabile e insufficiente, transcription che non si
  importa, config rotto nella prova pacchetti, tesseract trovato nel PATH.
"""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import config
import ui
import verifica_pc


class _Kernel:
    """Finto kernel32: registra le chiamate e decide cosa risponde la console."""

    def __init__(self, esito_get_console_mode: int = 1) -> None:
        self.chiamate: list[tuple[str, int, int]] = []
        self.esito_get_console_mode = esito_get_console_mode

    def GetStdHandle(self, numero: int) -> int:
        return 123

    def GetConsoleMode(self, handle: int, puntatore: object) -> int:
        if isinstance(puntatore, _FintoCtypes.c_uint32):
            puntatore.value = 7
        return self.esito_get_console_mode

    def SetConsoleMode(self, handle: int, modo: int) -> int:
        self.chiamate.append(("SetConsoleMode", handle, modo))
        return 1


class _FintoCtypes:
    """`ctypes` finto quanto basta per _abilita_vt_su_windows."""

    def __init__(self, kernel: _Kernel) -> None:
        self.windll = types.SimpleNamespace(kernel32=kernel)

    class c_uint32:  # imita il nome vero di ctypes
        def __init__(self) -> None:
            self.value = 0

    @staticmethod
    def byref(oggetto: object) -> object:
        return oggetto


class TestUiCopertura(unittest.TestCase):
    def setUp(self) -> None:
        self._vt_prima = ui._VT_RICHIESTO
        ui._VT_RICHIESTO = False

    def tearDown(self) -> None:
        ui._VT_RICHIESTO = self._vt_prima

    def test_vt_non_su_windows(self) -> None:
        with mock.patch.object(ui.os, "name", "posix"):
            ui._abilita_vt_su_windows()
        self.assertFalse(ui._VT_RICHIESTO)

    def test_vt_su_windows_attivata(self) -> None:
        kernel = _Kernel()
        with (
            mock.patch.object(ui.os, "name", "nt"),
            mock.patch.dict(sys.modules, {"ctypes": _FintoCtypes(kernel)}),
        ):
            ui._abilita_vt_su_windows()
            ui._abilita_vt_su_windows()  # seconda volta: non richiama Windows
        self.assertTrue(ui._VT_RICHIESTO)
        # modo.value (7) | ENABLE_VIRTUAL_TERMINAL_PROCESSING (4) = 7
        self.assertEqual(kernel.chiamate, [("SetConsoleMode", 123, 7)])

    def test_vt_console_che_rifiuta(self) -> None:
        kernel = _Kernel(esito_get_console_mode=0)
        with (
            mock.patch.object(ui.os, "name", "nt"),
            mock.patch.dict(sys.modules, {"ctypes": _FintoCtypes(kernel)}),
        ):
            ui._abilita_vt_su_windows()
        self.assertEqual(kernel.chiamate, [])
        self.assertTrue(ui._VT_RICHIESTO)

    def test_vt_ctypes_che_esplode(self) -> None:
        with (
            mock.patch.object(ui.os, "name", "nt"),
            mock.patch.dict(sys.modules, {"ctypes": types.SimpleNamespace()}),
        ):
            ui._abilita_vt_su_windows()  # non deve sollevare
        self.assertTrue(ui._VT_RICHIESTO)

    def test_colori_attivi_term_dumb_spento(self) -> None:
        with mock.patch.dict(os.environ, {"TERM": "dumb", "NO_COLOR": ""}, clear=False):
            self.assertFalse(ui.colori_attivi())

    def test_colori_attivi_su_terminale_vero(self) -> None:
        finto = mock.Mock()
        finto.isatty.return_value = True
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(ui.sys, "stdout", finto),
            mock.patch.object(ui, "_abilita_vt_su_windows") as vt,
        ):
            self.assertTrue(ui.colori_attivi())
            vt.assert_called_once()
            self.assertEqual(ui.colora("ciao", ui.CHIARO), ui.CHIARO + "ciao" + ui.RESET)

    def test_tronca_larghezza_zero(self) -> None:
        self.assertEqual(ui._tronca("ciao", 0), "")
        self.assertEqual(ui._tronca("ciao", -3), "")


class TestVerificaPcCopertura(unittest.TestCase):
    def _ultimo(self, funzione: object) -> verifica_pc.Esito:
        r = verifica_pc.Relazione()
        funzione(r)  # type: ignore[operator]
        return r.esiti[-1]

    def test_pacchetti_con_config_rotto(self) -> None:
        with mock.patch.dict(sys.modules, {"config": types.ModuleType("config")}):
            esito = self._ultimo(verifica_pc.prova_pacchetti)
        self.assertEqual(esito.stato, verifica_pc.KO)
        self.assertIn("config.py non si importava", esito.dettaglio)

    def test_tesseract_trovato_nel_path(self) -> None:
        with (
            mock.patch.object(config, "_TESSERACT_CANDIDATE", []),
            mock.patch.object(verifica_pc.shutil, "which", return_value="/usr/bin/tesseract"),
        ):
            self.assertEqual(verifica_pc._tesseract_exe(), "/usr/bin/tesseract")

    def test_tesseract_assente(self) -> None:
        with mock.patch.object(verifica_pc, "_tesseract_exe", return_value=None):
            esito = self._ultimo(verifica_pc.prova_tesseract)
        self.assertEqual(esito.stato, verifica_pc.KO)
        self.assertIn("winget", esito.rimedio)

    def test_tesseract_lingue_illeggibili(self) -> None:
        with (
            mock.patch.object(verifica_pc, "_tesseract_exe", return_value="/x/tesseract"),
            mock.patch.object(config, "_list_tessdata", side_effect=OSError("boom")),
        ):
            esito = self._ultimo(verifica_pc.prova_tesseract)
        self.assertEqual(esito.stato, verifica_pc.AVV)
        self.assertIn("lingue non leggibili", esito.dettaglio)

    def test_tesseract_senza_italiano_e_con_tessdata_locale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            radice = Path(tmp)
            with (
                mock.patch.object(verifica_pc, "_tesseract_exe", return_value="/x/tesseract"),
                mock.patch.object(config, "_list_tessdata", return_value=(["eng"], "")),
                mock.patch.object(verifica_pc, "project_root", return_value=radice),
            ):
                senza = self._ultimo(verifica_pc.prova_tesseract)
                (radice / "tessdata").mkdir()
                (radice / "tessdata" / "ita.traineddata").write_bytes(b"x")
                locale = self._ultimo(verifica_pc.prova_tesseract)
        self.assertEqual(senza.stato, verifica_pc.AVV)
        self.assertIn("senza italiano", senza.dettaglio)
        self.assertEqual(locale.stato, verifica_pc.OK)
        self.assertIn("cartella del progetto", locale.dettaglio)

    def test_ffmpeg_assente_e_che_non_risponde(self) -> None:
        with mock.patch.object(verifica_pc.shutil, "which", return_value=None):
            assente = self._ultimo(verifica_pc.prova_ffmpeg)
        with (
            mock.patch.object(verifica_pc.shutil, "which", return_value="ffmpeg"),
            mock.patch.object(verifica_pc.subprocess, "run", side_effect=OSError("morto")),
        ):
            muto = self._ultimo(verifica_pc.prova_ffmpeg)
        self.assertEqual(assente.stato, verifica_pc.KO)
        self.assertEqual(muto.stato, verifica_pc.AVV)
        self.assertIn("non risponde", muto.dettaglio)

    def test_hardware_senza_ram(self) -> None:
        with mock.patch.object(verifica_pc, "ram_total_bytes", return_value=None):
            esito = self._ultimo(verifica_pc.prova_hardware)
        self.assertEqual(esito.stato, verifica_pc.AVV)
        self.assertEqual(esito.dettaglio, "RAM non rilevabile")

    def test_spazio_non_interrogabile_e_insufficiente(self) -> None:
        destinazioni = [(Path("/x"), "cache", 1000)]
        with (
            mock.patch.object(config, "_destinazioni_spazio_modelli", return_value=destinazioni),
            mock.patch.object(verifica_pc, "disk_free_bytes", return_value=None),
        ):
            cieco = self._ultimo(verifica_pc.prova_spazio)
        with (
            mock.patch.object(config, "_destinazioni_spazio_modelli", return_value=destinazioni),
            mock.patch.object(verifica_pc, "disk_free_bytes", return_value=10),
        ):
            stretto = self._ultimo(verifica_pc.prova_spazio)
        with (
            mock.patch.object(config, "_destinazioni_spazio_modelli", return_value=destinazioni),
            mock.patch.object(verifica_pc, "disk_free_bytes", return_value=10**9),
        ):
            largo = self._ultimo(verifica_pc.prova_spazio)
        self.assertEqual(cieco.stato, verifica_pc.AVV)
        self.assertIn("non interrogabile", cieco.dettaglio)
        self.assertEqual(stretto.stato, verifica_pc.KO)
        self.assertIn("--ignora-spazio", stretto.rimedio)
        self.assertEqual(largo.stato, verifica_pc.OK)

    def test_motore_con_transcription_che_non_si_importa(self) -> None:
        with mock.patch.dict(sys.modules, {"transcription": types.ModuleType("transcription")}):
            esito = self._ultimo(verifica_pc.prova_motore)
        self.assertEqual(esito.stato, verifica_pc.AVV)
        self.assertIn("non verificabile", esito.dettaglio)


if __name__ == "__main__":
    unittest.main()
