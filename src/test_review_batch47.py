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

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _debug_hardware
import config
import main
import ocr
import pipeline_verifica
import riepilogo
import timeline
import timeline_override
import video
import video_riuso
from aiuti_test import isola_cache_di_main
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
        # Parsare il YAML: contare la stringa non direbbe se lo step e' in due
        # job diversi, attivi e su piattaforme diverse.
        import yaml

        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        piattaforme: list[str] = []
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if step.get("run") == "python src/_debug_hardware.py":
                    self.assertNotIn("if", step)
                    piattaforme.append(str(job.get("runs-on", "")))
        self.assertTrue(any("ubuntu" in p for p in piattaforme))
        self.assertTrue(any("windows" in p for p in piattaforme))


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
    def test_slide_uniforme_confronta_il_colore_del_frame(self) -> None:
        # Una slide bianca e un frame nero: il vettore grigio e' nullo per
        # entrambi, ma il colore no. Il segmento deve essere un mismatch.
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = base / "bianca.png"
            frame = base / "nero.png"
            Image.new("RGB", (80, 60), (255, 255, 255)).save(slide)
            Image.new("RGB", (80, 60), (0, 0, 0)).save(frame)

            def estrai(v: object, tempi: list[float], file: list[Path]) -> bool:
                for f in file:
                    Image.open(frame).save(f)
                return True

            with mock.patch.object(video, "_extract_frames_batch", side_effect=estrai):
                esito = video.frame_consistency_check(
                    "video.mp4", [(1, 0.0, 10.0)], [str(slide)], base / "verify"
                )
        self.assertTrue(esito["mismatches"])
        self.assertEqual(esito["coherent"], 0)

    def test_riparazione_riceve_le_ancore(self) -> None:
        # Verifica il kwargs effettivo, non la presenza della stringa nel
        # sorgente (che potrebbe stare in una chiamata morta).
        parole: list[Word] = [{"word": "ciao", "start": 0.0}]
        with mock.patch.object(
            pipeline_verifica, "repair_segments_from_frames_from_words", return_value=([], [])
        ) as ripara:
            pipeline_verifica._repair_durations_from_frames(
                [10.0, 10.0], [1, 2], [], parole, ["a", "b"],
                main.SemanticOptions(), anchors={2: 10.0},
            )
        self.assertEqual(ripara.call_args.kwargs["anchors"], {2: 10.0})

    def test_abort_non_pubblica_segmenti_vecchi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            vecchio = {
                "versione": 1,
                "sorgenti": {"pdf": "vecchio.pdf"},
                "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
                "frame_check": {"checked": 1},
            }
            rapporto = cache / "sync_report.json"
            rapporto.write_text(json.dumps(vecchio), encoding="utf-8")
            # L'abort aggiorna anche la pagina leggibile accanto all'output
            # dell'ULTIMA run (stato di processo): senza isolarlo finiva in una
            # cartella temporanea gia' cancellata da un altro test, che veniva
            # ricreata solo per contenere un riepilogo finto.
            with mock.patch.object(main, "CACHE_DIR", cache), mock.patch.object(
                main._STATO_RUN, "output_path", None, create=True
            ):
                main._invalida_artefatti_run("interrotto", report_corrente=False)
            dati = json.loads(rapporto.read_text(encoding="utf-8"))
            self.assertNotIn("segments", dati)
            self.assertNotIn("sorgenti", dati)
            self.assertTrue(dati["da_run_precedente"])

            rapporto.write_text(json.dumps(vecchio), encoding="utf-8")
            # L'abort aggiorna anche la pagina leggibile accanto all'output
            # dell'ULTIMA run (stato di processo): senza isolarlo finiva in una
            # cartella temporanea gia' cancellata da un altro test, che veniva
            # ricreata solo per contenere un riepilogo finto.
            with mock.patch.object(main, "CACHE_DIR", cache), mock.patch.object(
                main._STATO_RUN, "output_path", None, create=True
            ):
                main._invalida_artefatti_run("interrotto", report_corrente=True)
            dati = json.loads(rapporto.read_text(encoding="utf-8"))
            self.assertIn("segments", dati)
            self.assertNotIn("da_run_precedente", dati)

    def test_preview_usa_data_corrente(self) -> None:
        isola_cache_di_main(self)
        # Non contare le occorrenze della stringa nel sorgente: verificare la
        # data passata a `scrivi_riepilogo` durante una vera invalidazione.
        with (
            mock.patch.object(riepilogo, "scrivi_riepilogo") as scrivi,
            mock.patch.object(main.time, "strftime", return_value="01/01/2030"),
            mock.patch.object(
                main._STATO_RUN, "output_path", Path("out.mp4"), create=True
            ),
        ):
            main._invalida_artefatti_run("motivo", report_corrente=False)
        self.assertEqual(scrivi.call_args.kwargs["data"], "01/01/2030")

    def test_abort_non_risuscita_la_cartella_cancellata(self) -> None:
        """Un output in una cartella sparita non deve ricrearla.

        `atomic_write_text` fa `mkdir(parents=True)`: l'abort risuscitava la
        cartella di un output cancellato nel frattempo solo per lasciarci
        dentro un riepilogo che nessuno avrebbe letto.
        """
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            sparita = base / "sparita"
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(
                    main._STATO_RUN, "output_path", sparita / "video_finale.mp4", create=True
                ),
            ):
                main._invalida_artefatti_run("interrotto", report_corrente=False)
            self.assertFalse(sparita.exists())


if __name__ == "__main__":
    unittest.main()
