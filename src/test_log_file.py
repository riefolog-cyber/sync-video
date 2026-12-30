#!/usr/bin/env python3
"""Tetto del file di `--log-file`: oltre il limite ruota in .1, .2, ..."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cache_maintenance
import config

ROOT = Path(__file__).resolve().parent.parent


class TestLogFileRuotato(unittest.TestCase):
    def test_oltre_il_tetto_ruota_e_conserva_le_copie(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            percorso = Path(tmp) / "run.log"
            with (
                mock.patch.object(config, "LOG_FILE_MAX_BYTES", 300),
                mock.patch.object(config, "LOG_FILE_BACKUP_COUNT", 2),
            ):
                config.parse_args(["--log-file", str(percorso)])
                try:
                    for i in range(80):
                        config.log.info("riga di prova numero %d %s", i, "x" * 40)
                    for handler in list(config.log.handlers):
                        if getattr(handler, "_slide2video_log_file", False):
                            handler.flush()
                finally:
                    config._rimuovi_handler_log_file()
            self.assertTrue(percorso.is_file())
            self.assertTrue(Path(str(percorso) + ".1").is_file())
            # Col tetto a 300 byte il file non cresce oltre circa il doppio.
            self.assertLess(percorso.stat().st_size, 700)
            # Al massimo backupCount copie.
            self.assertFalse(Path(str(percorso) + ".3").exists())

    def test_pulisci_bat_elimina_tutte_le_copie_ruotate(self) -> None:
        """Se cambia LOG_FILE_BACKUP_COUNT, pulisci.bat e spazio_pulibile seguono."""
        testo = (ROOT / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")
        for i in range(1, config.LOG_FILE_BACKUP_COUNT + 1):
            pattern = f"*.log.{i}"
            with self.subTest(pattern=pattern):
                self.assertIn(pattern, cache_maintenance._PATTERN_RADICE_PULITA)
                self.assertIn(f'"{pattern}"', testo)


if __name__ == "__main__":
    unittest.main()
