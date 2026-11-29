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

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cache_maintenance
import config
import main
import pipeline_cache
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
        sorgente = (ROOT / "src" / "ocr.py").read_text(encoding="utf-8")
        self.assertIn("autojunk=False", sorgente)


class TestSemanticaEAb(unittest.TestCase):
    def test_riparazione_frame_rispetta_il_limite_inferiore(self) -> None:
        sorgente = (ROOT / "src" / "semantic_sync.py").read_text(encoding="utf-8")
        blocco = sorgente.split("wlo, whi = window", 1)[1]
        self.assertIn("lo = max(float(out[i - 1][\"start\"]) + min_segment_seconds, float(wlo))", blocco)

    def test_chiave_ab_include_beam_accurato(self) -> None:
        base = dict(
            semantic_model="e5", semantic_window=4.0, semantic_min_duration=3.0,
            semantic_temperature=0.15, no_cache=False,
        )
        a = SimpleNamespace(**base)
        con_chiave = main._beam_ab_cache_key("slide", "a" * 32, a)
        with mock.patch.object(main, "DEFAULT_WHISPER_BEAM_ACCURATE", 9):
            self.assertNotEqual(main._beam_ab_cache_key("slide", "a" * 32, a), con_chiave)

    def test_zone_fallite_non_segnate_come_tentate(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("fallimento transiente: NON segnare la zona come tentata", sorgente)
        self.assertIn("impronte.append(impronte_per_zona[(lo, hi)])", sorgente)


class TestArtifactEReport(unittest.TestCase):
    def test_riepilogo_usa_la_data_corrente(self) -> None:
        sorgente = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(sorgente.count('data=time.strftime("%d/%m/%Y")'), 3)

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
            esterno.mkdir()
            (esterno / "peso.bin").write_bytes(b"x" * 100)
            esito = cache_maintenance.clean_cache(
                cache, include_models=True, active_keys=set(), extra_model_dirs=[esterno]
            )
            self.assertGreater(esito["model_bytes"], 0)
            self.assertFalse((esterno / "peso.bin").exists())

    def test_frozen_report_senza_packaging(self) -> None:
        with (
            mock.patch.object(updates, "diagnose_frozen_packages", side_effect=ImportError("packaging")),
            mock.patch.object(updates.log, "warning") as warn,
        ):
            updates.run_frozen_report()
        self.assertTrue(any("non disponibile" in str(c) for c in warn.call_args_list))


class TestScriptECI(unittest.TestCase):
    def test_launcher_usano_codice_1(self) -> None:
        for nome in ("genera_video.bat", "prova.bat"):
            with self.subTest(nome=nome):
                testo = (ROOT / nome).read_text(encoding="utf-8")
                self.assertNotIn("exit /b 9009", testo)

    def test_pulisci_non_usa_call_dinamico(self) -> None:
        testo = (ROOT / "pulisci.bat").read_text(encoding="utf-8")
        self.assertNotIn("call !PY_CMD!", testo)
        self.assertIn("set /p \"CACHE_REALE=\"", testo)

    def test_ci_esegue_diagnostica_hardware(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python src/_debug_hardware.py", testo)

    def test_docs_non_giustifica_i_guard_inprocess(self) -> None:
        testo = (ROOT / "docs" / "PIANO_OTTIMIZZAZIONI.md").read_text(encoding="utf-8")
        self.assertIn("resi comportamentali nel batch 46", testo)


if __name__ == "__main__":
    unittest.main()
