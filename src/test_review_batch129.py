#!/usr/bin/env python3
"""Batch 129: review di pulizia, codice morto, performance e sicurezza.

Regressioni delle ottimizzazioni e delle chiusure di sicurezza:
- memoizzazione delle normalizzazioni di timeline/transcription (stesso
  risultato, meno ricalcoli: 48k normalizzazioni -> poche migliaia);
- ``whisper_repo`` risolve le taglie note senza importare faster-whisper;
- ``file_hash`` memoizzato per (percorso, byte, mtime) ma sensibile ai cambi;
- riepilogo: escape degli attributi nei link e CSP nella pagina;
- diagnostica: la home dell'utente non finisce nel bundle inviato;
- CI: permessi minimi del token; .gitignore: niente MP4 nel repository.
"""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import cast
from unittest import mock

import config
import diagnostica
import pipeline_cache
import riepilogo
import timeline
import transcription
from chunks import Word

RADICE = Path(__file__).resolve().parent.parent


class TestMemoizzazioneTimeline(unittest.TestCase):
    def test_normalize_memoizzata_e_stesso_risultato(self) -> None:
        timeline._normalize.cache_clear()
        self.assertEqual(timeline._normalize("Città!"), "citta")
        self.assertEqual(timeline._normalize("Città!"), "citta")
        self.assertIsInstance(timeline._normalize("Città!"), str)
        self.assertGreaterEqual(timeline._normalize.cache_info().hits, 1)

    def test_accenti_e_separatori_non_cambiano(self) -> None:
        casi = {
            "però": "pero",
            "perché": "perche",
            "così": "cosi",
            "più": "piu",
            "già": "gia",
            "1.5": "1.5",
            "3-4": "3-4",
        }
        for grezzo, atteso in casi.items():
            with self.subTest(grezzo=grezzo):
                self.assertEqual(timeline._normalize(grezzo), atteso)

    def test_riconoscitori_memoizzati(self) -> None:
        timeline._is_slide_word.cache_clear()
        self.assertTrue(timeline._is_slide_word("slide"))
        self.assertTrue(timeline._is_slide_word("slide"))
        self.assertGreaterEqual(timeline._is_slide_word.cache_info().hits, 1)
        timeline._number_from_word.cache_clear()
        self.assertEqual(timeline._number_from_word("tre"), 3)
        self.assertEqual(timeline._number_from_word("tre"), 3)
        self.assertGreaterEqual(timeline._number_from_word.cache_info().hits, 1)
        self.assertIsNone(timeline._number_from_word("1.5"))


class TestCorrezioneNomi(unittest.TestCase):
    def test_frase_corretta_anche_con_punteggiatura_sul_primo_token(self) -> None:
        words: list[Word] = [
            cast(Word, {"word": "Thomas,", "start": 0.0, "end": 0.5}),
            cast(Word, {"word": "Mur", "start": 0.5, "end": 1.0}),
        ]
        out = transcription.correct_transcript_names(words)
        self.assertEqual([w["word"] for w in out], ["thomas more"])

    def test_norm_word_memoizzata(self) -> None:
        transcription._norm_word.cache_clear()
        self.assertEqual(transcription._norm_word("Città!"), "città")
        transcription._norm_word("Città!")
        self.assertGreaterEqual(transcription._norm_word.cache_info().hits, 1)


class TestWhisperRepoSenzaImport(unittest.TestCase):
    def test_taglie_note_senza_faster_whisper(self) -> None:
        with mock.patch.dict(sys.modules, {"faster_whisper": None, "faster_whisper.utils": None}):
            self.assertEqual(config.whisper_repo("small"), "Systran/faster-whisper-small")
            self.assertEqual(config.whisper_repo("large-v3"), "Systran/faster-whisper-large-v3")
            self.assertEqual(config.whisper_repo("distil-large-v3.5"), "distil-whisper/distil-large-v3.5-ct2")
            self.assertEqual(
                config.whisper_repo("turbo"),
                "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            )

    def test_taglia_sconosciuta_chiede_a_faster_whisper(self) -> None:
        finto = types.ModuleType("faster_whisper")
        utils = types.ModuleType("faster_whisper.utils")
        utils._MODELS = {"nuova-taglia": "Autore/faster-whisper-nuova"}  # type: ignore[attr-defined]
        finto.utils = utils  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"faster_whisper": finto, "faster_whisper.utils": utils}):
            self.assertEqual(config.whisper_repo("nuova-taglia"), "Autore/faster-whisper-nuova")
        with mock.patch.dict(sys.modules, {"faster_whisper": None, "faster_whisper.utils": None}):
            self.assertEqual(
                config.whisper_repo("nuova-taglia"),
                "Systran/faster-whisper-nuova-taglia",
            )


class TestFileHashMemoizzato(unittest.TestCase):
    def test_stesso_file_non_rilegge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.bin"
            p.write_bytes(b"contenuto")
            pipeline_cache._HASH_CACHE.clear()
            h1 = pipeline_cache.file_hash(p)
            self.assertEqual(len(pipeline_cache._HASH_CACHE), 1)
            h2 = pipeline_cache.file_hash(p)
            self.assertEqual(h1, h2)
            self.assertEqual(len(pipeline_cache._HASH_CACHE), 1)

    def test_modifica_stessa_dimensione_con_mtime_nuovo_si_vede(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.bin"
            p.write_bytes(b"aaaaaaaaaa")
            h1 = pipeline_cache.file_hash(p)
            p.write_bytes(b"bbbbbbbbbb")
            st = p.stat()
            os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            self.assertNotEqual(pipeline_cache.file_hash(p), h1)


class TestRiepilogoSicuro(unittest.TestCase):
    def test_nav_escape_anche_le_virgolette(self) -> None:
        nav = riepilogo._nav([('x" onclick="alert(1)', "Testo")])
        self.assertIn("&quot;", nav)
        self.assertNotIn('" onclick="', nav)

    def test_pagina_con_csp_e_senza_script(self) -> None:
        pagina = riepilogo.riepilogo_html({}, nome_video='video "strano".mp4')
        self.assertIn('http-equiv="Content-Security-Policy"', pagina)
        self.assertIn("default-src 'none'", pagina)
        self.assertNotIn("<script", pagina)


class TestDiagnosticaPrivata(unittest.TestCase):
    def test_home_sostituita_con_tilde(self) -> None:
        casa = str(Path.home())
        testo = f"Cartella: {casa}/Desktop/sync-video\nriga ok"
        oscurato = diagnostica._oscura_home(testo)
        self.assertNotIn(casa, oscurato)
        self.assertIn("~/Desktop/sync-video", oscurato)
        self.assertIn("riga ok", oscurato)

    def test_home_case_insensitive(self) -> None:
        self.assertEqual(diagnostica._oscura_home(str(Path.home()).upper()), "~")


class TestIgieneConfigurazione(unittest.TestCase):
    def test_ci_permessi_minimi(self) -> None:
        import yaml

        dati = yaml.safe_load(
            (RADICE / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        self.assertEqual(dati.get("permissions"), {"contents": "read"})
        self.assertEqual(dati["jobs"]["pacchetto"]["permissions"], {"contents": "write"})

    def test_gitignore_ignora_gli_mp4(self) -> None:
        righe = {
            r.strip()
            for r in (RADICE / ".gitignore").read_text(encoding="utf-8").splitlines()
        }
        self.assertIn("*.mp4", righe)


if __name__ == "__main__":
    unittest.main()
