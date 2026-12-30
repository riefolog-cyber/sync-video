#!/usr/bin/env python3
"""Batch 161: pulisci.bat sicuro (modelli ML tenuti), CI Windows 3.13, elenco aperto.

Verifica:
- `cache_maintenance.svuota_cache` svuota la cache tenendo i modelli ML
  (embedding_model, huggingface, whisper_openvino_*) e li rimuove solo con
  `tieni_modelli=False`; i file di primo livello spariscono sempre;
- `pulisci.bat` non fa piu' `rd /s /q` sulla cache intera: chiama
  `svuota_cache`, ha il flag `--modelli` ed e' ancora in solo ASCII;
- il job Windows della CI usa Python 3.13 (quello che il launcher installa);
- l'elenco delle slide del riepilogo si apre da solo quando ci sono anteprime.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

import cache_maintenance as cm
import riepilogo

ROOT = Path(__file__).resolve().parent.parent
ANTEPRIMA = "data:image/jpeg;base64,AAAA"


def _albero(base: Path) -> None:
    """Cache finta: due modelli, un modello OpenVINO e roba di run."""
    (base / "embedding_model" / "e5").mkdir(parents=True)
    (base / "embedding_model" / "e5" / "pesi.onnx").write_bytes(b"x" * 10)
    (base / "huggingface" / "hub").mkdir(parents=True)
    (base / "huggingface" / "hub" / "model.bin").write_bytes(b"y" * 10)
    (base / "whisper_openvino_small").mkdir()
    (base / "verify_frames").mkdir()
    (base / "verify_frames" / "f1.png").write_bytes(b"png")
    (base / "sync_report.json").write_text("{}", encoding="utf-8")
    (base / "run.lock").write_text("", encoding="utf-8")


class TestSvuotaCache(unittest.TestCase):
    def test_tiene_i_modelli_per_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _albero(base)
            esito = cm.svuota_cache(base)
            self.assertEqual(esito["tenuti"], 3)
            self.assertEqual(esito["errori"], 0)
            self.assertTrue((base / "embedding_model" / "e5" / "pesi.onnx").is_file())
            self.assertTrue((base / "huggingface" / "hub" / "model.bin").is_file())
            self.assertTrue((base / "whisper_openvino_small").is_dir())
            self.assertFalse((base / "verify_frames").exists())
            self.assertFalse((base / "sync_report.json").exists())
            self.assertFalse((base / "run.lock").exists())
            self.assertEqual(esito["rimossi"], 3)  # verify_frames + 2 file

    def test_modelli_rimossi_solo_se_richiesto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _albero(base)
            esito = cm.svuota_cache(base, tieni_modelli=False)
            self.assertEqual(esito["tenuti"], 0)
            self.assertFalse((base / "embedding_model").exists())
            self.assertFalse((base / "huggingface").exists())
            self.assertFalse((base / "whisper_openvino_small").exists())
            self.assertEqual(esito["rimossi"], 6)

    def test_cartella_assente_non_e_un_errore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            esito = cm.svuota_cache(Path(tmp) / "non-esiste")
        self.assertEqual(esito, {"rimossi": 0, "tenuti": 0, "errori": 0})

    def test_riga_di_log(self) -> None:
        riga = cm.riepilogo_svuotamento({"rimossi": 4, "tenuti": 2, "errori": 0})
        self.assertIn("rimossi 4 elementi", riga)
        self.assertIn("2 modelli ML tenuti", riga)
        self.assertIn("--modelli", riga)
        self.assertNotIn("tenuti", cm.riepilogo_svuotamento({"rimossi": 1, "tenuti": 0}))


class TestPulisciBat(unittest.TestCase):
    def _testo(self) -> str:
        return (ROOT / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")

    def test_cache_non_piu_cancellata_a_mano(self) -> None:
        testo = self._testo()
        self.assertNotIn('rd /s /q "!CACHE_REALE!"', testo)
        # La cache si svuota via Python, in un processo solo (sonda, conferma
        # e svuota_cache stanno in pulizia_bat.esegui).
        riga = next(
            r
            for r in testo.splitlines()
            if r.lstrip().startswith("!PY_CMD!") and "esegui(" in r
        )
        self.assertIn("from pulizia_bat import esegui", riga)
        self.assertIn('"!TIENI_MODELLI!"', riga)
        self.assertIn('"!FORZA!"', riga)

    def test_flag_modelli(self) -> None:
        testo = self._testo()
        self.assertIn('if /i "%%A"=="--modelli" set "MODELLI=1"', testo)
        self.assertIn('if "%MODELLI%"=="1" set "TIENI_MODELLI=0"', testo)

    def test_solo_ascii(self) -> None:
        grezzi = (ROOT / "strumenti" / "pulisci.bat").read_bytes()
        self.assertIsNone(next((b for b in grezzi if b > 127), None), "caratteri non ASCII")


class TestCIWindows313(unittest.TestCase):
    def test_windows_usa_la_313(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        taglio = testo.split("windows-rapido:", 1)[1]
        blocco = taglio.split("runs-on: windows-latest", 1)[1][:600]
        self.assertIn('python-version: "3.13"', blocco)
        self.assertNotIn('python-version: "3.12"', blocco)
        self.assertIn("pip-${{ runner.os }}-3.13-", blocco)


class TestElencoAperto(unittest.TestCase):
    def _report(self) -> dict[str, object]:
        return {
            "schema_report": 1,
            "segments": [
                {"slide": 1, "start": 0.0, "end": 30.0},
                {"slide": 2, "start": 30.0, "end": 60.0},
            ],
            "anchors": {"transitions": 0, "anchored": 0, "unanchored_slides": []},
        }

    def test_con_anteprime_si_apre(self) -> None:
        pagina = riepilogo.riepilogo_html(
            self._report(), "video.mp4", anteprime={1: ANTEPRIMA}
        )
        self.assertIn('<details class="elenco" open>', pagina)

    def test_senza_anteprime_resta_chiuso(self) -> None:
        pagina = riepilogo.riepilogo_html(self._report(), "video.mp4")
        self.assertIn('<details class="elenco">', pagina)
        self.assertNotIn('<details class="elenco" open>', pagina)

    def test_apertura_non_cambia_la_tabella(self) -> None:
        pagina = riepilogo.riepilogo_html(
            self._report(), "video.mp4", anteprime={1: ANTEPRIMA}
        )
        self.assertRegex(pagina, re.compile(r'<details class="elenco" open>'))
        self.assertIn("Elenco delle slide (2)", pagina)


if __name__ == "__main__":
    unittest.main()
