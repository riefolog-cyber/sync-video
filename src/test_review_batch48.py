#!/usr/bin/env python3
"""Regression del Batch 48 (review della review).

Difetti verificati: abort post-render che svuotava il report corrente (regressione
del batch 47), timeline stale con slide ripetute, --review con campi sporchi,
coda senza parlato segnalata come dubbio anche con tutte le ancore, marcatore
`da_run_precedente` senza lettori, ancore fantasma oltre il confine di frase,
conteggi riutilizzati come annunci, flow ingannato da "pagina N", recap con
marcatore fra slide e numero, P1 con verbo lontano, richiami citati come
transizione finale, ancore incompatibili con la durata minima, MoviePy con slide
di size diverse, slide uniforme certificata senza confronto colore, titoli brevi
duplicati dall'OCR, OCR_LANG non normalizzato, modelli esterni non rimossi,
VIDEO_BUFFER_SEC negativo, percorsi `~` non espansi, compute type non validato,
default documentati auto-certificati, launcher ancora con 9009, PAUSE_IT.

Esegui con: python -m unittest discover -s src -p 'test_review_batch48.py' -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cache_maintenance
import config
import main
import pipeline_cache
import pipeline_review
import riepilogo
import semantic_sync
import timeline
import video
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent


def _parole(frase: str, passo: float = 0.5) -> list[Word]:
    return [
        {"word": w, "start": i * passo}
        for i, w in enumerate(frase.split())
    ]


class TestOrchestrazione(unittest.TestCase):
    def test_abort_post_rendering_conserva_il_report_corrente(self) -> None:
        # Il default `_abort` deve capire che la run ha già scritto il report:
        # il vecchio default False cancellava segmenti e frame_check appena
        # prodotti (regressione introdotta dal batch 47).
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            rapporto = cache / "sync_report.json"
            rapporto.write_text(
                json.dumps(
                    {
                        "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
                        "frame_check": {"checked": 1},
                        "repairs": [{"slide": 2}],
                    }
                ),
                encoding="utf-8",
            )
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(main._STATO_RUN, "report_generato", True, create=True),
                # Anche l'output va isolato: l'abort scrive la pagina leggibile
                # accanto all'output di un ALTRO test, ricreandone la cartella.
                mock.patch.object(main._STATO_RUN, "output_path", None, create=True),
                self.assertRaises(SystemExit),
            ):
                main._abort(
                    "verifica frame fallita",
                    timeline_valida=True,
                    motivo="verifica_frame_fallita",
                    senza_video=False,
                )
            dati = json.loads(rapporto.read_text(encoding="utf-8"))
        for chiave in ("segments", "frame_check", "repairs"):
            self.assertIn(chiave, dati)
        self.assertNotIn("da_run_precedente", dati)

    def test_abort_prima_del_rendering_svuota_il_report_vecchio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            rapporto = cache / "sync_report.json"
            rapporto.write_text(
                json.dumps({"segments": [{"slide": 1}], "sorgenti": {"pdf": "vecchio.pdf"}}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(main._STATO_RUN, "report_generato", False, create=True),
                self.assertRaises(SystemExit),
            ):
                main._abort("gate fallito")
            dati = json.loads(rapporto.read_text(encoding="utf-8"))
        self.assertNotIn("segments", dati)
        self.assertNotIn("sorgenti", dati)
        self.assertTrue(dati["da_run_precedente"])

    def test_abort_con_report_corrotto_scrive_il_motivo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            rapporto = cache / "sync_report.json"
            rapporto.write_text("{ JSON corrotto", encoding="utf-8")
            # L'abort aggiorna anche la pagina leggibile accanto all'output
            # dell'ULTIMA run (stato di processo): senza isolarlo finiva in una
            # cartella temporanea gia' cancellata, ricreandola.
            with mock.patch.object(main, "CACHE_DIR", cache), mock.patch.object(
                main._STATO_RUN, "output_path", None, create=True
            ):
                main._invalida_artefatti_run("sync fallita", motivo="json_corrotto")
            dati = json.loads(rapporto.read_text(encoding="utf-8"))
        self.assertEqual(dati["motivo_interruzione"], "json_corrotto")
        self.assertTrue(dati["senza_video"])

    def test_timeline_con_slide_ripetute_registra_la_sequenza_mostrata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_cache.save_final_timeline(
                {},
                20.0,
                cache_dir=cache,
                sequence=[(1, 0.0), (1, 10.0), (2, 12.0)],
            )
            voci = json.loads((cache / "timeline_finale.json").read_text(encoding="utf-8"))
        self.assertEqual([v["slide"] for v in voci], [1, 1, 2])
        self.assertEqual([v["start"] for v in voci], [0.0, 10.0, 12.0])

    def test_review_report_con_campi_sporchi_non_solleva(self) -> None:
        for sporco in (5, 1.5, "abc", True):
            with self.subTest(sporco=sporco), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                (cache / "sync_report.json").write_text(
                    json.dumps({"segments": sporco}), encoding="utf-8"
                )
                self.assertEqual(
                    pipeline_review._review_boundary_doubts(cache / "v.mp4", cache_dir=cache),
                    1,
                )
                (cache / "sync_report.json").write_text(
                    json.dumps(
                        {
                            "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
                            "anchors": {"mentions_off": sporco},
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertIsInstance(
                    pipeline_review._review_boundary_doubts(cache / "v.mp4", cache_dir=cache),
                    int,
                )

    def test_coda_con_tutte_le_ancore_non_e_un_dubbio(self) -> None:
        report: dict[str, object] = {
            "segments": [
                {"slide": 1, "start": 0.0, "end": 10.0},
                {"slide": 2, "start": 10.0, "end": 20.0},
            ],
            "anchors": {
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [],
            },
            "coda_senza_parole": 120.0,
        }
        testo = riepilogo.riepilogo_html(report, "video.mp4")
        self.assertNotIn("non sono verificabili", testo)

    def test_riepilogo_legge_il_marcatore_da_run_precedente(self) -> None:
        testo = riepilogo.riepilogo_html(
            {"da_run_precedente": True, "motivo_interruzione": "gate"}, "video.mp4"
        )
        self.assertIn("run precedente", testo)


class TestAncore(unittest.TestCase):
    def test_numero_prima_di_slide_non_attraversa_la_frase(self) -> None:
        parole = _parole("il documento ha 5 . passiamo alla slide 2")
        refs = timeline._collect_slide_mention_kinds(parole, 20)
        self.assertNotIn(5, refs)
        self.assertIn(2, refs)

    def test_numero_dopo_slide_non_attraversa_la_frase(self) -> None:
        parole = _parole("slide . e adesso parliamo del numero 4")
        self.assertEqual(timeline._collect_slide_mention_kinds(parole, 20), {})

    def test_conteggio_slide_non_riusato_come_annuncio(self) -> None:
        parole = _parole("le 13 slide del documento il capitolo 4 è importante")
        refs = timeline._collect_slide_mention_kinds(parole, 20)
        self.assertNotIn(4, refs)
        self.assertEqual(timeline.extract_slide_anchors(parole, 20, "slide-audio"), {})

    def test_flow_non_confonde_pagina_di_libro_con_slide(self) -> None:
        parole = _parole("a pagina 3 del libro e poi la slide . passiamo al blocco successivo")
        self.assertEqual(timeline.detect_flow_from_words(parole, 2.0), "audio-slide")

    def test_recap_con_marcatore_fra_slide_e_numero(self) -> None:
        parole = _parole("la slide, concludiamo con la 14")
        self.assertEqual(timeline._collect_slide_mention_kinds(parole, 20), {})

    def test_pagina_con_verbo_lontano_resta_una_transizione(self) -> None:
        parole = _parole("passiamo alla pagina come potete vedere qui la numero tre")
        self.assertIn(3, timeline._collect_page_mentions(parole, 10))

    def test_citazione_del_libro_non_e_l_ultima_transizione(self) -> None:
        parole = _parole(
            "passiamo alla slide 2 . come dice il libro nella slide 15 a fine pagina", 1.0
        )
        self.assertEqual(timeline.out_of_range_tail_anchor(parole, 14, {2: 4.0}), {})

    def test_ancore_incompatibili_con_durata_minima_sono_segnalate(self) -> None:
        # Non si puo' sciogliere il vincolo in silenzio: la diagnosi deve dire
        # perche' la DP non rispetta le ancore.
        blocks = [{"time": b * 4.0, "text": f"b{b}"} for b in range(10)]
        with self.assertLogs(level="WARNING") as catturati:
            semantic_sync.build_candidates(10, 5, 2, blocks, {2: 16.0, 5: 24.0})
        self.assertTrue(any("incompatibili" in m for m in catturati.output))


class TestVideoECache(unittest.TestCase):
    def test_slide_miste_hanno_lo_stesso_canvas(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            a, b = base / "a.png", base / "b.png"
            Image.new("RGB", (120, 60), (255, 0, 0)).save(a)
            Image.new("RGB", (60, 120), (0, 0, 255)).save(b)
            array_a = video._resize_for_video(str(a), *video.DEFAULT_VIDEO_RES)
            array_b = video._resize_for_video(str(b), *video.DEFAULT_VIDEO_RES)
            w, h = video._canvas_size(
                [(array_a.shape[1], array_a.shape[0]), (array_b.shape[1], array_b.shape[0])]
            )
            forma_a = video._letterbox(Image.fromarray(array_a), w, h).size
            forma_b = video._letterbox(Image.fromarray(array_b), w, h).size
        self.assertEqual(forma_a, forma_b)

    def test_clean_cache_rimuove_la_cartella_modello_esterna(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            esterna = base / "embedding_model"
            esterna.mkdir()
            (esterna / "peso.bin").write_bytes(b"x" * 100)
            (esterna / "appunti.txt").write_text("utente", encoding="utf-8")
            esito = cache_maintenance.clean_cache(
                cache, include_models=True, active_keys=set(), extra_model_dirs=[esterna]
            )
            self.assertFalse(esterna.exists())
            self.assertGreater(esito["model_bytes"], 0)


class TestConfigEScript(unittest.TestCase):
    def test_titolo_breve_non_duplicato_dall_ocr(self) -> None:
        import ocr

        self.assertEqual(ocr._merge_testo_simile("Domande?", "DOMANDE?"), "Domande?")

    def test_ocr_lang_normalizzato(self) -> None:
        self.assertEqual(config._normalizza_ocr_lang("ITA + eng"), "ita+eng")
        self.assertEqual(
            config.parse_args(["--lang", "ITA+ENG"]).lang, "ita+eng"
        )

    def test_buffer_negativo_non_distrugge_l_audio(self) -> None:
        with mock.patch.dict(os.environ, {"VIDEO_BUFFER_SEC": "-10"}):
            self.assertEqual(config._env_float_non_negativo("VIDEO_BUFFER_SEC", 3.0), 0.0)

    def test_tilde_nelle_opzioni_di_percorso(self) -> None:
        args = config.parse_args(["--pdf", "~/pres.pdf", "--output", "~/out.mp4"])
        self.assertEqual(args.pdf_path, Path.home() / "pres.pdf")
        self.assertEqual(args.output_video, Path.home() / "out.mp4")

    def test_compute_type_invalido_respinto(self) -> None:
        with self.assertRaises(SystemExit):
            config.parse_args(["--whisper-compute-type", "int88"])
        with mock.patch.dict(os.environ, {"WHISPER_COMPUTE_TYPE": "int88"}):
            self.assertEqual(config._normalizza_compute_type("int88"), "int8")

    def test_launcher_non_usano_9009(self) -> None:
        for nome in ("aggiornamenti.bat", "crea_venv.bat", "pulisci.bat"):
            testo = (ROOT / "strumenti" / nome).read_text(encoding="utf-8")
            self.assertNotIn("9009", testo)

    def test_pulisci_inizializza_pause_prima_della_sonda(self) -> None:
        testo = (ROOT / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")
        self.assertLess(testo.index('set "PAUSE_IT=1"'), testo.index('call "%STRUMENTI%_python.bat"'))


if __name__ == "__main__":
    unittest.main()
