#!/usr/bin/env python3
"""Regression del Batch 43 (revisione delle revisioni, hardware/cache e report).

Difetti verificati: fallback GPU buttato via da un probe fallito, cache JSON con
byte non UTF-8 che abortisce la pulizia, glob non protetto in --review, encoder
override non utilizzabile annunciato come OK, log CUDA mentre la run gira in CPU,
riepilogo azzerato da un campo non iterabile, slide 1 rifiutata nei file copiati
da timeline_finale.json, slide uniforme segnalata come mismatch, video riusato
che dice "GPU", chiave A/B incompleta, --clean-cache che cancella la misura A/B,
PDF degradato distrutto, controllo audio mancante dopo il secondo encoding.

Esegui con: python -m unittest discover -s src -p 'test_review_batch43.py' -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cache_maintenance
import machine_setup
import pipeline_cache
import pipeline_report
import riepilogo
import timeline_override
import verifica_pc
import video

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import prova_materiale_reale as pmr  # noqa: E402


class TestHardwareECache(unittest.TestCase):
    def test_probe_lspci_mancato_non_butta_la_gpu_di_nvidia_smi(self) -> None:
        # NON patchare `_run`: e' proprio la funzione che marca il fallimento.
        # Si patcha subprocess.run perche' la logica reale giri davvero.
        def falso_subprocess(cmd: list[str], **kw: object) -> object:
            if cmd[0] == "lspci":
                raise FileNotFoundError("pciutils assente")
            if cmd[0] == "nvidia-smi":
                return SimpleNamespace(
                    returncode=0, stdout="GPU 0: NVIDIA A100-SXM4-40GB\n", stderr=""
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        args = SimpleNamespace(
            openvino_model_dir="ov",
            transcriber="whisper",
            whisper_device="auto",
            whisper_compute_type="auto",
            whisper_model="small",
            video_encoder="auto",
        )
        with (
            mock.patch.object(machine_setup.sys, "platform", "linux"),
            mock.patch.object(machine_setup.subprocess, "run", side_effect=falso_subprocess),
            mock.patch.object(machine_setup, "_write_hardware") as salva,
            mock.patch.object(machine_setup, "_provision", side_effect=lambda rec, d: rec),
            mock.patch.object(machine_setup, "_validate", side_effect=lambda rec, d: rec),
            mock.patch.object(machine_setup, "_apply_video_encoder"),
            mock.patch.object(machine_setup, "_warn_ram_bassa"),
            mock.patch.object(machine_setup, "_apply"),
            mock.patch.object(machine_setup, "_engine_note", return_value=""),
        ):
            machine_setup.machine_setup(args, force=True)
        self.assertTrue(salva.called)
        self.assertTrue(any("NVIDIA" in g for g in salva.call_args.args[0]))
        self.assertFalse(machine_setup._ULTIMO_PROBE_FALLITO)

    def test_json_non_utf8_non_abortisce_i_reader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_bytes(b'{"a": \xff}')
            self.assertIsNone(pipeline_cache.load_sync_report(cache_dir=base))
            (base / "cache.json").write_bytes(b'{"a": \xff}')
            self.assertIsNone(
                pipeline_cache.load_cache("cache", cache_dir=base)
            )

    def test_glob_non_leggibile_restituisce_lista_vuota(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(Path, "glob", side_effect=OSError("ACL")),
        ):
            self.assertEqual(pipeline_cache.latest_transcript_words(cache_dir=Path(tmp)), [])

    def test_clean_cache_non_si_ferma_su_un_report_corrotto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_bytes(b'{"a": \xff}')
            parziali = base / "parziali"
            parziali.mkdir()
            vecchio = parziali / "vecchio.json"
            vecchio.write_text("{}", encoding="utf-8")
            old = 0.0
            os.utime(vecchio, (old, old))
            esito = cache_maintenance.clean_cache(
                base, active_keys=set(), include_models=False
            )
            self.assertIn("parziali", esito)
            self.assertFalse(vecchio.exists())

    def test_override_encoder_non_compilato_diventa_avv(self) -> None:
        relazione = verifica_pc.Relazione()
        esito_finto = SimpleNamespace(stdout=" V..... h264_nvenc nvenc", returncode=0)
        with (
            mock.patch.dict(os.environ, {"VIDEO_ENCODER": "h264_videotoolbox"}),
            mock.patch.object(verifica_pc.shutil, "which", return_value="ffmpeg"),
            mock.patch.object(verifica_pc.subprocess, "run", return_value=esito_finto),
            mock.patch("machine_setup.detect_gpus", return_value=["NVIDIA GeForce"]),
        ):
            verifica_pc.prova_ffmpeg(relazione)
        self.assertEqual(relazione.esiti[0].stato, verifica_pc.AVV)

    def test_log_device_dopo_apply(self) -> None:
        sorgente = (ROOT / "src" / "machine_setup.py").read_text(encoding="utf-8")
        indice_apply = sorgente.index("    _apply(args, rec)")
        self.assertGreater(sorgente.index("Device faster-whisper effettivo", indice_apply), indice_apply)


class TestReportEVideo(unittest.TestCase):
    def test_riepilogo_campi_non_iterabili_non_lo_cancellano(self) -> None:
        for valore in (5, 1.5, True):
            with self.subTest(valore=valore):
                testo = riepilogo.riepilogo_html(
                    {"segments": valore, "anchors": {"mentions_off": valore, "unanchored_slides": valore}},
                    "video.mp4",
                    "28/11/2026",
                )
                self.assertIn('<span class="etichetta">Pagine</span>', testo)

    def test_slide_uno_a_zero_da_file_copiato_e_accettata(self) -> None:
        nuova, mosse = timeline_override.applica_override(
            {1: 0.0, 2: 76.0}, {1: 0.0, 2: 80.0}, 200.0, 3.0
        )
        self.assertEqual(mosse, [(2, 76.0, 80.0)])
        self.assertEqual(nuova[1], 0.0)

    def test_slide_uno_spostata_viene_ancora_rifiutata(self) -> None:
        with self.assertRaises(ValueError):
            timeline_override.applica_override({1: 0.0, 2: 76.0}, {1: 5.0}, 200.0, 3.0)

    def test_slide_uniforme_non_e_un_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            from PIL import Image

            percorso = base / "piatta.png"
            Image.new("RGB", (80, 60), (255, 255, 255)).save(percorso)
            frame = base / "frame.png"
            Image.new("RGB", (80, 60), (255, 255, 255)).save(frame)
            def estraci(video_path: object, tempi: list[float], file: list[Path]) -> bool:
                for f in file:
                    Image.open(frame).save(f)
                return True

            with mock.patch.object(video, "_extract_frames_batch", side_effect=estraci), mock.patch.object(
                video, "_extract_frame", side_effect=lambda v, t, f: Image.open(frame).save(f)
            ):
                esito = video.frame_consistency_check(
                    "video.mp4", [(1, 0.0, 10.0)], [str(percorso)], base / "verify"
                )
        self.assertEqual(esito["mismatches"], [])
        self.assertFalse(esito["incomplete"])
        self.assertEqual(esito["checked"], 1)
        self.assertEqual(esito["coherent"], 1)

    def test_video_riusato_con_encoder_non_dice_gpu(self) -> None:
        output: list[str] = []
        # `print_timing` scrive lo storico in cache: senza `cache_dir` i valori
        # finti di questo test finivano in .cache/timing_history.jsonl della
        # macchina, in mezzo alle run vere.
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            pipeline_report.log,
            "info",
            side_effect=lambda msg, *a, **k: output.append(" ".join([str(msg), *(str(x) for x in a)])),
        ):
            pipeline_report.print_timing(
                1.0, 1.0, 1.0, 1.0, 1.0, 0.0, 4.0,
                video_encoder="h264_nvenc", video_presente=True, cache_dir=Path(tmp),
            )
        testo = " ".join(output)
        self.assertIn("riusato", testo)
        self.assertNotIn("(GPU)", testo)


class TestOrchestrazioneEScript(unittest.TestCase):
    def test_chiave_ab_comprende_i_parametri_decoder(self) -> None:
        base = {"semantic_model": "e5", "semantic_window": 4.0, "semantic_min_duration": 3.0,
                "semantic_temperature": 0.15, "no_cache": False}
        riferimento = SimpleNamespace(**base)
        chiave = _beam_key(riferimento)
        for campo, valore in (
            ("whisper_compute_type", "float16"), ("whisper_beam", 5),
            ("whisper_batch", 8), ("lang", "en"),
        ):
            with self.subTest(campo=campo):
                args = SimpleNamespace(**{**base, campo: valore})
                self.assertNotEqual(_beam_key(args), chiave)

    def test_clean_cache_conserva_le_chiavi_beamab(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn('beamab_*_{hash_audio[:12]}*.json', sorgente)

    def test_pdf_degradato_non_distrutto_dal_rifiuto(self) -> None:
        sorgente = (ROOT / "src" / "ocr.py").read_text(encoding="utf-8")
        self.assertIn("if non_autorizzato:", sorgente)
        self.assertTrue(sorgente.index("if non_autorizzato:") < sorgente.index("for stale in (pdf_path, marker_path)"))

    def test_audio_ricontrollato_dopo_il_secondo_encoding(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        blocco = sorgente.split("inizio_secondo_encoding", 1)[1]
        self.assertIn("_verifica_audio_invariato(", blocco.split("t_video +=", 1)[0])

    def test_prova_materiale_pipeline_interrotta_esce_2(self) -> None:
        with (
            mock.patch.object(pmr, "_materiale", return_value=(Path("a.pdf"), Path("a.m4a"))),
            mock.patch("main.main", side_effect=SystemExit(1)),
            self.assertRaises(SystemExit) as esito,
        ):
            pmr.main([])
        self.assertEqual(esito.exception.code, pmr.ESITO_NON_VERIFICABILE)

    def test_ci_non_maschera_exit_con_head(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertNotIn("ffmpeg -version | head", testo)
        self.assertNotIn("tesseract --version | head", testo)

    def test_docs_prefetch_mentiona_arm(self) -> None:
        testo = (ROOT / "docs" / "comandi.md").read_text(encoding="utf-8")
        self.assertIn("ARM nativo", testo)

    def test_test_docs_non_salta_in_silenzio(self) -> None:
        testo = (ROOT / "src" / "test_docs.py").read_text(encoding="utf-8")
        self.assertNotIn("skipTest(", testo)


def _beam_key(args: object) -> str:
    import main

    return main._beam_ab_cache_key("slide", "a" * 32, args)


if __name__ == "__main__":
    unittest.main()
