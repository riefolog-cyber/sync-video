#!/usr/bin/env python3
"""Test dell'avanzamento: stima, checkpoint e ripresa."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import pipeline_cache
import pipeline_progress


def _storico(cache: Path, righe: list[dict[str, object]]) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "timing_history.jsonl").write_text(
        "\n".join(json.dumps(r) for r in righe) + "\n", encoding="utf-8"
    )


class TestCheckpoint(unittest.TestCase):
    def test_fasi_salvano_tempi_e_stato(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with self.assertLogs("slide2video", level="INFO") as logs:
                pipeline_progress.inizia_run(cache, modalita="dry-run")
                pipeline_progress.fase_iniziata(cache, "ocr", indice=1)
                pipeline_progress.fase_completata(cache, "ocr", 2.5)
            dati = json.loads((cache / "run_progress.json").read_text(encoding="utf-8"))
            self.assertEqual(dati["stato"], "in_corso")
            self.assertEqual(dati["tempi"]["ocr"], 2.5)
            self.assertIn("Fase 1/4: Slide e OCR — in corso", "\n".join(logs.output))
            self.assertIn("completata in 2s", "\n".join(logs.output))
            pipeline_progress.run_completata(cache)
            dati = json.loads((cache / "run_progress.json").read_text(encoding="utf-8"))
            self.assertEqual(dati["stato"], "completata")

    def test_ripresa_da_checkpoint_interrotto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_progress.inizia_run(cache)
            pipeline_progress.fase_iniziata(cache, "ocr", indice=1)
            pipeline_progress.fase_completata(cache, "ocr", 1.0)
            pipeline_progress.fase_iniziata(cache, "trascrizione", indice=2)
            # La run muore qui: il file resta "in_corso" sulla trascrizione.
            with self.assertLogs("slide2video", level="INFO") as logs:
                pipeline_progress.inizia_run(cache)
            self.assertIn("[Ripresa]", "\n".join(logs.output))
            self.assertIn("Trascrizione", "\n".join(logs.output))

    def test_run_interrotta_non_cancella_completata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_progress.inizia_run(cache)
            pipeline_progress.run_completata(cache)
            pipeline_progress.run_interrotta(cache, "errore dopo")
            dati = pipeline_progress.leggi_checkpoint(cache)
            assert dati is not None
            self.assertEqual(dati["stato"], "completata")

    def test_checkpoint_corrotto_tollerato(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "run_progress.json").write_text("{non json", encoding="utf-8")
            self.assertIsNone(pipeline_progress.leggi_checkpoint(cache))
            dati = pipeline_progress.inizia_run(cache)
            self.assertEqual(dati["stato"], "in_corso")

    def test_checkpoint_non_e_cache_orfana(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_progress.inizia_run(cache)
            (cache / "vecchia_cache.json").write_text("{}", encoding="utf-8")
            pipeline_cache.clean_orphan_cache(set(), cache_dir=cache)
            self.assertTrue((cache / "run_progress.json").exists())
            self.assertFalse((cache / "vecchia_cache.json").exists())


class TestStima(unittest.TestCase):
    def test_stima_da_storico_e_resto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            _storico(
                cache,
                [
                    {"ocr": 10.0, "transcribe": 40.0, "sync": 5.0, "video": 20.0},
                    {"ocr": 20.0, "transcribe": 60.0, "sync": 15.0, "video": 40.0},
                ],
            )
            self.assertEqual(pipeline_progress.stima_fase(cache, "ocr"), 15.0)
            with self.assertLogs("slide2video", level="INFO") as logs:
                pipeline_progress.inizia_run(cache)
                pipeline_progress.fase_iniziata(cache, "ocr", indice=1)
                pipeline_progress.fase_completata(cache, "ocr", 12.0)
            testo = "\n".join(logs.output)
            self.assertIn("stima 15s", testo)
            dati = pipeline_progress.leggi_checkpoint(cache)
            assert dati is not None
            # 15+50+10+30=105 totali stimati; 12 spesi -> 93.
            self.assertEqual(dati["stima_rimanente"], 93.0)
            self.assertIn("restano ~1m33s", testo)

    def test_senza_storico_nessuna_stima(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with self.assertLogs("slide2video", level="INFO") as logs:
                pipeline_progress.inizia_run(cache)
                pipeline_progress.fase_iniziata(cache, "ocr", indice=1)
            testo = "\n".join(logs.output)
            self.assertNotIn("stima", testo)
            dati = pipeline_progress.leggi_checkpoint(cache)
            assert dati is not None
            self.assertIsNone(dati["stima_rimanente"])

    def test_storico_con_righe_rotte_tollerato(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "timing_history.jsonl").write_text(
                "non json\n{\"ocr\": 4}\n[]\n", encoding="utf-8"
            )
            self.assertEqual(pipeline_progress.stima_fase(cache, "ocr"), 4.0)
            self.assertIsNone(pipeline_progress.stima_fase(cache, "video"))
            self.assertIsNone(pipeline_progress.stima_fase(cache, "sconosciuta"))

    def test_fase_sconosciuta_regge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_progress.inizia_run(cache)
            with self.assertLogs("slide2video", level="INFO"):
                pipeline_progress.fase_iniziata(cache, "extra", indice=1)
                pipeline_progress.fase_completata(cache, "extra", 1.0)
            dati = pipeline_progress.leggi_checkpoint(cache)
            assert dati is not None
            self.assertEqual(dati["tempi"]["extra"], 1.0)

    def test_storico_con_intero_enorme_non_solleva(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "timing_history.jsonl").write_text(
                '{"ocr": ' + "9" * 400 + ', "video": 5}\n', encoding="utf-8"
            )
            self.assertIsNone(pipeline_progress.stima_fase(cache, "ocr"))
            self.assertEqual(pipeline_progress.stima_fase(cache, "video"), 5.0)

    def test_checkpoint_con_stima_non_finita_o_enorme(self) -> None:
        for valore in (float("inf"), float("nan"), 10**400):
            with self.subTest(valore=valore), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                pipeline_progress.inizia_run(cache)
                (cache / "run_progress.json").write_text(
                    json.dumps({"stato": "in_corso", "stima_rimanente": valore}),
                    encoding="utf-8",
                )
                with self.assertLogs("slide2video", level="INFO"):
                    pipeline_progress.fase_completata(cache, "ocr", 1.0)
                dati = pipeline_progress.leggi_checkpoint(cache)
                assert dati is not None
                self.assertIsNone(dati["stima_rimanente"])

    def test_checkpoint_con_indici_sporchi(self) -> None:
        sporchi = [("x", "y"), (float("inf"), float("nan")), ({"a": 1}, [1])]
        for indice, totale in sporchi:
            with self.subTest(indice=indice, totale=totale), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                (cache / "run_progress.json").write_text(
                    json.dumps(
                        {"stato": "in_corso", "fase_indice": indice, "totale_fasi": totale}
                    ),
                    encoding="utf-8",
                )
                with self.assertLogs("slide2video", level="INFO") as logs:
                    pipeline_progress.fase_completata(cache, "ocr", 1.0)
                self.assertIn("Slide e OCR completata", "\n".join(logs.output))
                dati = pipeline_progress.leggi_checkpoint(cache)
                assert dati is not None
                self.assertEqual(dati["tempi"]["ocr"], 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "run_progress.json").write_text(
                json.dumps(
                    {"stato": "in_corso", "fase_indice": "2", "totale_fasi": "4"}
                ),
                encoding="utf-8",
            )
            with self.assertLogs("slide2video", level="INFO") as logs:
                pipeline_progress.fase_completata(cache, "ocr", 1.0)
            self.assertIn("Fase 2/4: Slide e OCR", "\n".join(logs.output))

    def test_fase_completata_con_intero_enorme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_progress.inizia_run(cache)
            with self.assertLogs("slide2video", level="INFO"):
                pipeline_progress.fase_completata(cache, "ocr", 10**400)
            dati = pipeline_progress.leggi_checkpoint(cache)
            assert dati is not None
            self.assertEqual(dati["tempi"]["ocr"], 0.0)


if __name__ == "__main__":
    unittest.main()
