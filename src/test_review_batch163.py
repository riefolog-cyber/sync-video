#!/usr/bin/env python3
"""Batch 163: sottotitoli WebVTT accanto all'SRT e `--riepilogo-json`.

Verifica:
- `sottotitoli.vtt_da_parole` scrive l'intestazione WEBVTT, gli stessi cue
  dell'SRT (stesso testo, stesso a-capo) e i millisecondi col punto;
- `--solo-accessori` riscrive anche `<video>.vtt`, e `.gitignore`/`pulisci.bat`
  conoscono i nuovi file;
- `riepilogo.riepilogo_json` espone stato, verdetto, numeri, segmenti, voci da
  guardare (senza HTML), verifica del video, tempi e il confronto con la run
  precedente; `rigenera_json` scrive
  `riepilogo.json` e torna 0 (1 senza report);
- `--riepilogo-json` e' un flag che esce subito, esclusivo come gli altri, e
  `main(["--riepilogo-json", ...])` esce 0 scrivendo il file.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

import config
import main
import riepilogo
import sottotitoli

ROOT = Path(__file__).resolve().parent.parent
PAROLE = [
    {"word": " Ciao", "start": 0.0, "end": 0.5},
    {"word": " mondo", "start": 0.6, "end": 1.0},
]


def _report(**extra: object) -> dict[str, object]:
    report: dict[str, object] = {
        "schema_report": 1,
        "versione": "9.9.9",
        "segments": [
            {"slide": 1, "start": 0.0, "end": 10.0, "duration": 10.0, "verdict": "ok"},
            {"slide": 2, "start": 10.0, "end": 25.0, "duration": 15.0},
        ],
        "anchors": {
            "transitions": 1,
            "anchored": 0,
            "unanchored_slides": [2],
            "mentions_off": [],
        },
        "notes": {"tempi": {"ocr": 8.0, "trascrizione": 207.5}},
        "frame_check": {"checked": 2, "coherent": 2, "mismatches": []},
        "correzioni_nomi": ["mark chiusa -> Marcuse"],
    }
    report.update(extra)
    return report


class TestWebVtt(unittest.TestCase):
    def test_intestazione_e_tempi_col_punto(self) -> None:
        vtt = sottotitoli.vtt_da_parole(PAROLE)
        self.assertTrue(vtt.startswith("WEBVTT\n\n"))
        self.assertIn("00:00:00.000 --> 00:00:01.000", vtt)
        self.assertNotIn(",", vtt.split("WEBVTT", 1)[1])
        self.assertEqual(sottotitoli.vtt_da_parole([]), "")

    def test_stessi_cue_dell_srt(self) -> None:
        srt = sottotitoli.srt_da_parole(PAROLE)
        vtt = sottotitoli.vtt_da_parole(PAROLE)
        corpo_srt = srt.replace(",", ".")
        corpo_vtt = vtt[len("WEBVTT\n\n") :]
        self.assertEqual(corpo_vtt, corpo_srt)

    def test_tempo_vtt(self) -> None:
        self.assertEqual(sottotitoli._tempo_vtt(3725.5), "01:02:05.500")


class TestFileAccantoAlVideo(unittest.TestCase):
    def _cache(self, base: Path) -> Path:
        cache = base / "cache"
        cache.mkdir()
        (cache / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
        (cache / "transcript_prova.json").write_text(
            json.dumps({"words_raw": PAROLE}), encoding="utf-8"
        )
        from PIL import Image

        slide = base / "s1.png"
        Image.new("RGB", (160, 90), (10, 20, 30)).save(slide)
        (cache / "slides_prova_300_ita.json").write_text(
            json.dumps({"slide_files": [str(slide)], "slide_texts": ["Apertura"]}),
            encoding="utf-8",
        )
        return cache

    def test_solo_accessori_scrive_anche_il_vtt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = self._cache(base)
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            with self.assertLogs("slide2video", level="INFO"):
                codice = main._rigenera_accessori(video, cache_dir=cache)
            self.assertEqual(codice, 0)
            vtt = base / "video_finale.vtt"
            self.assertTrue(vtt.is_file())
            self.assertTrue(vtt.read_text(encoding="utf-8").startswith("WEBVTT"))
            self.assertIn("Ciao mondo", vtt.read_text(encoding="utf-8"))

    def test_gitignore_e_pulisci_conoscono_i_nuovi_file(self) -> None:
        righe = {
            r.strip()
            for r in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        }
        self.assertIn("*.vtt", righe)
        self.assertIn("riepilogo.json", righe)
        pulisci = (ROOT / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")
        self.assertIn('"video_finale.vtt"', pulisci)
        self.assertIn('"riepilogo.json"', pulisci)


class TestRiepilogoJson(unittest.TestCase):
    def _json(self, **extra: object) -> dict[str, Any]:
        return cast("dict[str, Any]", riepilogo.riepilogo_json(_report(**extra)))

    def test_campi_principali(self) -> None:
        dati = self._json()
        self.assertEqual(dati["schema"], riepilogo.SCHEMA_JSON)
        self.assertEqual(dati["stato"], "video_pronto")
        self.assertEqual(dati["versione"], "9.9.9")
        self.assertEqual(dati["pagine"], 2)
        self.assertAlmostEqual(dati["parlato_sec"], 25.0)
        self.assertIsInstance(dati["verdetto"], str)
        self.assertTrue(dati["verdetto"])
        self.assertEqual(len(dati["segmenti"]), 2)
        primo = dati["segmenti"][0]
        self.assertEqual(primo["slide"], 1)
        self.assertAlmostEqual(primo["durata_sec"], 10.0)
        self.assertEqual(primo["verdetto"], "ok")
        self.assertEqual(dati["ancore"]["senza_annuncio"], [2])
        self.assertEqual(dati["tempi"]["ocr"], 8.0)
        self.assertEqual(dati["verifica_video"]["controllati"], 2)
        self.assertEqual(dati["correzioni_nomi"], ["mark chiusa -> Marcuse"])

    def test_suggerimenti_senza_html(self) -> None:
        dati = self._json()
        self.assertTrue(dati["da_guardare"])
        for voce in dati["da_guardare"]:
            self.assertNotIn("<", voce["voce"] + voce["suggerimento"])

    def test_confronto_precedente_dallo_snapshot(self) -> None:
        # Lo stesso dato della pagina, per chi controlla molte lezioni da uno
        # script: senza `cache_dir` la chiave e' una stringa vuota.
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "sync_report_precedente.json").write_text(
                json.dumps(
                    {"segments": [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 22.0}]}
                ),
                encoding="utf-8",
            )
            con_cache = riepilogo.riepilogo_json(_report(), cache_dir=cache)
        self.assertIn("1 confine/i spostato/i (max 12.0s)", str(con_cache["confronto_precedente"]))
        self.assertEqual(riepilogo.riepilogo_json(_report())["confronto_precedente"], "")

    def test_stati(self) -> None:
        self.assertEqual(
            riepilogo.riepilogo_json(_report(), dry_run=True)["stato"], "dry_run"
        )
        self.assertEqual(
            riepilogo.riepilogo_json(_report(), video_presente=False)["stato"],
            "video_assente",
        )
        interrotto = riepilogo.riepilogo_json(
            _report(motivo_interruzione="trascrizione_troncata")
        )
        self.assertEqual(interrotto["stato"], "interrotta")
        self.assertEqual(interrotto["motivo"], "trascrizione_troncata")

    def test_rigenera_json_scrive_il_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            (cache / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            with self.assertLogs("slide2video", level="INFO"):
                codice = riepilogo.rigenera_json(cache, video)
            self.assertEqual(codice, 0)
            dati = json.loads((base / "riepilogo.json").read_text(encoding="utf-8"))
            self.assertEqual(dati["schema"], riepilogo.SCHEMA_JSON)
            self.assertEqual(dati["stato"], "video_pronto")

    def test_rigenera_json_senza_report_esce_uno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertLogs("slide2video", level="ERROR"):
            codice = riepilogo.rigenera_json(Path(tmp), Path(tmp) / "video.mp4")
        self.assertEqual(codice, 1)


class TestCliRiepilogoJson(unittest.TestCase):
    def test_flag_e_help(self) -> None:
        self.assertTrue(config.parse_args(["--riepilogo-json"]).riepilogo_json)
        self.assertIn("--riepilogo-json", config.build_parser().format_help())
        self.assertTrue(main._comando_senza_effetti(["--riepilogo-json"]))

    def test_esclusivo_degli_altri_comandi(self) -> None:
        for coppia in (
            ["--riepilogo-json", "--solo-riepilogo"],
            ["--riepilogo-json", "--solo-accessori"],
        ):
            with self.subTest(coppia=coppia), self.assertRaises(SystemExit) as ctx:
                config.parse_args(coppia)
            self.assertEqual(ctx.exception.code, 2)

    def test_main_esce_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            (cache / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            vecchia = main.CACHE_DIR
            main.CACHE_DIR = cache
            try:
                with (
                    mock.patch.object(main.pipeline_progress, "run_completata"),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    main.main(["--riepilogo-json", "--output", str(video)])
            finally:
                main.CACHE_DIR = vecchia
            self.assertEqual(ctx.exception.code, 0)
            self.assertTrue((base / "riepilogo.json").is_file())


if __name__ == "__main__":
    unittest.main()
