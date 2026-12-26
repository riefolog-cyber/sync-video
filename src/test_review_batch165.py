#!/usr/bin/env python3
"""Batch 165: coerenza "modelli ML" fra pulisci.bat e --clean-cache, rifiniture.

Verifica:
- `_model_dirs` e `svuota_cache` leggono la STESSA regola: `huggingface` (il
  modello di faster-whisper) e' un modello per entrambi, quindi
  `--clean-cache --include-models` e `pulisci.bat --modelli` rimuovono le
  stesse cartelle;
- `clean_cache(include_models=True)` rimuove anche `huggingface` e ne conta i
  byte in `model_bytes`;
- `riepilogo._carica_report` e `_dry_run_dal_report`: una lettura sola per i
  comandi dal report (manca/rotto/non oggetto -> None + messaggio; abort non
  e' dry-run);
- la tabella dei codici di uscita in docs/comandi.md cita `--riepilogo-json`.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import cache_maintenance as cm
import riepilogo

ROOT = Path(__file__).resolve().parent.parent


def _cache_con_modelli(base: Path) -> None:
    for nome, file in (
        ("embedding_model", "pesi.onnx"),
        ("huggingface", "model.bin"),
        ("whisper_openvino_small", "modello.bin"),
    ):
        cartella = base / nome
        cartella.mkdir()
        (cartella / file).write_bytes(b"x" * 1000)
    (base / "sync_report.json").write_text("{}", encoding="utf-8")


class TestModelliCoerenti(unittest.TestCase):
    def test_stessa_regola_per_tenere_e_rimuovere(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _cache_con_modelli(base)
            elencati = cm._model_dirs(base)
            self.assertEqual(elencati[0], "embedding_model")
            self.assertIn("huggingface", elencati)
            self.assertIn("whisper_openvino_small", elencati)
            tenuti = cm.svuota_cache(base)
            self.assertEqual(tenuti["tenuti"], len(elencati))

    def test_clean_cache_include_models_rimuove_huggingface(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _cache_con_modelli(base)
            esito = cm.clean_cache(base, include_models=True, active_keys=set())
            self.assertFalse((base / "embedding_model").exists())
            self.assertFalse((base / "huggingface").exists())
            self.assertFalse((base / "whisper_openvino_small").exists())
            self.assertGreaterEqual(esito["model_bytes"], 3000)

    def test_senza_include_models_resta_tutto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _cache_con_modelli(base)
            esito = cm.clean_cache(base, include_models=False, active_keys=set())
            self.assertTrue((base / "huggingface").is_dir())
            self.assertEqual(esito["model_bytes"], 0)


class TestCaricaReport(unittest.TestCase):
    def test_report_valido(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(json.dumps({"segments": []}), encoding="utf-8")
            self.assertEqual(riepilogo._carica_report(base), {"segments": []})

    def test_report_assente_o_non_oggetto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with self.assertLogs("slide2video", level="ERROR") as log_manca:
                self.assertIsNone(riepilogo._carica_report(base))
            self.assertIn("Nessun report", "\n".join(log_manca.output))
            (base / "sync_report.json").write_text("[1, 2]", encoding="utf-8")
            with self.assertLogs("slide2video", level="ERROR") as log_rotto:
                self.assertIsNone(riepilogo._carica_report(base))
            self.assertIn("non contiene un report", "\n".join(log_rotto.output))

    def test_abort_non_e_dry_run(self) -> None:
        self.assertFalse(
            riepilogo._dry_run_dal_report(
                {"senza_video": True, "motivo_interruzione": "encoding_fallito"}
            )
        )
        self.assertTrue(riepilogo._dry_run_dal_report({"senza_video": True}))
        self.assertFalse(riepilogo._dry_run_dal_report({"segments": []}))

    def test_i_comandi_dal_report_condividono_la_lettura(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertLogs(
            "slide2video", level="ERROR"
        ):
            base = Path(tmp)
            self.assertEqual(riepilogo.rigenera(base, base / "video.mp4"), 1)
            self.assertEqual(riepilogo.rigenera_json(base, base / "video.mp4"), 1)


class TestDocumentazione(unittest.TestCase):
    def test_codici_di_uscita_citano_riepilogo_json(self) -> None:
        testo = (ROOT / "docs" / "comandi.md").read_text(encoding="utf-8")
        riga = next(r for r in testo.splitlines() if r.startswith("| `1` |"))
        self.assertIn("--riepilogo-json", riga)


if __name__ == "__main__":
    unittest.main()
