#!/usr/bin/env python3
"""Regression del Batch 46 (revisione delle revisioni, guid repair e artifact).

Difetti verificati: modelli .en/distil non normalizzati, conteggio che vince
su "passiamo alla 3 e le 13 pagine", autojunk che distrugge il confronto dei
paragrafi lunghi, groppo finestra guidata che perde il limite inferiore,
beam accurato assente dalla chiave A/B, zone cieche fallite cached come riuscite,
riepilogo con la data del video vecchio, timeline finale non aggiornata dopo
skip-slides/riparazione, modelli spostati fuori .cache non puliti, --frozen-report
che muore senza packaging, launcher con 9009, CI senza check hardware.

Esegui con: python -m unittest discover -s src -p 'test_review_batch46.py' -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cache_maintenance
import config
import main
import pipeline_cache
import pipeline_flow
import pipeline_trascrizione
import pipeline_zone
import timeline
import updates
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class TestConfigEGrammar(unittest.TestCase):
    def test_modelli_en_e_distil_normalizzati(self) -> None:
        for nome, atteso in (
            ("SMALL.EN", "small.en"),
            ("DISTIL-LARGE-V3", "distil-large-v3"),
        ):
            with self.subTest(nome=nome):
                self.assertEqual(config.parse_args(["--whisper-model", nome]).whisper_model, atteso)
        self.assertEqual(config._normalizza_whisper_model("Systran/MyRepo"), "Systran/MyRepo")

    def test_conteggio_non_vince_sulla_pagina(self) -> None:
        parole: list[Word] = [
            {"word": "passiamo", "start": 0.0},
            {"word": "alla", "start": 0.2},
            {"word": "3", "start": 0.4},
            {"word": "e", "start": 0.6},
            {"word": "le", "start": 0.8},
            {"word": "13", "start": 1.0},
            {"word": "pagine", "start": 1.2},
        ]
        refs = timeline._collect_page_mentions(parole, 20)
        self.assertIn(3, refs)
        self.assertNotIn(13, refs)

    def test_autojunk_disattivato(self) -> None:
        # Testo ripetitivo (>200 caratteri): con autojunk=True il ratio crolla
        # e la frase NUOVA letta dall'OCR verrebbe scartata insieme ai typo.
        import ocr

        nativo = "dato valore e nota " * 16
        ocr_testo = nativo.replace("valore", "valure") + " ATTENZIONE: la scadenza e' il 15 maggio 2026."
        unito = ocr._merge_testo_simile(nativo, ocr_testo)
        self.assertIn("scadenza", unito)
        self.assertIn("dato valore e nota", unito)


class TestSemanticaEAb(unittest.TestCase):
    def test_riparazione_frame_rispetta_il_limite_inferiore(self) -> None:
        # Controllo AST, non stringa letterale: una riscrittura equivalente
        # (virgolette diverse, helper estratto) non deve far fallire il test.
        import ast

        albero = ast.parse((ROOT / "src" / "semantic_sync.py").read_text(encoding="utf-8"))
        trovato = False
        for nodo in ast.walk(albero):
            if not isinstance(nodo, ast.Assign):
                continue
            if not any(isinstance(t, ast.Name) and t.id == "lo" for t in nodo.targets):
                continue
            valore = nodo.value
            if not isinstance(valore, ast.Call) or not isinstance(valore.func, ast.Name):
                continue
            sorgente = ast.unparse(valore)
            if "max(" in sorgente and "min_segment_seconds" in sorgente and "wlo" in sorgente:
                trovato = True
        self.assertTrue(trovato)

    def test_chiave_ab_include_beam_accurato(self) -> None:
        base = {
            "semantic_model": "e5", "semantic_window": 4.0, "semantic_min_duration": 3.0,
            "semantic_temperature": 0.15, "no_cache": False,
        }
        a = SimpleNamespace(**base)
        con_chiave = main._beam_ab_cache_key("slide", "a" * 32, a)
        with mock.patch.object(pipeline_trascrizione, "DEFAULT_WHISPER_BEAM_ACCURATE", 9):
            self.assertNotEqual(main._beam_ab_cache_key("slide", "a" * 32, a), con_chiave)

    def test_zone_fallite_non_segnate_come_tentate(self) -> None:
        # Una zona ritrascritta che FALLISCE (0 parole) deve poter essere
        # riprovata: se venisse segnata in `tried`, un retry non la toccherebbe.
        args = SimpleNamespace(whisper_model="small", lang="ita")
        parole: list[Word] = [{"word": "ciao", "start": 1.0}]
        with (
            mock.patch.object(pipeline_zone, "retranscribe_zone", return_value=[]),
            mock.patch.object(pipeline_zone, "_write_raw_transcript"),
        ):
            fallita = main._recover_anchor_zones(
                list(parole), {2: 5.0, 4: 20.0}, 5, 100.0, Path("audio.mp3"), args, "slide-audio"
            )
        self.assertEqual(fallita.tried, [])

        nuove: list[Word] = [{"word": "ciao", "start": 6.0}]
        with (
            mock.patch.object(pipeline_zone, "retranscribe_zone", return_value=nuove),
            mock.patch.object(pipeline_zone, "_write_raw_transcript"),
        ):
            riuscita = main._recover_anchor_zones(
                list(parole), {2: 5.0, 4: 20.0}, 5, 100.0, Path("audio.mp3"), args, "slide-audio"
            )
        self.assertEqual(len(riuscita.tried), 1)
        self.assertIn(pipeline_flow._zone_hash(list(parole), 5.0, 42.5), riuscita.tried)


class TestArtifactEReport(unittest.TestCase):
    def test_riepilogo_usa_la_data_corrente(self) -> None:
        # Un video vecchio sul disco non deve dare la data al riepilogo di oggi.
        import riepilogo

        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            video.write_bytes(b"video")
            old = 0.0
            os.utime(video, (old, old))
            report: dict[str, object] = {
                "segments": [{"slide": 1, "start": 0.0, "end": 10.0}]
            }
            testo = riepilogo.riepilogo_html(
                report,
                str(video),
                data=time.strftime("%d/%m/%Y"),
            )
        self.assertIn(time.strftime("%d/%m/%Y"), testo)

    def test_timeline_finale_usa_la_sequenza_mostrata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pipeline_cache.save_final_timeline(
                {}, 30.0, base,
                sequence=[(2, 0.0), (2, 10.0), (4, 20.0)],
            )
            dati = (base / "timeline_finale.json").read_text(encoding="utf-8")
            self.assertIn('"slide": 2', dati)
            self.assertIn('"slide": 4', dati)
            self.assertEqual(dati.count('"slide"'), 3)

    def test_clean_cache_include_i_modelli_spostati(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            esterno = base / "modelli"
            modello = esterno / "embedding_model"
            modello.mkdir(parents=True)
            (modello / "peso.bin").write_bytes(b"x" * 100)
            (esterno / "appunti.txt").write_text("utente", encoding="utf-8")
            esito = cache_maintenance.clean_cache(
                cache, include_models=True, active_keys=set(), extra_model_dirs=[esterno]
            )
            self.assertGreater(esito["model_bytes"], 0)
            self.assertFalse((modello / "peso.bin").exists())
            # La cartella GENERICA puo' contenere file dell'utente: va tenuta.
            self.assertTrue((esterno / "appunti.txt").exists())

    def test_frozen_report_senza_packaging(self) -> None:
        with (
            mock.patch.object(updates, "diagnose_frozen_packages", side_effect=ImportError("packaging")),
            mock.patch.object(updates.log, "warning") as warn,
        ):
            updates.run_frozen_report()
        self.assertTrue(any("non disponibile" in str(c) for c in warn.call_args_list))


class TestScriptECI(unittest.TestCase):
    def test_launcher_usano_codice_1(self) -> None:
        for percorso in (ROOT / "genera_video.bat", ROOT / "strumenti" / "prova.bat"):
            with self.subTest(nome=percorso.name):
                testo = percorso.read_text(encoding="utf-8")
                self.assertNotIn("exit /b 9009", testo)

    def test_pulisci_non_usa_call_dinamico(self) -> None:
        # La sonda unica scrive "cache|spazio" su un file temporaneo e lo
        # rilegge con for /f: niente call dinamici, che nasconderebbero i salti.
        testo = (ROOT / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")
        self.assertNotIn("call !PY_CMD!", testo)
        self.assertIn('for /f "usebackq tokens=1,2 delims=|"', testo)
        self.assertIn('set "CACHE_REALE=%%A"', testo)
        # Con --forza la sonda non calcola lo spazio (non serve a nessuna domanda).
        self.assertIn('"!FORZA!"', testo)

    def test_ci_esegue_diagnostica_hardware(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python src/_debug_hardware.py", testo)

    def test_debug_hardware_senza_ffprobe(self) -> None:
        # La CI ha solo il binario statico di imageio-ffmpeg (senza ffprobe):
        # il controllo 4 deve usare `ffmpeg -i` come ripiego.
        import _debug_hardware as dh

        self.assertTrue(callable(getattr(dh, "_probe_video", None)))
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "v.mp4"
            video.write_bytes(b"video")
            info = dh._probe_video(video)
            self.assertNotIn("Traceback", info)


if __name__ == "__main__":
    unittest.main()
