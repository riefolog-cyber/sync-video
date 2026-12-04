#!/usr/bin/env python3
"""Regression del Batch 39 (revisione incrociata su cinque aree).

Difetti verificati: vettori non finiti riusati dalla cache embedding,
timestamp stringa/ultima parola persa in `build_windows`, softmax avvelenata,
ancore dichiarate sospette su dati inutilizzabili, cache aggiornamenti scaduta
ristampata a rete giu', ts=Infinity eternamente valido, VIDEO_ENCODER del .env
non validato, cache hardware in sola lettura che abortiva la run, materiale
mancante che usciva 1, `--video=...` ignorato, report/timeline/riepilogo
contraddittori sugli abort, acronym OCR buttati via, `numeri_slide` sporco che
cancellava SRT e capitoli, pagine `notes` stale che vincevano sui valori veri.

Esegui con: python -m unittest discover -s src -p 'test_review_batch39.py' -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import numpy as np

import chunks
import machine_setup
import main
import pipeline_review
import riepilogo
import semantic_sync
import subtitles
import updates
import verifica_pc
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import analysis_sync_args as asa  # noqa: E402
import prova_materiale_reale as pmr  # noqa: E402


class TestSemanticaNonFinita(unittest.TestCase):
    def test_make_embed_fn_azzero_gli_inf_prima_della_norma(self) -> None:
        class Modello:
            model_name = "fake"

            def embed(self, testi: list[str], batch_size: int) -> np.ndarray:
                return np.array([[float("inf"), 1.0], [1.0, 0.0]], dtype=np.float32)

        fn = semantic_sync._make_embed_fn(Modello(), batch_size=16)  # type: ignore[arg-type]
        arr = fn(["a", "b"])
        self.assertTrue(np.isfinite(arr).all())
        self.assertEqual(arr[0][0], 0.0)
        self.assertEqual(arr[1][0], 1.0)

    def test_riuso_parziale_non_restituisce_vettori_nan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            np.savez(
                cache / "emb_fake.npz",
                emb=np.array([[np.nan, 0.0, 0.0, 0.0]], dtype=np.float32),
                seconds=np.float32(1.0),
                keys=np.array([semantic_sync._chiave_testo("t1")], dtype="U16"),
                model=np.array("fake|b16"),
            )
            semantic_sync.reset_embed_cache()
            self.addCleanup(semantic_sync.reset_embed_cache)
            with (
                mock.patch.object(semantic_sync, "_EMBED_CACHE_DIR", cache),
                mock.patch.object(semantic_sync, "_EMBED_CACHE_ENABLED", True),
            ):
                semantic_sync.invalida_indice_embedding()
                trovati, mancanti = semantic_sync._riuso_parziale("fake|b16", ["t1"])
            self.assertEqual(mancanti, [0])
            self.assertNotIn(0, trovati)

    def test_embed_list_non_riusa_nan_e_non_li_scrive(self) -> None:
        class Embedder:
            embed_id = "fake|b16"

            def __call__(self, testi: Sequence[str]) -> np.ndarray:
                return np.ones((len(testi), 4), dtype=np.float32)

        embed_fn = Embedder()
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            np.savez(
                cache / "emb_fake.npz",
                emb=np.array([[np.nan, 0.0, 0.0, 0.0]], dtype=np.float32),
                seconds=np.float32(1.0),
                keys=np.array([semantic_sync._chiave_testo("t1")], dtype="U16"),
                model=np.array("fake|b16"),
            )
            semantic_sync.reset_embed_cache()
            self.addCleanup(semantic_sync.reset_embed_cache)
            with (
                mock.patch.object(semantic_sync, "_EMBED_CACHE_DIR", cache),
                mock.patch.object(semantic_sync, "_EMBED_CACHE_ENABLED", True),
            ):
                semantic_sync.invalida_indice_embedding()
                arr = semantic_sync._embed_list(embed_fn, ["t1", "t2"], "test")
            self.assertTrue(np.isfinite(arr).all())

    def test_competition_matrix_sopravvive_a_nan_e_inf(self) -> None:
        for valore in (np.nan, np.inf):
            with self.subTest(valore=valore):
                sim = np.array([[valore, 1.0, 2.0], [1.0, 2.0, 3.0]], dtype=np.float64)
                out = semantic_sync.competition_matrix(sim)
                self.assertTrue(np.isfinite(out).all())
                np.testing.assert_allclose(out.sum(axis=1), np.ones(2))
        self.assertTrue(
            np.isfinite(semantic_sync.competition_matrix(np.ones((1, 2)), temperature=float("nan"))).all()
        )

    def test_ancore_non_diventano_sospette_su_similarita_nan(self) -> None:
        def embed_fn(testi: list[str]) -> np.ndarray:
            return np.full((len(testi), 4), np.nan, dtype=np.float32)

        words: list[Word] = [
            {"word": "probe", "start": 100.0},
            {"word": "probe", "start": 200.0},
            {"word": "probe", "start": 300.0},
            {"word": "probe", "start": 400.0},
        ]
        report: dict[str, Any] = {}
        semantic_sync.verify_anchor_mapping_embedding(
            ["slide uno", "slide due", "slide tre", "slide quattro", "slide cinque", "slide sei"],
            words,
            {2: 100.0, 3: 200.0, 4: 300.0, 5: 400.0},
            total_slides=6,
            embed_fn=embed_fn,  # type: ignore[arg-type]
            report=report,
        )
        self.assertEqual(report["unconfirmed"], [])
        self.assertIs(report["suspicious"], False)


class TestFinestre(unittest.TestCase):
    def test_timestamp_stringa_non_fa_schattare_confronto(self) -> None:
        window = chunks.build_windows(
            [{"word": "ciao", "start": "1.5"}], 10.0, 4.0  # type: ignore[typeddict-item]
        )
        self.assertIn("ciao", [p for w in window for p in w["words"]])

    def test_ultima_parola_sul_confine_non_sparisce(self) -> None:
        window = chunks.build_windows(
            [{"word": "iniziale", "start": 1.0}, {"word": "finale", "start": 40.0}], 40.0, 4.0
        )
        self.assertIn("finale", [p for w in window for p in w["words"]])


class TestAggiornamenti(unittest.TestCase):
    def test_cache_scaduta_non_viene_ristampata_a_rete_giu(self) -> None:
        scaduta = {
            "ts": time.time() - 10 * 3600,
            "outdated": [
                {"name": "numpy", "installed": "1.0.0", "latest": "9.9.9", "pinned": False}
            ],
            "installed": {"numpy": "1.0.0"},
        }
        with (
            mock.patch.object(updates, "_read_cache", return_value=scaduta),
            mock.patch.object(updates, "_latest_version_pypi", return_value=None),
            mock.patch.object(updates, "_installed_version", return_value="1.0.0"),
            mock.patch.object(updates, "_installed_constraints", return_value={}),
            mock.patch.object(updates, "_PACKAGES", ["numpy"]),
            mock.patch.object(updates.log, "warning") as warn,
        ):
            esito = updates.check_updates(ttl_hours=6)
        self.assertEqual(esito, [])
        self.assertTrue(any("PyPI non raggiungibile" in str(c) for c in warn.call_args_list))

    def test_ts_infinito_rende_la_cache_invalida(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "updates_check.json"
            cache.write_text(
                json.dumps({"ts": float("inf"), "outdated": [], "installed": {}}), encoding="utf-8"
            )
            with mock.patch.object(updates, "UPDATES_CACHE", cache):
                self.assertEqual(updates._read_cache(), {})


class TestEncoderEnv(unittest.TestCase):
    def test_risolvi_encoder_ignora_un_refuso_del_env(self) -> None:
        args = SimpleNamespace(video_encoder="auto")
        with (
            mock.patch.dict(os.environ, {"VIDEO_ENCODER": "h264_nvencx"}),
            mock.patch.object(main, "detect_gpus", return_value=[]),
            mock.patch.object(main, "ffmpeg_encoders", return_value=frozenset({"libx264"})),
            mock.patch.object(main.log, "warning") as warn,
        ):
            risolto = main._risolvi_encoder_video(args)
        self.assertIn(risolto, {"auto", "libx264"})
        self.assertTrue(any("VIDEO_ENCODER" in str(c) for c in warn.call_args_list))

    def test_machine_setup_non_accetta_refuso_dal_env(self) -> None:
        args = SimpleNamespace(video_encoder="auto")
        with (
            mock.patch.dict(os.environ, {"VIDEO_ENCODER": "h264_nvencx"}),
            mock.patch.object(machine_setup, "ffmpeg_encoders", return_value=frozenset({"libx264"})),
            mock.patch.object(machine_setup.log, "warning") as warn,
        ):
            machine_setup._apply_video_encoder(args, [])
        self.assertIn(args.video_encoder, {"auto", "libx264"})
        self.assertTrue(any("VIDEO_ENCODER" in str(c) for c in warn.call_args_list))

    def test_verifica_pc_segnala_override_sconosciuto(self) -> None:
        relazione = verifica_pc.Relazione()
        esito_finto = SimpleNamespace(stdout=" V..... h264_nvenc nvenc", returncode=0)
        with (
            mock.patch.dict(os.environ, {"VIDEO_ENCODER": "h264_nvencx"}),
            mock.patch.object(verifica_pc.shutil, "which", return_value="ffmpeg"),
            mock.patch.object(verifica_pc.subprocess, "run", return_value=esito_finto),
            mock.patch.object(machine_setup, "detect_gpus", return_value=[]),
        ):
            verifica_pc.prova_ffmpeg(relazione)
        self.assertEqual(relazione.esiti[0].stato, verifica_pc.AVV)


class TestHardwareEReport(unittest.TestCase):
    def test_cache_hardware_non_scrivibile_non_aborta(self) -> None:
        args = SimpleNamespace(openvino_model_dir="modello")
        rec = {
            "transcriber": "whisper",
            "whisper_device": "cpu",
            "reason": "test",
        }
        with (
            mock.patch.object(machine_setup, "_read_hardware", return_value=None),
            mock.patch.object(machine_setup, "detect_gpus", return_value=[]),
            mock.patch.object(machine_setup, "_write_hardware", side_effect=OSError("readonly")),
            mock.patch.object(machine_setup, "recommend", return_value=rec),
            mock.patch.object(machine_setup, "_provision", return_value=rec),
            mock.patch.object(machine_setup, "_apply_video_encoder"),
            mock.patch.object(machine_setup, "_warn_ram_bassa"),
            mock.patch.object(machine_setup, "_apply"),
            mock.patch.object(machine_setup, "_engine_note", return_value=""),
            mock.patch.object(machine_setup, "_ULTIMO_PROBE_FALLITO", False),
            mock.patch.object(machine_setup.log, "warning") as warn,
        ):
            machine_setup.machine_setup(args)
        self.assertTrue(any("non salvate" in str(c) for c in warn.call_args_list))

    def test_materiale_mancante_esce_non_verificabile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "podcast.m4a"
            audio.write_bytes(b"audio")
            with (
                mock.patch.object(pmr, "RADICE", Path(tmp)),
                mock.patch("pipeline_inputs.find_presentation_file", return_value=None),
                mock.patch("pipeline_inputs.find_audio_file", return_value=audio),
                self.assertRaises(SystemExit) as esito,
            ):
                pmr._materiale()
        self.assertEqual(esito.exception.code, pmr.ESITO_NON_VERIFICABILE)

    def test_video_arg_forma_uguale(self) -> None:
        predefinito = Path("video_finale.mp4")
        self.assertEqual(asa.video_da_argv(["--video=lezione.mp4"], predefinito), Path("lezione.mp4"))
        self.assertEqual(asa.video_da_argv(["--video", "lezione.mp4"], predefinito), Path("lezione.mp4"))
        with self.assertRaises(ValueError):
            asa.video_da_argv(["--video="], predefinito)


class TestOrchestrazione(unittest.TestCase):
    def _cache(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        patch = mock.patch.object(main, "CACHE_DIR", base)
        patch.start()
        self.addCleanup(patch.stop)
        return base

    def test_abort_sostituisce_motivo_vecchio_e_rimuove_timeline(self) -> None:
        base = self._cache()
        (base / "sync_report.json").write_text(
            json.dumps({"segments": [], "senza_video": True, "motivo_interruzione": "vecchio"}),
            encoding="utf-8",
        )
        timeline = base / "timeline_finale.json"
        timeline.write_text("[]", encoding="utf-8")
        with self.assertRaises(SystemExit):
            main._abort("nuovo gate")
        dati = json.loads((base / "sync_report.json").read_text(encoding="utf-8"))
        self.assertEqual(dati["motivo_interruzione"], "nuovo gate")
        self.assertFalse(timeline.exists())

    def test_abort_aggiorna_anche_la_pagina_leggibile(self) -> None:
        base = self._cache()
        video = base / "lezione.mp4"
        (base / "sync_report.json").write_text(
            json.dumps({"segments": [{"slide": 1, "start": 0.0, "end": 10.0}]}), encoding="utf-8"
        )
        vecchio = getattr(main._STATO_RUN, "output_path", None)
        main._STATO_RUN.output_path = video
        self.addCleanup(
            setattr, main._STATO_RUN, "output_path", vecchio
        )
        with (
            mock.patch("riepilogo.scrivi_riepilogo") as pagina,
            self.assertRaises(SystemExit),
        ):
            main._abort("gate")
        self.assertTrue(pagina.called)
        self.assertIs(pagina.call_args.kwargs["video_presente"], False)

    def test_abort_dopo_rendering_conserva_timeline_e_non_dice_senza_video(self) -> None:
        base = self._cache()
        (base / "sync_report.json").write_text(
            json.dumps({"segments": [], "senza_video": False}), encoding="utf-8"
        )
        timeline = base / "timeline_finale.json"
        timeline.write_text("[]", encoding="utf-8")
        with self.assertRaises(SystemExit):
            main._abort(
                "verifica frame fallita",
                timeline_valida=True,
                motivo="verifica_frame_fallita",
                senza_video=False,
            )
        dati = json.loads((base / "sync_report.json").read_text(encoding="utf-8"))
        self.assertTrue(timeline.exists())
        self.assertIs(dati["senza_video"], False)
        self.assertEqual(dati["motivo_interruzione"], "verifica_frame_fallita")

    def test_dry_run_e_preview_rimuovono_la_timeline(self) -> None:
        base = self._cache()
        timeline = base / "timeline_finale.json"
        timeline.write_text("[]", encoding="utf-8")
        main._rimuovi_timeline_non_renderizzata()
        self.assertFalse(timeline.exists())
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(sorgente.count("_rimuovi_timeline_non_renderizzata()"), 3)


class TestTitoliESintesi(unittest.TestCase):
    def test_acronimi_in_titoli_brevi_misti(self) -> None:
        for titolo in ("SQL database", "PDF guidato", "XML parser", "API pubblica"):
            with self.subTest(titolo=titolo):
                self.assertEqual(subtitles._titolo_capitolo(titolo, 1), titolo)

    def test_acronimo_in_testa_non_e_rumore(self) -> None:
        titolo = "DNA culturale del problema"
        self.assertEqual(subtitles._titolo_capitolo(titolo, 1), titolo)

    def test_briciole_di_due_lettere_restano_rumore(self) -> None:
        self.assertEqual(
            subtitles._titolo_capitolo("LI illusione del Risotto", 1), "illusione del Risotto"
        )

    def test_numeri_slide_sporchi_non_finiscono_nei_titoli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "lezione.mp4"
            srt, cap = subtitles.scrivi_sottotitoli(
                out,
                [{"word": "ciao", "start": 0.0}],
                {1: 0.0, 2: 30.0},
                ["La prima lezione", "La seconda lezione"],
                60.0,
                numeri_slide=["n/d", 9],  # type: ignore[list-item]
            )
            self.assertIsNotNone(srt)
            self.assertIsNotNone(cap)
            assert cap is not None
            capitoli = cap.read_text(encoding="utf-8")
            # Un numero sporco non deve mai diventare il titolo del capitolo:
            # il testo leggibile della slide basta e rende il titolo utile.
            self.assertNotIn("Slide", capitoli)
            self.assertIn("La prima lezione", capitoli)


    def test_review_non_muore_su_parola_senza_word(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 2, "start": 0.0, "end": 60.0}], "anchors": {}}),
                encoding="utf-8",
            )
            (base / "transcript_sporco.json").write_text(
                json.dumps(
                    {
                        "words_raw": [
                            {"word": "passiamo", "start": 50.0},
                            {"start": 50.2},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(pipeline_review, "_write_boundary_previews"):
                esito = pipeline_review._review_boundary_doubts(
                    base / "video_assente.mp4", cache_dir=base
                )
            self.assertIn(esito, (0, 3))

    def test_dubbio_riporta_la_parola_realmente_dettta(self) -> None:
        testo = pipeline_review._boundary_doubt_text(
            {"slide": 3, "mention": 10.0, "declared": 60.0, "parola": "pagina"}
        )
        self.assertIn("pagina 3", testo)
        self.assertNotIn("slide 3", testo)

    def test_valori_in_cima_vincono_sulla_copia_annidata(self) -> None:
        testo = riepilogo.riepilogo_markdown(
            {
                "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
                "coda_senza_parole": 5.0,
                "notes": {"coda_senza_parole": 120.0, "ripresa_da": 42.0},
            },
            "lezione.mp4",
            "28/11/2026",
        )
        self.assertNotIn("Il testo si ferma", testo)
        self.assertIn("42s", testo)


if __name__ == "__main__":
    unittest.main()
