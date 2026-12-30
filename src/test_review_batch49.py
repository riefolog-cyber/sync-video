#!/usr/bin/env python3
"""Regression del Batch 49 (review delle correzioni del batch 48).

Difetti verificati: report non-dict non invalidato, marcatore report_generato
impostato anche se la scrittura fallisce, verdetto ancore divergente fra main e
riepilogo, Infinity che solleva OverflowError, --review con campi sporchi,
"mentions_off" invalido certificato come controllo riuscito, ancore oltre il
confine di frase (pagina, flow, punto attaccato, ellissi), citazioni filtrate
troppo, warning semantico menzognero, compute type CPU incompatibile, codici
Tesseract lunghi rifiutati, --lang multiplo passato a Whisper, resize MoviePy
diverso dal reference, '~' non espanso in log/models, insert OCR brevi persi,
test _probe_video dipendenti da ffmpeg, timeout di step CI mancanti.

Esegui con: python -m unittest discover -s src -p 'test_review_batch49.py' -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import _debug_hardware
import config
import controlli
import main
import ocr
import pipeline_cache
import pipeline_review
import pipeline_riepilogo
import riepilogo
import semantic_sync
import timeline
import transcription
import video
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent


def _parole(frase: str, passo: float = 0.5) -> list[Word]:
    return [{"word": w, "start": i * passo} for i, w in enumerate(frase.split())]


class TestOrchestrazione(unittest.TestCase):
    def test_report_non_dict_viene_invalidato(self) -> None:
        sporchi: list[object] = [[], 5, 1.5, "abc", True, None]
        for sporco in sporchi:
            with self.subTest(sporco=sporco), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                rapporto = cache / "sync_report.json"
                rapporto.write_text(json.dumps(sporco), encoding="utf-8")
                with mock.patch.object(main, "CACHE_DIR", cache):
                    main._invalida_artefatti_run("gate", motivo="nuova_causa")
                dati = json.loads(rapporto.read_text(encoding="utf-8"))
                self.assertEqual(dati["motivo_interruzione"], "nuova_causa")
                self.assertTrue(dati["senza_video"])

    def test_report_generato_solo_se_salvataggio_riesce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 99}]}), encoding="utf-8"
            )
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(
                    pipeline_cache, "atomic_write_text", side_effect=OSError("disco pieno")
                ),
            ):
                main._save_sync_report({"segments": [{"slide": 1}]})
                with self.assertRaises(SystemExit):
                    main._abort("encoding fallito", motivo="encoding_fallito")
            dati = json.loads((cache / "sync_report.json").read_text(encoding="utf-8"))
        self.assertTrue(dati["da_run_precedente"])
        self.assertNotIn("segments", dati)

    def test_verdetto_ancore_identico_fra_main_e_riepilogo(self) -> None:
        casi: list[dict[str, object]] = [
            {"transitions": 2, "anchored": 2, "unanchored_slides": [0]},
            {"transitions": 2, "anchored": 2, "unanchored_slides": (2,)},
            {"transitions": 2, "anchored": 2, "unanchored_slides": 5},
            {"transitions": 2, "anchored": 2, "unanchored_slides": []},
            {"transitions": 0, "anchored": 0},
            {"transitions": 1, "anchored": float("inf"), "unanchored_slides": []},
            {"transitions": 1, "anchored": float("nan"), "unanchored_slides": [float("inf")]},
        ]
        for anchors in casi:
            with self.subTest(anchors=anchors):
                in_main = pipeline_riepilogo._all_transitions_anchored(anchors)
                nel_riepilogo = riepilogo._tutte_ancorate(anchors)
                self.assertEqual(in_main, nel_riepilogo)
                elencate = anchors.get("unanchored_slides")
                if (isinstance(elencate, list) and elencate) or not anchors.get("transitions"):
                    self.assertFalse(in_main)
        # Una lista sporca non deve essere letta come "tutto ancorato".
        sporchi: list[object] = [[None], ["abc"], [float("inf")], [{}]]
        for sporco in sporchi:
            sporco_anchors: dict[str, object] = {
                "transitions": 2,
                "anchored": 2,
                "unanchored_slides": sporco,
            }
            self.assertFalse(pipeline_riepilogo._all_transitions_anchored(sporco_anchors))
            self.assertFalse(riepilogo._tutte_ancorate(sporco_anchors))

    def test_riepilogo_con_valori_non_finiti(self) -> None:
        report: dict[str, object] = {
            "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
            "anchors": {
                "transitions": 1,
                "anchored": float("inf"),
                "unanchored_slides": [],
            },
            "coda_senza_parole": 120.0,
        }
        testo = riepilogo.riepilogo_html(report, "v.mp4")
        self.assertIn('<span class="etichetta">Ancore usate</span><span class="valore">0 su 1</span>', testo)
        self.assertIn("non sono verificabili", testo)
        self.assertNotIn("inf", testo.lower())

    def test_review_campi_sporchi_residui(self) -> None:
        for campo, valore in (("unanchored_slides", 5), ("mentions_off", 5), ("mentions_off", {"slide": 1})):
            with self.subTest(campo=campo, valore=valore), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                anchors: dict[str, object] = {campo: valore}
                if campo == "unanchored_slides":
                    anchors["mentions_off"] = []
                (cache / "sync_report.json").write_text(
                    json.dumps(
                        {"segments": [{"slide": 1, "start": 0.0, "end": 10.0}], "anchors": anchors}
                    ),
                    encoding="utf-8",
                )
                # Il video sta DENTRO la cartella temporanea: con un percorso
                # relativo il riepilogo finiva in `riepilogo.html` accanto al
                # progetto, sovrascrivendo quello vero dell'utente a ogni suite.
                esito = pipeline_review._review_boundary_doubts(cache / "v.mp4", cache_dir=cache)
                if campo == "mentions_off":
                    self.assertEqual(esito, 3)
                else:
                    self.assertIsInstance(esito, int)


class TestAncore(unittest.TestCase):
    def test_pagina_non_attraversa_la_frase(self) -> None:
        parole = _parole("passiamo alla pagina . e poi parliamo del numero 4")
        self.assertEqual(timeline._collect_page_mentions(parole, 20), {})

    def test_flow_non_perde_le_transizioni_per_un_numero_dopo_il_punto(self) -> None:
        parole = _parole(
            "slide . e poi il numero 4 . passiamo al blocco successivo . passiamo al blocco successivo"
        )
        flusso = timeline.detect_flow_from_words(parole, 2.0)
        self.assertEqual(flusso, "audio-slide")
        ancore = timeline.extract_slide_anchors(parole, 20, flusso or "audio-slide")
        self.assertIn(2, ancore)
        self.assertIn(3, ancore)

    def test_punto_attaccato_alla_slide_chiude_la_frase(self) -> None:
        parole = _parole("la slide. il numero 4 e importante")
        self.assertEqual(timeline._collect_slide_mention_kinds(parole, 20), {})

    def test_ellissi_unicode_chiude_la_frase(self) -> None:
        self.assertTrue(timeline._fine_frase("…"))
        parole = _parole("slide … e adesso parliamo del numero 4")
        self.assertEqual(timeline._collect_slide_mention_kinds(parole, 20), {})

    def test_punto_attaccato_al_numero_non_aggira_p2(self) -> None:
        parole = _parole("passiamo alla 3. e le 13 pagine")
        self.assertEqual(timeline._collect_page_mentions(parole, 20), {})

    def test_imperativo_dopo_l_ultima_slide_non_e_citazione(self) -> None:
        parole = _parole("passiamo alla slide 2 . ora andiamo alla slide 15 , vedi il grafico")
        self.assertEqual(timeline.out_of_range_tail_anchor(parole, 14, {2: 4.0}), {14: 5.0})

    def test_warning_semantico_corrisponde_al_vincolo_applicato(self) -> None:
        blocks = [{"time": b * 4.0, "text": str(b)} for b in range(10)]
        with self.assertLogs(level="WARNING") as catturati:
            cands = semantic_sync.build_candidates(10, 5, 2, blocks, {2: 8.0, 4: 20.0})
        self.assertTrue(any("non verra' applicato" in m for m in catturati.output))
        if cands is None:
            self.fail("build_candidates non deve restituire None in questo scenario")
        self.assertGreater(len(cands[2]), 1)


class TestConfigOcrVideo(unittest.TestCase):
    def test_compute_type_float16_su_cpu_ripiega(self) -> None:
        args = config.parse_args(
            ["--transcriber", "whisper", "--whisper-device", "cpu", "--whisper-compute-type", "float16"]
        )
        self.assertEqual(args.whisper_compute_type, "int8")

    def test_codici_tesseract_lunghi(self) -> None:
        self.assertEqual(config._normalizza_ocr_lang("chi_sim_vert"), "chi_sim_vert")
        self.assertEqual(config._normalizza_ocr_lang("chi_tra_vert"), "chi_tra_vert")

    def test_lang_multiplo_non_rompe_whisper(self) -> None:
        self.assertEqual(transcription._whisper_lang("ita+eng"), "it")
        self.assertEqual(transcription._whisper_lang("eng+ita"), "en")
        self.assertEqual(transcription._ov_lang_token("ita+eng"), "<|it|>")

    def test_tilde_in_log_e_modello_openvino(self) -> None:
        # HOME isolata: il test precedente creava davvero ~/run.log e lasciava
        # il FileHandler agganciato al logger root per tutto il processo.
        import logging
        import os

        with tempfile.TemporaryDirectory() as tmp:
            casa = Path(tmp)
            with (
                mock.patch.dict(os.environ, {"HOME": str(casa), "USERPROFILE": str(casa)}),
                mock.patch.object(config, "BASE_DIR", casa / "progetto"),
            ):
                try:
                    args = config.parse_args(
                        ["--log-file", "~/run.log", "--openvino-model-dir", "~/modello"]
                    )
                    self.assertEqual(args.openvino_model_dir, str(casa / "modello"))
                    handler = [
                        h
                        for h in logging.getLogger().handlers
                        if getattr(h, "_slide2video_log_file", False)
                    ]
                    self.assertTrue(
                        any(str(casa / "run.log") == getattr(h, "baseFilename", None) for h in handler)
                    )
                finally:
                    config._rimuovi_handler_log_file()

    def test_insert_ocr_breve_non_perso(self) -> None:
        self.assertIn(
            "OGGI",
            ocr._merge_testo_simile("Il documento e' importante", "Il documento è importante OGGI"),
        )

    def test_resize_dispari_uguale_al_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            orig = base / "dispari.png"
            import numpy as np

            rng = np.random.default_rng(7)
            Image.fromarray(rng.integers(0, 255, (101, 101, 3), dtype=np.uint8)).save(orig)
            arr = video._resize_for_video(str(orig), *video.DEFAULT_VIDEO_RES)
            w, h = arr.shape[1], arr.shape[0]
            self.assertEqual((w % 2, h % 2), (0, 0))
            film = base / "film.png"
            ref = base / "ref.png"
            Image.fromarray(arr).save(film)
            video._letterbox(Image.open(orig), w, h).save(ref)
            self.assertGreater(video.image_similarity(film, ref), 0.85)

    def test_probe_video_senza_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "v.mp4"
            video_path.write_bytes(b"video")
            with (
                mock.patch.object(_debug_hardware.shutil, "which", return_value=None),
                mock.patch.object(_debug_hardware.subprocess, "run", side_effect=FileNotFoundError),
            ):
                self.assertEqual(_debug_hardware._probe_video(video_path), "")


class TestStrumenti(unittest.TestCase):
    def test_controlli_fresh_usa_venv_temporanea(self) -> None:
        with (
            mock.patch.object(
                controlli, "_venv_fresca", return_value=(Path("venv"), Path("venv/python"))
            ),
            mock.patch.object(controlli, "_passi", return_value=[]) as passi,
        ):
            controlli.main(["--fresh"])
        passi.assert_called_once_with(str(Path("venv/python")))

    def test_step_ci_con_unittest_hanno_timeout(self) -> None:
        import yaml

        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        for nome, job in workflow["jobs"].items():
            tetto = job.get("timeout-minutes")
            if tetto is None:
                continue
            step_con_run = [s for s in job.get("steps", []) if s.get("run")]
            somma = 0
            for step in step_con_run:
                if "unittest" in str(step.get("run", "")) or "debug_hardware" in str(
                    step.get("run", "")
                ) or "embedding" in str(step.get("name", "")).lower():
                    self.assertIn("timeout-minutes", step, f"{nome}: step senza timeout")
                    self.assertLess(step["timeout-minutes"], tetto)
                    somma += int(step["timeout-minutes"])
            # La somma dei tetti non puo' superare quello del job, altrimenti
            # il job viene ucciso prima che lo step appeso sia individuato.
            self.assertLessEqual(somma, tetto, f"{nome}: somma tetti > tetto job")


if __name__ == "__main__":
    unittest.main()
