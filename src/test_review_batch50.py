#!/usr/bin/env python3
"""Regression del Batch 50 (review delle correzioni del batch 49).

Difetti verificati: lista `unanchored_slides` sporca letta come "tutto
ancorato", `_abort_senza_video` che forza report_corrente, riepilogo aggiornato
anche se il report non e' stato scritto, `--audio` senza expanduser, codici
lingua Tesseract a tre lettere non mappati, stopwords perse con `--lang ita+eng`,
residui numerici dell'OCR, slide quasi uniformi in falso mismatch, venv temporanea
di `controlli --fresh` non rimossa, timeout di step superiori al job, variabile
ARM64 cancellata da `_python.bat`, citazioni "dice/guarda/vedi" riammesse,
punteggiatura con parentesi, controllo incrociato non allineato.

Esegui con: python -m unittest discover -s src -p 'test_review_batch50.py' -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import config
import controlli
import main
import ocr
import pipeline_cache
import pipeline_riepilogo
import riepilogo
import timeline
import transcription
import video
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent


def _parole(frase: str, passo: float = 0.5) -> list[Word]:
    return [{"word": w, "start": i * passo} for i, w in enumerate(frase.split())]


class TestOrchestrazione(unittest.TestCase):
    def test_lista_unanchored_sporca_non_disattiva_gate(self) -> None:
        sporchi: list[object] = [[None], ["abc"], [float("inf")], [{}]]
        for sporco in sporchi:
            with self.subTest(sporco=sporco):
                anchors: dict[str, object] = {
                    "transitions": 2,
                    "anchored": 2,
                    "unanchored_slides": sporco,
                }
                self.assertFalse(pipeline_riepilogo._all_transitions_anchored(anchors))
                self.assertFalse(riepilogo._tutte_ancorate(anchors))

    def test_abort_senza_video_con_scrittura_fallita(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 99}], "versione": "1.0"}), encoding="utf-8"
            )
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(
                    pipeline_cache, "atomic_write_text", side_effect=OSError("disco pieno")
                ),self.assertRaises(SystemExit)
            ):
                main._abort_senza_video(
                    {"segments": [{"slide": 1}]}, "errore", output_path=None
                )
            dati = json.loads((cache / "sync_report.json").read_text(encoding="utf-8"))
        self.assertTrue(dati["da_run_precedente"])
        self.assertNotIn("segments", dati)

    def test_riepilogo_non_aggiornato_se_report_non_scritto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / ".cache"
            cache.mkdir()
            output = base / "lezione.mp4"
            output.write_bytes(b"video")
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 1}]}), encoding="utf-8"
            )
            reale = config.atomic_write_text

            def falso(path: object, testo: str, **kw: object) -> None:
                if Path(str(path)).name == "sync_report.json":
                    raise OSError("disco pieno")
                return reale(path, testo, **kw)  # type: ignore[arg-type]

            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(main, "atomic_write_text", side_effect=falso),
                mock.patch.object(main._STATO_RUN, "output_path", output, create=True),
                mock.patch("riepilogo.scrivi_riepilogo") as scrivi,
            ):
                main._invalida_artefatti_run("sync fallita", motivo="nuovo")
            self.assertFalse(scrivi.called)
            dati = json.loads((cache / "sync_report.json").read_text(encoding="utf-8"))
            self.assertNotIn("motivo_interruzione", dati)


class TestConfigOcrVideo(unittest.TestCase):
    def test_audio_con_tilde(self) -> None:
        args = config.parse_args(["--audio", "~/podcast.m4a", "--pdf", "~/pres.pdf"])
        self.assertEqual(args.audio, str(Path.home() / "podcast.m4a"))

    def test_codici_lingua_a_tre_lettere_mappati(self) -> None:
        for codice, atteso in (("nld", "nl"), ("tur", "tr"), ("ara", "ar"), ("pol", "pl")):
            with self.subTest(codice=codice):
                self.assertEqual(transcription._whisper_lang(codice), atteso)
                self.assertEqual(transcription._ov_lang_token(codice), f"<|{atteso}|>")

    def test_stopwords_con_lang_multipla(self) -> None:
        # Ora le stopwords di TUTTE le componenti vengono unite: ita+eng
        # contiene quelle italiane PIU' quelle inglesi.
        self.assertLess(
            len(config.get_stopwords("ita")), len(config.get_stopwords("ita+eng"))
        )
        self.assertTrue(
            config.get_stopwords("ita") <= config.get_stopwords("ita+eng")
        )

    def test_residuo_numerico_ocr_non_conservato(self) -> None:
        unito = ocr._merge_testo_simile(
            "Il documento è importante", "Il documento è importante 123"
        )
        self.assertNotIn("123", unito)
        self.assertIn(
            "OGGI",
            ocr._merge_testo_simile("Il documento e' importante", "Il documento è importante OGGI"),
        )

    def test_slide_quasi_uniforme_con_frontiera_larga(self) -> None:
        # Immagine quasi bianca con rumore minimo: il vettore grigio non e'
        # nullo, ma il confronto colore deve evitare il falso mismatch.
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = base / "slide.png"
            rng = np.random.default_rng(11)
            base_rumore = np.full((80, 60, 3), 250, dtype=np.uint8)
            # Variabili distinte: con numpy 2.2 (quello che pip installa su
            # Python 3.10) la riassegnazione cambiava il tipo del array e
            # `mypy .` falliva solo nella matrix 3.10.
            con_rumore = np.clip(
                base_rumore.astype(np.int16) + rng.integers(-2, 3, base_rumore.shape), 0, 255
            )
            Image.fromarray(con_rumore.astype(np.uint8)).save(slide)
            self.assertLess(float(np.std(video._gray_vector(slide))), 5.0)

            import shutil
            import subprocess

            if not shutil.which("ffmpeg"):
                self.skipTest("ffmpeg non disponibile: verifica frame non eseguibile")
            nero = base / "nero.png"
            rng = np.random.default_rng(12)
            scuro = np.clip(rng.integers(0, 3, (80, 60, 3)), 0, 255).astype(np.uint8)
            Image.fromarray(scuro).save(nero)
            film = base / "film.mp4"
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(slide),
                 "-t", "2", "-r", "5", str(film)],
                check=True,
                timeout=60,
            )
            giusto = video.frame_consistency_check(
                film, [(1, 0.0, 1.0)], [str(slide)], base / "verify1"
            )
            sbagliato = video.frame_consistency_check(
                film, [(1, 0.0, 1.0)], [str(nero)], base / "verify2"
            )
            self.assertEqual(giusto["mismatches"], [])
            self.assertTrue(sbagliato["mismatches"])


class TestAncore(unittest.TestCase):
    def test_dice_guarda_vedi_nella_slide_sono_citazioni(self) -> None:
        per_escludere = [
            "passiamo alla slide 2 . come dice il relatore nella slide 15",
            "passiamo alla slide 2 . guarda la slide 15 qui",
            "passiamo alla slide 2 . come vedi nella slide 15",
        ]
        for frase in per_escludere:
            with self.subTest(frase=frase):
                self.assertEqual(
                    timeline.out_of_range_tail_anchor(_parole(frase), 14, {2: 4.0}), {}
                )
        valida = "passiamo alla slide 2 . ora andiamo alla slide 15 , vedi il grafico"
        self.assertTrue(timeline.out_of_range_tail_anchor(_parole(valida), 14, {2: 4.0}))

    def test_punteggiatura_con_parentesi_chiude_la_frase(self) -> None:
        self.assertTrue(timeline._fine_frase(".)"))
        self.assertTrue(timeline._fine_frase("…)"))
        self.assertTrue(timeline._termina_frase("slide.)"))
        self.assertFalse(timeline._termina_frase("slide,"))
        self.assertEqual(
            timeline._collect_slide_mention_kinds(
                _parole("slide .) e adesso parliamo del numero 4"), 20
            ),
            {},
        )
        self.assertEqual(
            timeline._collect_slide_mention_kinds(
                _parole("la slide.) il numero 4 e importante"), 20
            ),
            {},
        )
        self.assertEqual(
            timeline._collect_page_mentions(_parole("passiamo alla pagina .) il numero 4"), 20),
            {},
        )

    def test_controllo_incrociato_usa_la_stessa_grammatica(self) -> None:
        parole = _parole("ora andiamo alla slide. il numero 4 e qui", 1.0)
        self.assertEqual(timeline._collect_slide_mention_kinds(parole, 20), {})
        self.assertEqual(timeline.announcements_off_timeline(parole, {4: 30.0}, 20), [])


class TestStrumenti(unittest.TestCase):
    def test_fresh_rimuove_la_venv_temporanea(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            venv_dir = Path(tmp) / "venv"
            # Percorso realistico: il python sta in Scripts/, non alla radice.
            (venv_dir / "Scripts").mkdir(parents=True)
            (venv_dir / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
            with (
                mock.patch.object(
                    controlli,
                    "_venv_fresca",
                    return_value=(venv_dir, venv_dir / "Scripts" / "python.exe"),
                ),
                mock.patch.object(controlli, "_passi", return_value=[]),
            ):
                codice = controlli.main(["--fresh", "filtro-inesistente"])
            self.assertEqual(codice, 2)
            self.assertFalse(venv_dir.exists())

    def test_python_bat_non_cancella_sync_video_arch(self) -> None:
        testo = (ROOT / "strumenti" / "_python.bat").read_text(encoding="utf-8")
        self.assertNotIn('set "SYNC_VIDEO_ARCH="', testo)


if __name__ == "__main__":
    unittest.main()
