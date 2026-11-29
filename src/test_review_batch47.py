#!/usr/bin/env python3
"""Regression del Batch 47 (CI hardware e revisione delle revisioni).

Difetti verificati: ffprobe assunto presente nella CI, merge OCR che perdeva
frasi nuove, conteggio P2 che oltrepassava il confine di frase, riepilogo preview
con data vecchia, clean-cache che cancellava cartelle esterne intere, modelli
.en/distil rifiutati senza faster-whisper, slide uniforme certificata senza
estrarre frame, flow detection ingannata da conteggi/richiami, override vuoto,
marchi con parte frazionaria, accurate che ereditava ancore greedy, riparazione
guidata che spostava ancore, abort che pubblicava segmenti della run vecchia.

Esegui con: python -m unittest discover -s src -p 'test_review_batch47.py' -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _debug_hardware
import config
import ocr
import timeline
import timeline_override
import video_riuso
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent


class TestCI(unittest.TestCase):
    def test_debug_hardware_senza_ffprobe(self) -> None:
        # La CI ha solo ffmpeg statico (imageio-ffmpeg): niente ffprobe.
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "v.mp4"
            video_path.write_bytes(b"video")
            with mock.patch.object(_debug_hardware.shutil, "which", return_value=None):
                esito = _debug_hardware._probe_video(video_path)
            self.assertNotIn("Traceback", esito)

    def test_ci_esegue_hardware_su_linux_e_windows(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(testo.count("python src/_debug_hardware.py"), 2)


class TestOcrETimeline(unittest.TestCase):
    def test_merge_ocr_conserva_la_frase_nuova(self) -> None:
        nativo = "dato valore e nota " * 16
        ocr_testo = nativo.replace("valore", "valure") + " ATTENZIONE: la scadenza e' il 15 maggio 2026."
        unito = ocr._merge_testo_simile(nativo, ocr_testo)
        self.assertIn("scadenza", unito)
        self.assertNotIn("valure", unito)

    def test_p2_non_oltrepassa_la_frase(self) -> None:
        parole: list[Word] = [
            {"word": "passiamo", "start": 0.0},
            {"word": "alla", "start": 0.2},
            {"word": "3", "start": 0.4},
            {"word": ".", "start": 0.6},
            {"word": "ora", "start": 0.8},
            {"word": "le", "start": 1.0},
            {"word": "13", "start": 1.2},
            {"word": "pagine", "start": 1.4},
        ]
        self.assertNotIn(3, timeline._collect_page_mentions(parole, 20))

    def test_flow_non_confonde_conteggi(self) -> None:
        parole: list[Word] = [
            {"word": "che", "start": 0.0}, {"word": "copre", "start": 0.2},
            {"word": "le", "start": 0.4}, {"word": "13", "start": 0.6},
            {"word": "slide", "start": 0.8}, {"word": "del", "start": 1.0},
            {"word": "documento", "start": 1.2},
            {"word": "passiamo", "start": 10.0}, {"word": "al", "start": 10.2},
            {"word": "blocco", "start": 10.4}, {"word": "successivo", "start": 10.6},
        ]
        self.assertEqual(timeline.detect_flow_from_words(parole, 2.0), "audio-slide")

    def test_override_vuoto_non_blocca_fix_slide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "override.json"
            path.write_text("{}", encoding="utf-8")
            esistenti = timeline_override.aggiorna_file(path, {5: 252.0})
        self.assertEqual(esistenti, {5: 252.0})

    def test_override_duplicato_spiega_skip_slides(self) -> None:
        with self.assertRaises(ValueError) as esito:
            timeline_override.leggi_override.__globals__["_da_lista"](
                [{"slide": 2, "start": 0.0}, {"slide": 2, "start": 10.0}]
            )
        self.assertIn("--skip-slides", str(esito.exception))


class TestConfigECache(unittest.TestCase):
    def test_alias_whisper_senza_faster_whisper(self) -> None:
        with mock.patch.dict(sys.modules, {"faster_whisper": None, "faster_whisper.utils": None}):
            self.assertEqual(
                config.parse_args(["--whisper-model", "SMALL.EN"]).whisper_model, "small.en"
            )

    def test_clean_cache_non_cancella_cartella_esterna(self) -> None:
        import cache_maintenance

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            (cache / "embedding_model").mkdir(parents=True)
            (cache / "embedding_model" / "model.bin").write_bytes(b"x" * 50)
            esterna = base / "condivisa"
            (esterna / "embedding_model").mkdir(parents=True)
            (esterna / "embedding_model" / "model.bin").write_bytes(b"y" * 50)
            (esterna / "appunti.txt").write_text("importante", encoding="utf-8")
            esito = cache_maintenance.clean_cache(
                cache, include_models=True, active_keys=set(), extra_model_dirs=[esterna]
            )
            self.assertTrue((esterna / "appunti.txt").exists())
            self.assertGreater(esito["model_bytes"], 0)

    def test_marca_frazionaria_non_riusa_video(self) -> None:
        # 5.9 non e' un intero: deve valere come marca non valida.
        self.assertEqual(video_riuso._intero_marca(5.9, 17), 17)
        self.assertEqual(video_riuso._intero_marca(5, 17), 5)


class TestOrchestrazione(unittest.TestCase):
    def test_slide_uniforme_richiede_il_frame(self) -> None:
        sorgente = (ROOT / "src" / "video.py").read_text(encoding="utf-8")
        blocco = sorgente.split("for i, slide, t, frame in candidati:", 1)[1]
        self.assertIn("if slide in nulle:", blocco)

    def test_riparazione_riceve_le_ancore(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("anchors=flow_anchors", sorgente)
        self.assertIn("anchors=anchors", (ROOT / "src" / "semantic_sync.py").read_text(encoding="utf-8"))

    def test_abort_non_pubblica_segmenti_vecchi(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("da_run_precedente", sorgente)

    def test_preview_usa_data_corrente(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(sorgente.count('data=time.strftime("%d/%m/%Y")'), 4)


if __name__ == "__main__":
    unittest.main()
