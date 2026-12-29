#!/usr/bin/env python3
"""Regression del Batch 51 (review delle correzioni del batch 50).

Difetti verificati: venv --fresh rimossa solo in Scripts, pip senza timeout,
numpy senza tetto, .venv che non esporta SYNC_VIDEO_ARCH, comandi di uscita
combinabili, marker report_generato non azzerato se parse_args esce, riepilogo
aggiornato senza report, "nessun video" con video generato, --review che lascia
link a anteprime cancellate, ~ in override/ambiente, clean-cache che ignora i
percorsi CLI, lingua OCR multipla che disattiva tutte le lingue, stopwords
solo italiane, PDF di 3 caratteri perso, slide con testo debole certificate,
tolleranza colore troppo larga, e varie regole di ancore.

Esegui con: python -m unittest discover -s src -p 'test_review_batch51.py' -v
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import main
import ocr
import pipeline_cache
import pipeline_review
import timeline
import transcription
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent


def _parole(frase: str, passo: float = 1.0) -> list[Word]:
    return [{"word": w, "start": i * passo} for i, w in enumerate(frase.split())]


class TestOrchestrazione(unittest.TestCase):
    def test_commands_di_uscita_sono_esclusivi(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as esito:
            config.parse_args(["--review", "--solo-riepilogo"])
        self.assertEqual(esito.exception.code, 2)

    def test_marker_azzzerato_se_parse_args_esce(self) -> None:
        main._STATO_RUN.report_generato = True
        try:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main.main(["--flag-inesistente-xyz"])
            self.assertFalse(main._STATO_RUN.report_generato)
        finally:
            main._STATO_RUN.report_generato = False

    def test_abort_senza_video_non_scrive_riepilogo_se_report_fallisce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / ".cache"
            cache.mkdir()
            output = base / "v.mp4"
            output.write_bytes(b"x")
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 99}], "versione": "OLD"}), encoding="utf-8"
            )
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(
                    pipeline_cache, "atomic_write_text", side_effect=OSError("pieno")
                ),
                mock.patch.object(main, "atomic_write_text", side_effect=OSError("pieno")),
                mock.patch.object(main._STATO_RUN, "output_path", output, create=True),
                mock.patch("riepilogo.scrivi_riepilogo") as scrivi,
                self.assertRaises(SystemExit),
            ):
                main._abort_senza_video(
                    {"segments": [{"slide": 1}]}, "errore", output_path=output
                )
            self.assertFalse(scrivi.called)

    def test_video_generato_non_dichiara_assenza_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / ".cache"
            cache.mkdir()
            output = base / "v.mp4"
            output.write_bytes(b"x")
            report: dict[str, object] = {
                "segments": [{"slide": 1, "start": 0.0, "end": 10.0, "duration": 10.0}]
            }
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(main._STATO_RUN, "output_path", output, create=True),self.assertRaises(SystemExit)
            ):
                main._abort_senza_video(
                    report,
                    "audio cambiato",
                    motivo="audio_sostituito_durante_la_run",
                    output_path=output,
                    video_generato=True,
                )
            dati = json.loads((cache / "sync_report.json").read_text(encoding="utf-8"))
            testo = (base / "riepilogo.html").read_text(encoding="utf-8")
        self.assertFalse(dati["senza_video"])
        self.assertNotIn("nessun video generato", testo)

    def test_review_rimuove_link_anteprime_cancellate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / ".cache"
            review = cache / "review"
            review.mkdir(parents=True)
            video_path = base / "v.mp4"
            video_path.write_bytes(b"x")
            png = review / "confine_slide03_00.png"
            png.write_bytes(b"png")
            report = {
                "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
                "anchors": {"mentions_off": [], "transitions": 0},
            }
            (cache / "sync_report.json").write_text(json.dumps(report), encoding="utf-8")
            (base / "riepilogo.html").write_text(
                "<li>slide 3: dubbio (anteprima: " + str(png) + ")</li>", encoding="utf-8"
            )
            pipeline_review._review_boundary_doubts(video_path, cache_dir=cache)
            testo = (base / "riepilogo.html").read_text(encoding="utf-8")
        self.assertFalse(png.exists())
        self.assertNotIn("anteprima:", testo)

    def test_clean_cache_usa_i_percorsi_cli(self) -> None:
        import cache_maintenance

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / ".cache"
            cache.mkdir()
            alt_emb = base / "emb"
            alt_emb.mkdir()
            alt_ov = base / "ov"
            alt_ov.mkdir()
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                # Anche BASE_DIR: la pulizia legge le cache delle lezioni, e con
                # la radice vera i test dipendevano dal materiale dell'utente.
                mock.patch.object(main, "BASE_DIR", base),
                # `main()` lascia l'output scelto in uno stato di processo:
                # senza isolarlo i test successivi che abortiscono scrivevano
                # `riepilogo.html` nella cartella del progetto.
                mock.patch.object(main._STATO_RUN, "output_path", None, create=True),
                mock.patch.object(cache_maintenance, "clean_cache", return_value={}) as pulisci,
                contextlib.suppress(SystemExit),
            ):
                    main.main(
                        [
                            "--clean-cache", "--include-models", "--yes",
                            "--semantic-cache-dir", str(alt_emb),
                            "--openvino-model-dir", str(alt_ov),
                        ]
                    )
            percorsi = [str(p) for p in pulisci.call_args.kwargs["extra_model_dirs"]]
        self.assertIn(str(alt_emb), percorsi)
        self.assertIn(str(alt_ov), percorsi)

    def test_tilde_in_override_e_variabili_ambiente(self) -> None:
        args = config.parse_args(["--timeline-override", "~/ov.json"])
        self.assertEqual(args.timeline_override, str(Path.home() / "ov.json"))
        self.assertIn("<2.3", config._REQUIRED_PACKAGES["numpy"])


class TestOcrVideo(unittest.TestCase):
    def test_lingue_mancanti_non_disattivano_le_altre(self) -> None:
        usate, mancanti = ocr._lingue_ocr_effettive("ita+eng", {"ita"})
        self.assertEqual(usate, "ita")
        self.assertEqual(mancanti, {"eng"})
        usate, mancanti = ocr._lingue_ocr_effettive("ita+eng", {"ita", "eng"})
        self.assertEqual(usate, "ita+eng")
        self.assertEqual(mancanti, set())

    def test_parola_di_tre_caratteri_non_persa(self) -> None:
        base = "Il documento è importante"
        self.assertNotIn("123", ocr._merge_testo_simile(base, base + " 123"))
        self.assertIn("PDF", ocr._merge_testo_simile(base, base + " PDF"))

    def test_stopwords_inglesi(self) -> None:
        self.assertIn("the", config.get_stopwords("eng"))
        self.assertLess(
            config.get_stopwords("ita"), config.get_stopwords("ita+eng")
        )

    def test_codici_lingua_mappati(self) -> None:
        attesi = {
            "srp": "sr",
            "hye": "hy",
            "slk": "sk",
            "hrv": "hr",
            "fas": "fa",
            "afr": "af",
            "uzb": "uz",
            "chi_sim_vert": "zh",
        }
        for codice, atteso in attesi.items():
            with self.subTest(codice=codice):
                self.assertEqual(transcription._whisper_lang(codice), atteso)


class TestAncore(unittest.TestCase):
    def test_numero_dopo_slide_con_articolo(self) -> None:
        parole = _parole("ora andiamo alla slide come potete vedere la numero tre")
        self.assertEqual(timeline.detect_flow_from_words(parole), "slide-audio")
        self.assertIn(3, timeline.extract_slide_anchors(parole, 20))

    def test_forme_citazione_e_marcatori_discorsivi(self) -> None:
        per_citazione = [
            "passiamo alla slide 2 . come diceva il relatore nella slide 15",
            "passiamo alla slide 2 . come riportato nella slide 15",
        ]
        for frase in per_citazione:
            with self.subTest(frase=frase):
                self.assertEqual(timeline.out_of_range_tail_anchor(_parole(frase), 14, {2: 4.0}), {})
        per_transizione = [
            "passiamo alla slide 2 . guarda e andiamo alla slide 15",
            "passiamo alla slide 2 . vedi e passiamo alla slide 15",
        ]
        for frase in per_transizione:
            with self.subTest(frase=frase):
                self.assertTrue(timeline.out_of_range_tail_anchor(_parole(frase), 14, {2: 4.0}))

    def test_nan_non_diventa_transizione(self) -> None:
        parole: list[Word] = [
            {"word": "passiamo", "start": float("nan")},
            {"word": "al", "start": 1.0},
            {"word": "blocco", "start": 2.0},
            {"word": "successivo", "start": 2.5},
            {"word": "e", "start": 20.0},
            {"word": "passiamo", "start": 21.0},
            {"word": "al", "start": 21.5},
            {"word": "blocco", "start": 22.0},
            {"word": "successivo", "start": 22.5},
        ]
        transizioni = timeline._collect_transitions(parole, 2.0)
        self.assertTrue(all(math.isfinite(t) for t in transizioni))

    def test_pagina_del_libro_non_ruba_il_numero(self) -> None:
        parole = _parole("come a pagina 3 del libro ora nove la slide")
        self.assertEqual(timeline.detect_flow_from_words(parole), "slide-audio")
        self.assertIn(9, timeline.extract_slide_anchors(parole, 20))

    def test_virgola_dopo_virgoletta_chiude_la_frase(self) -> None:
        q = '"'
        self.assertTrue(timeline._termina_frase("slide." + q + ","))
        parole = _parole("la slide." + q + ", il numero 4 e importante")
        self.assertEqual(timeline._collect_slide_mention_kinds(parole, 20), {})


if __name__ == "__main__":
    unittest.main()
