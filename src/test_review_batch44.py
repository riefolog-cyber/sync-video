#!/usr/bin/env python3
"""Regression del Batch 44 (revisione delle revisioni, decoder e orchestrazione).

Difetti verificati: probe GPU con esito vuoto creduto fallito, vergine uniforme
che faceva ancora abortire --strict-sync, encoder override non compilato in OK,
UnicodeDecodeError nella trascrizione, log CUDA/int8, clean-cache con opzioni
a uscita anticipata e nome file non standard, chiave A/B senza device OpenVINO,
chiave trascrizione inesistente nel report, gate strict-sync su slide saltate,
anno di un titolo scambiato per numero di pagina, doppione al giunto con offset
non nullo, modello OpenVINO storico riusato con un ID personalizzato, "però"
non normalizzato, rimappi isolati accettati, script e .bat che non segnalano
fallimenti.

Esegui con: python -m unittest discover -s src -p 'test_review_batch44.py' -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import config
import machine_setup
import main
import semantic_sync
import subtitles
import timeline
import transcription
import verifica_pc
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class TestHardwareECache(unittest.TestCase):
    def test_sysfs_senza_gpu_non_e_un_probe_fallito(self) -> None:
        with (
            mock.patch.object(machine_setup, "_run", return_value=""),
            mock.patch("glob.glob", return_value=[]),
            mock.patch.object(Path, "is_dir", return_value=True),
            mock.patch.object(machine_setup, "_write_hardware") as salva,
            mock.patch.object(machine_setup, "_provision", side_effect=lambda rec, d: rec),
            mock.patch.object(machine_setup, "_validate", side_effect=lambda rec, d: rec),
            mock.patch.object(machine_setup, "_apply_video_encoder"),
            mock.patch.object(machine_setup, "_warn_ram_bassa"),
            mock.patch.object(machine_setup, "_apply"),
            mock.patch.object(machine_setup, "_engine_note", return_value=""),
        ):
            machine_setup._ULTIMO_PROBE_FALLITO = True
            machine_setup.machine_setup(
                SimpleNamespace(
                    openvino_model_dir="ov", transcriber="whisper",
                    whisper_device="auto", whisper_compute_type="auto",
                    whisper_model="small", video_encoder="auto",
                ),
                force=True,
            )
        self.assertTrue(salva.called)
        self.assertFalse(machine_setup._ULTIMO_PROBE_FALLITO)

    def test_log_cuda_usa_il_compute_type_reale(self) -> None:
        sorgente = (ROOT / "src" / "machine_setup.py").read_text(encoding="utf-8")
        self.assertIn('getattr(args, "whisper_compute_type", "float16")', sorgente)

    def test_override_encoder_non_compilato_non_dice_ok(self) -> None:
        relazione = verifica_pc.Relazione()
        # ffmpeg con SOLO libx264: nvenc non e' compilato.
        esito_finto = SimpleNamespace(stdout=" V..... libx264 software", returncode=0)
        with (
            mock.patch.dict(os.environ, {"VIDEO_ENCODER": "h264_nvenc"}),
            mock.patch.object(verifica_pc.shutil, "which", return_value="ffmpeg"),
            mock.patch.object(verifica_pc.subprocess, "run", return_value=esito_finto),
            mock.patch("machine_setup.detect_gpus", return_value=["NVIDIA GeForce"]),
        ):
            verifica_pc.prova_ffmpeg(relazione)
        self.assertEqual(relazione.esiti[0].stato, verifica_pc.AVV)

    def test_trascrizione_equivalente_ignora_byte_rotto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "transcript_rotto.json").write_bytes(b'{"params": \xff}')
            with mock.patch.object(main, "CACHE_DIR", base):
                self.assertIsNone(main._trascrizione_equivalente("chiave", {}))

    def test_clean_cache_rifiuta_versione_e_frozen_report(self) -> None:
        for extra in ("--version", "--frozen-report"):
            with self.subTest(extra=extra), self.assertRaises(SystemExit) as esito:
                config.parse_args(["--clean-cache", extra])
            self.assertEqual(esito.exception.code, 2)

    def test_clean_cache_riconosce_il_nome_non_standard(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn('args.pdf == DEFAULT_PDF', sorgente)


class TestTimelineETrascrizione(unittest.TestCase):
    def test_anno_non_scambiato_per_numero_slide(self) -> None:
        self.assertEqual(
            subtitles._titolo_capitolo("1984 George Orwell", 3), "1984 George Orwell"
        )
        self.assertEqual(
            subtitles._titolo_capitolo("15 La via della pace", 15), "La via della pace"
        )

    def test_pero_interrompe_la_frase(self) -> None:
        parole: list[Word] = [
            {"word": "tutte", "start": 0.0},
            {"word": "però", "start": 0.2},
            {"word": "13", "start": 0.4},
            {"word": "slide", "start": 0.6},
        ]
        self.assertFalse(timeline._preceded_by_determiner(parole, 2))

    def test_doppione_al_giunto_con_offset_non_nullo(self) -> None:
        # Stesso caso del batch 35, ma il decoder assegna 0.05s invece di 0.
        class Seg:
            def __init__(self) -> None:
                self.text = "La ha finito"
                self.start = 0.05
                self.end = 1.5
                self.words = [
                    SimpleNamespace(word="La", start=0.05),
                    SimpleNamespace(word="ha", start=0.8),
                    SimpleNamespace(word="finito", start=1.1),
                ]

        precedenti: list[Word] = [
            {"word": "prima", "start": 1.0},
            {"word": "La", "start": 9.69},
        ]
        raccolte = transcription._collect_words(
            [Seg()], offset=7.89, precedenti=precedenti
        )
        self.assertNotIn("La", [p["word"] for p in raccolte])

    def test_id_openvino_custom_non_riusa_cartella_senza_marcatore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "model.bin").write_bytes(b"x")
            (base / "config.json").write_text("{}", encoding="utf-8")
            self.assertFalse(
                transcription.openvino_model_id_ok(base, "Org/CUSTOM")
            )
            self.assertTrue(
                transcription.openvino_model_id_ok(
                    base, config.DEFAULT_OPENVINO_MODEL_ID
                )
            )

    def test_rimappi_isolati_non_cambiano_le_ancore_confermate(self) -> None:
        # Due sole ancore sfasate in modo diverso, con due che si confermano:
        # il drift e' rumore, non deve riscrivere i tempi pronunciati.
        def embed_fn(testi: list[str]) -> object:
            import numpy as np

            out = []
            for t in testi:
                v = np.zeros(5, dtype=np.float32)
                if "uno" in t:
                    v[0] = 1
                elif "due" in t:
                    v[1] = 1
                elif "tre" in t:
                    v[2] = 1
                elif "quattro" in t:
                    v[3] = 1
                elif "cinque" in t:
                    v[4] = 1
                else:
                    v[0] = 1
                out.append(v)
            return np.array(out)

        words: list[Word] = [
            {"word": "primo", "start": 100.0}, {"word": "secondo", "start": 200.0},
            {"word": "terzo", "start": 300.0}, {"word": "quarto", "start": 400.0},
        ]
        # Tre ancore: due confermano (off 0), una isolata propone +1.
        report: dict[str, object] = {}
        esito = semantic_sync.verify_anchor_mapping_embedding(
            ["uno", "due", "tre", "quattro", "cinque"],
            words,
            {2: 100.0, 3: 200.0, 4: 300.0},
            total_slides=5,
            embed_fn=embed_fn,  # type: ignore[arg-type]
            report=report,
        )
        # Nessun documento impone qui un rimappo: le ancore restano quelle date.
        self.assertIsNone(esito)


class TestOrchestrazione(unittest.TestCase):
    def test_slide_uniforme_non_fa_incomplete(self) -> None:
        sorgente = (ROOT / "src" / "video.py").read_text(encoding="utf-8")
        self.assertIn("uniformi: list[int]", sorgente)
        self.assertIn('"uniformi": uniformi', sorgente)

    def test_chiave_ab_comprende_device_openvino(self) -> None:
        base = {
            "semantic_model": "e5", "semantic_window": 4.0,
            "semantic_min_duration": 3.0, "semantic_temperature": 0.15,
            "no_cache": False,
        }
        a = SimpleNamespace(**base, openvino_device="GPU", openvino_model_dir="ov")
        b = SimpleNamespace(**base, openvino_device="CPU", openvino_model_dir="ov")
        self.assertNotEqual(
            main._beam_ab_cache_key("slide", "a" * 32, a),
            main._beam_ab_cache_key("slide", "a" * 32, b),
        )

    def test_report_cita_la_cache_effettivamente_letta(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn(
            "chiave_parole_effettiva = _chiave_trascrizione_equivalente", sorgente
        )

    def test_gate_strict_sync_ignora_le_slide_saltate(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("slide_ids[pos] not in skip_set", sorgente)
        self.assertIn("slide_ids[0] not in skip_set", sorgente)

    def test_prova_materiale_non_confonde_abort(self) -> None:
        sorgente = (SCRIPTS / "prova_materiale_reale.py").read_text(encoding="utf-8")
        self.assertIn("SystemExit as e", sorgente)


class TestScript(unittest.TestCase):
    def test_confronta_embedding_esce_1_senza_modelli(self) -> None:
        testo = (ROOT / "confronta-embedding.ps1").read_text(encoding="utf-8")
        self.assertIn("exit 1", testo)

    def test_pulisci_usa_la_cache_risolta(self) -> None:
        testo = (ROOT / "pulisci.bat").read_text(encoding="utf-8")
        self.assertIn("CACHE_REALE", testo)
        self.assertIn("!CACHE_REALE!", testo)

    def test_test_docs_non_ignora_i_comandi_falliti(self) -> None:
        import test_docs

        with self.assertRaises(RuntimeError):
            test_docs._conta_test("test_modulo_inesistente")


if __name__ == "__main__":
    unittest.main()
