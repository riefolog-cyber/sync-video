#!/usr/bin/env python3
"""Regression del Batch 41 (revisione delle revisioni, OCR/cache e strumenti).

Difetti verificati: analysis_sync che chiamava 'dry-run' un gate interrotto,
backfill di 'pagina' dopo aver cotto le didascalie delle anteprime, ancore
fantasma nelle liste coordinate e dopo la punteggiatura, cache PNG con DPI
sbagliato, PDF degradato riusato per sempre, logo minuscolo che disattiva
l'OCR, device non valido del .env che uccide --version, Whisper annunciato su
ARM, A/B con ts infinito, pip check troncato, materiali in KO per un file
illeggibile, verdict encoder falso, ore non parseate in riga_baseline, soglie
A/B fuori range, nightly con E2E saltato in silenzio.

Esegui con: python -m unittest discover -s src -p 'test_review_batch41.py' -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pipeline_review
import riepilogo
import timeline
import updates
import verifica_pc
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import check_fastembed_upgrade as ab  # noqa: E402
import riga_baseline as rb  # noqa: E402


class TestRegressioniBatch40(unittest.TestCase):
    def test_analysis_sync_dice_interrotto_non_dry_run(self) -> None:
        sorgente = (SCRIPTS / "analysis_sync.py").read_text(encoding="utf-8")
        blocco = sorgente.split("motivo = str(report.get(", 1)[1]
        self.assertLess(blocco.index("if motivo:"), blocco.index("elif report.get(\"anteprima\")"))

    def test_backfill_prima_delle_anteprime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            report = {
                "segments": [{"slide": 7, "start": 0.0, "end": 60.0}],
                "anchors": {"mentions_off": [{"slide": 7, "mention": 10.0, "declared": 60.0}]},
            }
            (base / "sync_report.json").write_text(json.dumps(report), encoding="utf-8")
            (base / "transcript_cache.json").write_text(
                json.dumps({"words_raw": [{"word": "pagina", "start": 10.0}]}), encoding="utf-8"
            )
            visti: list[list[dict[str, object]]] = []

            def cattura(video: object, items: Any, review_dir: object) -> None:
                visti.append([dict(i) for i in items])

            with mock.patch.object(pipeline_review, "_write_boundary_previews", side_effect=cattura):
                pipeline_review._review_boundary_doubts(base / "assente.mp4", cache_dir=base)
        self.assertTrue(visti)
        self.assertTrue(all(i.get("parola") == "pagina" for v in visti for i in v))

    @staticmethod
    def _parole(voci: list[tuple[str, float]]) -> list[Word]:
        return [{"word": w, "start": t} for w, t in voci]

    def test_lista_coordinata_non_crea_ancora_fantasma(self) -> None:
        parole = self._parole(
            [
                ("slide", 1.0), ("due", 2.0), ("e", 3.0), ("tre", 4.0), (",", 5.0),
                ("passiamo", 6.0), ("alla", 7.0), ("slide", 8.0), ("quattro", 9.0),
            ]
        )
        self.assertNotIn(3, timeline.extract_slide_anchors(parole, 5))

    def test_punteggiatura_non_fa_perdere_la_menzione(self) -> None:
        parole = self._parole(
            [
                ("slide", 1.0), ("due", 2.0), (".", 3.0), ("tre", 4.0), ("slide", 5.0),
                ("passiamo", 6.0), ("alla", 7.0), ("slide", 8.0), ("quattro", 9.0),
            ]
        )
        self.assertIn(3, timeline.extract_slide_anchors(parole, 5))

    def test_conteggio_non_entra_nella_catena_classica(self) -> None:
        parole = self._parole(
            [
                ("passiamo", 100.0), ("alla", 100.2), ("slide", 100.4), ("due", 100.6),
                ("e", 150.0), ("le", 150.2), ("tre", 150.3), ("slide", 150.4),
                ("passiamo", 200.0), ("alla", 200.2), ("slide", 200.4), ("cinque", 200.6),
            ]
        )
        kinds = timeline._collect_slide_mention_kinds(parole, 6)
        self.assertNotIn(3, timeline._first_transition_per_slide(dict(kinds)))


class TestOcrEConfig(unittest.TestCase):
    def test_render_page_scrive_il_dpi_richiesto(self) -> None:
        import ocr

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "slide_000.png"
            with mock.patch.object(ocr, "fitz") as fitz:
                pagina = mock.Mock()
                pagina.rect.width = 100
                pagina.rect.height = 100
                pix = mock.Mock()
                fitz.open.return_value.__enter__ = mock.Mock(return_value=fitz.open.return_value)
                fitz.open.return_value.__exit__ = mock.Mock(return_value=False)
                fitz.open.return_value.load_page.return_value = pagina
                pagina.get_pixmap.return_value = pix
                ocr._render_page(("deck.pdf", 0, str(out), 72))
            self.assertEqual(Path(str(out) + ".dpi").read_text(encoding="ascii"), "72")

    def test_fallback_degradato_riconverte_se_arriva_un_converter(self) -> None:
        sorgente = (ROOT / "src" / "ocr.py").read_text(encoding="utf-8")
        self.assertIn("degradato = \"|fallback\" in marca", sorgente)
        self.assertIn("ricostruito senza grafica (non autorizzato)", sorgente)

    def test_logo_piccolo_non_disattiva_il_testo_digitale(self) -> None:
        sorgente = (ROOT / "src" / "ocr.py").read_text(encoding="utf-8")
        self.assertIn("0.04 * area_pagina", sorgente)

    def test_device_del_env_non_valido_ripiega(self) -> None:
        import config

        with mock.patch.dict(os.environ, {"OPENVINO_DEVICE": "auto"}):
            self.assertEqual(
                config._env_device("OPENVINO_DEVICE", ("GPU", "CPU"), "GPU", str.upper), "GPU"
            )
        with mock.patch.dict(os.environ, {"WHISPER_DEVICE": "gpu"}):
            self.assertEqual(
                config._env_device("WHISPER_DEVICE", ("cpu", "cuda"), "cpu", str.lower), "cpu"
            )

    def test_su_arm_non_viene_annunciato_il_modello_whisper(self) -> None:
        import config

        with (
            mock.patch.object(config, "IS_ARM", True),
            mock.patch.object(config, "_gia_scaricato", return_value=False),
        ):
            dettagli = config._modelli_mancanti_dettagliati(Path("cache/embedding"))
        self.assertFalse(any("trascrizione" in n for n, _, _ in dettagli))


class TestReportUpdatesStrumenti(unittest.TestCase):
    def test_abort_prima_del_rendering_avvisa_anche_con_video_vecchio(self) -> None:
        testo = riepilogo.riepilogo_html(
            {
                "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
                "senza_video": True,
                "motivo_interruzione": "encoding_fallito",
            },
            "video.mp4",
            "28/11/2026",
            video_presente=True,
        )
        self.assertIn("nessun video generato per questa timeline", testo)

    def test_ab_report_con_ts_infinito_non_e_valido(self) -> None:
        import config

        valido = {
            "candidate": "c", "model": "m", "verdict": "EQUIVALENTE",
            "installed": "1.0", "texts_hash": "h", "batch_size": config.DEFAULT_EMBED_BATCH,
            "threshold_sim_mean": 0.9, "threshold_decision_match": 0.9, "ts": time.time(),
        }
        self.assertTrue(
            updates._ab_report_valido(valido, "c", {"installed": "1.0"}, "h", "m", (0.9, 0.9))
        )
        self.assertFalse(
            updates._ab_report_valido(
                {**valido, "ts": float("inf")}, "c", {"installed": "1.0"}, "h", "m", (0.9, 0.9)
            )
        )
        self.assertFalse(
            updates._ab_report_valido(
                {**valido, "ts": 10**400}, "c", {"installed": "1.0"}, "h", "m", (0.9, 0.9)
            )
        )

    def test_pip_check_scansiona_tutto_l_output(self) -> None:
        righe = "\n".join([f"conflitto {i}" for i in range(20)] + ["numpy 2.0 richiesto da X"])
        import_ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        pip_ko = SimpleNamespace(returncode=1, stdout=righe, stderr="")
        with mock.patch.object(updates.subprocess, "run", side_effect=[import_ok, pip_ko]):
            self.assertIs(updates._health_check(["numpy==2.0"]), False)

    def test_materiali_non_vanno_in_ko_per_un_file_illeggibile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"pdf")
            (base / "podcast.m4a").write_bytes(b"audio")
            (base / "rotto.m4a").write_bytes(b"rotto")
            relazione = verifica_pc.Relazione()
            reale = Path.stat

            def stat(self: Path, *a: object, **kw: object) -> Any:
                if self.name == "rotto.m4a":
                    raise OSError("OneDrive placeholder")
                return reale(self)

            with mock.patch.object(Path, "stat", stat):
                verifica_pc.prova_materiali(relazione, base)
        self.assertNotEqual(relazione.esiti[0].stato, verifica_pc.KO)

    def test_override_encoder_non_valido_non_dice_nessun_acceleratore(self) -> None:
        relazione = verifica_pc.Relazione()
        esito_finto = SimpleNamespace(stdout=" V..... h264_nvenc nvenc", returncode=0)
        with (
            mock.patch.dict(os.environ, {"VIDEO_ENCODER": "h264_nvencx"}),
            mock.patch.object(verifica_pc.shutil, "which", return_value="ffmpeg"),
            mock.patch.object(verifica_pc.subprocess, "run", return_value=esito_finto),
            mock.patch("machine_setup.detect_gpus", return_value=["NVIDIA GeForce"]),
        ):
            verifica_pc.prova_ffmpeg(relazione)
        esito = relazione.esiti[0]
        self.assertIn("h264_nvenc", esito.dettaglio)
        self.assertNotIn("nessun encoder", esito.rimedio.lower())

    def test_riga_baseline_legge_le_ore(self) -> None:
        self.assertEqual(rb._secondi("1h05m00s"), 3900)
        self.assertEqual(rb._secondi("1m30s"), 90)

    def test_riga_baseline_scrive_atomicamente(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "verifica.md"
            path.write_text("prima", encoding="utf-8")
            with (
                mock.patch.object(rb, "_leggi_report", return_value={}),
                mock.patch.object(rb, "riga", return_value="riga"),
                mock.patch.object(rb.os, "replace", side_effect=OSError("disco pieno")),
            ):
                self.assertEqual(rb.main(["--scrivi", str(path)]), 1)
            self.assertEqual(path.read_text(encoding="utf-8"), "prima")

    def test_soglie_ab_fuori_range_sono_rifiutate(self) -> None:
        for flag in ("--sim-mean", "--decision-match"):
            with self.subTest(flag=flag), self.assertRaises(SystemExit) as esito:
                ab.main([flag, "-1"])
            self.assertEqual(esito.exception.code, 2)


class TestCINotturno(unittest.TestCase):
    def test_nightly_non_skippa_l_e2e_in_silenzio(self) -> None:
        sorgente = (ROOT / "src" / "test_end_to_end_minimo.py").read_text(encoding="utf-8")
        self.assertIn("SYNC_VIDEO_RUN_SLOW", sorgente)
        self.assertIn("self.fail(messaggio", sorgente)

    def test_ci_autorizza_download_per_tutte_le_versioni(self) -> None:
        sorgente = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("E2E_SCARICA=1", sorgente)
        self.assertIn("env.E2E_SCARICA", sorgente)
        self.assertNotIn("matrix.python-version == '3.12' && '1'", sorgente)

    def test_controlli_forza_la_suite_veloce(self) -> None:
        # Controllare l'ambiente del FIGLIO, non una stringa nel sorgente.
        import controlli

        passo = controlli.Controllo(
            "unittest", ["python", "-m", "unittest"], "prova", timeout=1
        )
        processo = mock.MagicMock()
        processo.communicate.return_value = ("OK", "")
        processo.returncode = 0
        processo.__enter__.return_value = processo
        with (
            mock.patch.dict(os.environ, {"SYNC_VIDEO_RUN_SLOW": "1"}),
            mock.patch.object(controlli.subprocess, "Popen", return_value=processo) as popen,
        ):
            controlli._esegui(passo)
        self.assertEqual(popen.call_args.kwargs["env"]["SYNC_VIDEO_RUN_SLOW"], "0")


if __name__ == "__main__":
    unittest.main()
