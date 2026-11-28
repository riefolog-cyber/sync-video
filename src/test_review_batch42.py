#!/usr/bin/env python3
"""Regression del Batch 42 (revisione delle revisioni, finestre e orchestrazione).

Difetti verificati: durata non finita che faceva sparire tutte le parole,
finestra zero che divideva per zero, timestamp sporco in TimeIndex/refine,
OverflowError nell'SRT, messaggio override con range falso, titolo tagliato
male, sidecar DPI ignorato dalla cache principale, PDF degradato riusato senza
opt-in, ARM che chiedeva spazio per Whisper, device non valido che restava
"esplicito", prefetch ARM, chiave A/B senza identita' trascrizione, lock condiviso
che distruggeva l'altra run, verifica frame con canvas della slide saltata.

Esegui con: python -m unittest discover -s src -p 'test_review_batch42.py' -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import chunks
import config
import main
import semantic_sync
import subtitles
import timeline_override

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"


class TestFinestreETimestamp(unittest.TestCase):
    def test_durata_non_finita_con_parola_a_zero_emette_una_finestra(self) -> None:
        for durata in (float("inf"), float("nan"), 0.0, -1.0):
            with self.subTest(durata=durata):
                finestre = chunks.build_windows(
                    [{"word": "ciao", "start": 0.0}], durata, 4.0
                )
                self.assertEqual([p for w in finestre for p in w["words"]], ["ciao"])

    def test_min_gap_blocks_con_finestra_zero_non_divide_per_zero(self) -> None:
        # Non deve sollevare: con la finestra clampata a 1s il minimo e' 6 blocchi.
        self.assertGreaterEqual(semantic_sync._min_gap_blocks(3, 30, 6.0, 0.0), 1)

    def test_time_index_scarta_parole_con_timestamp_sporco(self) -> None:
        indice = chunks.TimeIndex(
            [
                {"word": "x", "start": None},  # type: ignore[typeddict-item]
                {"word": "y", "start": 1.0},
                {"word": "z", "start": "n/d"},  # type: ignore[typeddict-item]
            ]
        )
        self.assertEqual(indice.window(0, 2), ["y"])

    def test_srt_con_timestamp_intero_gigante_non_muore(self) -> None:
        parole = [{"word": "ciao", "start": 0.0, "end": 10**400}]
        srt = subtitles.build_srt(parole)
        self.assertIn("ciao", srt)

    def test_override_con_timeline_buchi_dice_i_numeri_veri(self) -> None:
        with self.assertRaises(ValueError) as esito:
            timeline_override.applica_override(
                {1: 0.0, 3: 20.0, 5: 40.0}, {4: 30.0}, 60.0, 5.0
            )
        testo = str(esito.exception)
        self.assertIn("1, 3, 5", testo)
        self.assertNotIn("1-5", testo)

    def test_titolo_con_due_punti_all_inizio_non_perde_la_prima_parola(self) -> None:
        self.assertEqual(subtitles._titolo_capitolo("Il Mito: la vendetta", 5), "Il Mito")


class TestOcrEConfig(unittest.TestCase):
    def test_sidecar_dpi_ignore_dalla_cache_principale(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("slide_png_dpi_corrisponde(f, args.dpi)", sorgente)
        self.assertIn('"slide_*.png*"', sorgente)

    def test_pdf_degradato_non_riusato_senza_optin(self) -> None:
        sorgente = (ROOT / "src" / "ocr.py").read_text(encoding="utf-8")
        self.assertIn("ricostruito senza grafica (non autorizzato)", sorgente)
        self.assertIn("fallback_senza_grafica", sorgente)

    def test_area_immagini_somma_i_tasselli(self) -> None:
        sorgente = (ROOT / "src" / "ocr.py").read_text(encoding="utf-8")
        self.assertIn("area_immagini += abs(r.width * r.height)", sorgente)

    def test_su_arm_la_seconda_destinazione_spazio_non_include_whisper(self) -> None:
        with (
            mock.patch.object(config, "IS_ARM", True),
            mock.patch.object(config, "_gia_scaricato", return_value=False),
            mock.patch.object(config, "_stesso_disco", return_value=True),
        ):
            destinazioni = config._destinazioni_spazio_modelli(
                Path("cache/embedding"), "small", ""
            )
        self.assertIsNotNone(destinazioni)
        self.assertEqual(len(destinazioni or []), 1)

    def test_device_non_valito_rimosso_dall_ambiente(self) -> None:
        with mock.patch.dict(os.environ, {"WHISPER_DEVICE": "gpu"}):
            ripiego = config._env_device("WHISPER_DEVICE", ("cpu", "cuda"), "cpu", str.lower)
            self.assertEqual(ripiego, "cpu")
            self.assertNotIn("WHISPER_DEVICE", os.environ)

    def test_prefetch_su_arm_non_scarica_whisper(self) -> None:
        args = SimpleNamespace(
            semantic_model="e5",
            semantic_cache_dir=str(Path(tempfile.gettempdir()) / "emb"),
            semantic_model_alternate="",
            whisper_model="small",
            openvino_model_dir=str(Path(tempfile.gettempdir()) / "ov"),
            transcriber="auto",
        )
        with (
            mock.patch.object(main, "IS_ARM", True),
            mock.patch("semantic_sync._load_embed_model", return_value=object()),
            mock.patch("huggingface_hub.snapshot_download") as scarica,
        ):
            esito = main._prefetch_models(args)
        self.assertTrue(esito)
        scarica.assert_not_called()


class TestOrchestrazione(unittest.TestCase):
    def test_chiave_ab_cambia_con_il_modello_di_trascrizione(self) -> None:
        base = {"semantic_model": "e5", "semantic_window": 4.0, "semantic_min_duration": 3.0,
                "semantic_temperature": 0.15, "no_cache": False}
        a = SimpleNamespace(**base, whisper_model="small")
        b = SimpleNamespace(**base, whisper_model="large-v3")
        self.assertNotEqual(
            main._beam_ab_cache_key("slide", "a" * 32, a),
            main._beam_ab_cache_key("slide", "a" * 32, b),
        )
        c = SimpleNamespace(**base)
        self.assertNotIn("<MagicMock", main._beam_ab_cache_key("slide", "a" * 32, c))

    def test_lock_occupato_non_invalida_gli_artefatti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(json.dumps({"segments": []}), encoding="utf-8")
            (base / "timeline_finale.json").write_text("[]", encoding="utf-8")
            page = base / "riepilogo.md"
            page.write_text("video pronto", encoding="utf-8")
            with (
                mock.patch.object(main, "CACHE_DIR", base),
                mock.patch.object(
                    main,
                    "parse_args",
                    return_value=SimpleNamespace(
                        output_video=str(base / "v.mp4"),
                        version=False,
                        cache_du=False,
                        frozen_report=False,
                        review=False,
                        solo_riepilogo=False,
                    ),
                ),
                mock.patch.object(main, "installa_dipendenze_se_mancano", return_value=False),
                mock.patch("main.BloccoRun.tenta", return_value=main.OCCUPATO),
                self.assertRaises(SystemExit),
            ):
                main.main([])
            self.assertIn("video pronto", page.read_text(encoding="utf-8"))
            self.assertTrue((base / "timeline_finale.json").exists())

    def test_controllo_audio_dopo_l_encoding(self) -> None:
        # La guardia va chiamata con video_generato=True anche dopo l'encoding:
        # senza, un podcast sostituito mentre ffmpeg lavora passa inosservato.
        report: dict[str, object] = {"segments": []}
        with (
            mock.patch.object(main, "_audio_cambiato_durante_la_run", return_value=True),
            mock.patch.object(main, "_abort_senza_video") as abort,
        ):
            main._verifica_audio_invariato(
                report, Path("podcast.m4a"), "hash", Path("video.mp4"), video_generato=True
            )
        self.assertTrue(abort.called)
        self.assertTrue(abort.call_args.kwargs["video_generato"])

    def test_riferimenti_frame_usano_le_slide_mostrate(self) -> None:
        file_show = ["/tmp/second.png", "/tmp/third.png"]
        riferimenti = main._slide_files_per_verifica([2, 3], file_show)
        self.assertEqual(riferimenti, ["/tmp/second.png", "/tmp/second.png", "/tmp/third.png"])


class TestScript(unittest.TestCase):
    def test_bat_non_ricostruisce_il_percorso_report(self) -> None:
        sorgente = (ROOT / "check_embedding_models.bat").read_text(encoding="utf-8")
        self.assertNotIn("CARTELLA_CACHE", sorgente)

    def test_embedding_cache_dir_ha_precedenza_su_cache_dir(self) -> None:
        sorgente = (SCRIPTS / "check_fastembed_upgrade.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("EMBEDDING_CACHE_DIR")', sorgente)


if __name__ == "__main__":
    unittest.main()
