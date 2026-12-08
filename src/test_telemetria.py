#!/usr/bin/env python3
"""La telemetria di OpenVINO si rifiuta una volta sola, rispettando l'utente.

`import openvino` manda una richiesta a Google Analytics: misurati 0,36 s di
attesa all'avvio, con la rete di mezzo, per un dato che non serve a
sincronizzare un video. Il consenso vive in un file (`0` = rifiutato,
`1` = accettato, assente = la libreria manda).

Qui si fissa il contratto: si scrive `0` quando nessuno ha ancora scelto, non
si ribalta un `1` gia' scritto, non si fa niente se l'utente chiede la
telemetria (`SYNC_VIDEO_TELEMETRIA=1`) e una cartella non scrivibile non ferma
la run.

Esegui con: python -m unittest test_telemetria -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config


class TestConsensoTelemetria(unittest.TestCase):
    """`config.disattiva_telemetria_openvino` e il file che legge OpenVINO."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.file = Path(self._tmp.name) / "Intel Corporation" / "openvino_telemetry"
        # L'originale va preso PRIMA del patch: serve ai test sul percorso.
        self._percorso_reale = config._file_consenso_telemetria
        patcher = mock.patch.object(config, "_file_consenso_telemetria", return_value=self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _contenuto(self) -> str:
        return self.file.read_text(encoding="utf-8").strip()

    def test_scrive_il_rifiuto_quando_nessuno_ha_scelto(self) -> None:
        self.assertTrue(config.disattiva_telemetria_openvino())
        self.assertEqual(self._contenuto(), "0")

    def test_non_ribalta_un_consenso_gia_espresso(self) -> None:
        self.file.parent.mkdir(parents=True)
        self.file.write_text("1", encoding="utf-8")
        self.assertFalse(config.disattiva_telemetria_openvino())
        self.assertEqual(self._contenuto(), "1")

    def test_e_idempotente(self) -> None:
        config.disattiva_telemetria_openvino()
        self.assertTrue(config.disattiva_telemetria_openvino())
        self.assertEqual(self._contenuto(), "0")

    def test_la_variabile_lascia_la_telemetria_attiva(self) -> None:
        with mock.patch.dict(os.environ, {"SYNC_VIDEO_TELEMETRIA": "1"}):
            self.assertFalse(config.disattiva_telemetria_openvino())
        self.assertFalse(self.file.exists(), "con la variabile attiva non si scrive niente")

    def test_cartella_non_scrivibile_non_ferma_la_run(self) -> None:
        """Un profilo di rete o un'ACL non devono far fallire l'avvio."""
        ostacolo = Path(self._tmp.name) / "ostacolo"
        ostacolo.write_text("non una cartella", encoding="utf-8")
        with mock.patch.object(
            config, "_file_consenso_telemetria", return_value=ostacolo / "sotto" / "file"
        ):
            self.assertFalse(config.disattiva_telemetria_openvino())

    def test_il_percorso_e_quello_che_legge_openvino_su_windows(self) -> None:
        """Il file va scritto dove `opt_in_checker` lo cerca, non altrove."""
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\uno\AppData\Local"}),
        ):
            percorso = self._percorso_reale()
        self.assertEqual(
            percorso,
            Path(r"C:\Users\uno\AppData\Local") / "Intel Corporation" / "openvino_telemetry",
        )

    def test_il_percorso_su_posix_usa_la_home(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            percorso = self._percorso_reale()
        self.assertEqual(percorso, Path.home() / "intel" / "openvino_telemetry")


class TestGancioInOpenvinoDeviceAvailable(unittest.TestCase):
    """Il rifiuto si scrive PRIMA di importare openvino, sempre."""

    def test_viene_chiamato_anche_se_openvino_non_c_e(self) -> None:
        with (
            mock.patch.object(config, "disattiva_telemetria_openvino") as rifiuto,
            mock.patch.dict(sys.modules, {"openvino": None}),
        ):
            self.assertFalse(config.openvino_device_available())
        rifiuto.assert_called_once_with()
