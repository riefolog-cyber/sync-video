#!/usr/bin/env python3
"""Regression del Batch 45 (revisione delle revisioni, OCR/titoli e grammar).

Difetti verificati: modello Whisper maiuscolo accettato e poi inesistente,
numero lontano che ruba "pagina"/"slide" a quello vicino, override con byte
rotto e versione che uccidono --version, durata NaN in `-t`, testo del PPTX
perso quando un'immagine non si inserisce, didascalia lunga duplicata,
"²" che distrugge SRT e capitoli, lingua `ita+eng` rifiutata, ripetizione
legittima cancellata al giunto, sysfs inesistente creduto GPU assente,
anno/numero di pagina sopra 999, script che segnalano successo sbagliato.

Esegui con: python -m unittest discover -s src -p 'test_review_batch45.py' -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pymupdf as fitz

import config
import machine_setup
import ocr
import subtitles
import timeline
import timeline_override
import transcription
import video
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class TestConfigEGrammar(unittest.TestCase):
    def test_whisper_model_maiuscolo_viene_canonizzato(self) -> None:
        self.assertEqual(config.parse_args(["--whisper-model", "SMALL"]).whisper_model, "small")
        # `importlib.reload(config)` dentro un patch d'ambiente lasciava il
        # modulo falsato per tutti i test successivi se l'assert falliva:
        # `build_parser` legge il globale al momento della chiamata, quindi
        # patchare l'attributo e' equivalente e non inquina l'ordine.
        with mock.patch.object(config, "DEFAULT_WHISPER_MODEL", "small"):
            self.assertEqual(config.parse_args([]).whisper_model, "small")

    def test_pagina_usa_il_numero_piu_vicino(self) -> None:
        parole: list[Word] = [
            {"word": "ora", "start": 0.0}, {"word": "5", "start": 0.2},
            {"word": "minuti", "start": 0.4}, {"word": "e", "start": 0.6},
            {"word": "3", "start": 0.8}, {"word": "pagina", "start": 1.0},
        ]
        refs = timeline._collect_page_mentions(parole, 15)
        self.assertNotIn(5, refs)
        self.assertIn(3, refs)

    def test_slide_usa_il_numero_piu_vicino(self) -> None:
        parole: list[Word] = [
            {"word": "ora", "start": 0.0}, {"word": "5", "start": 0.2},
            {"word": "minuti", "start": 0.4}, {"word": "e", "start": 0.6},
            {"word": "3", "start": 0.8}, {"word": "slide", "start": 1.0},
        ]
        ancore = timeline.extract_slide_anchors(parole, 15)
        self.assertNotIn(5, ancore)
        self.assertIn(3, ancore)

    def test_override_con_byte_rotto_da_messaggio_azionabile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "override.json"
            path.write_bytes(b'{"5": 10.0}\xff')
            with self.assertRaises(ValueError) as esito:
                timeline_override.leggi_override(path)
        self.assertIn("override.json", str(esito.exception))

    def test_versione_con_byte_rotto_non_uccide_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "VERSIONE.txt").write_bytes(b"build-\xff")
            with (
                mock.patch.object(config, "BASE_DIR", base),
                mock.patch.object(config, "VERSIONE_FILE", "VERSIONE.txt"),
                mock.patch.object(Path, "exists", return_value=False),
            ):
                self.assertEqual(config.versione_programma(), "sconosciuta")


class TestOcrEVideo(unittest.TestCase):
    def test_durata_nan_non_diventa_t_nan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "audio.m4a").write_bytes(b"audio")
            (base / "a.png").write_bytes(b"png")
            comandi: list[list[str]] = []

            def cattura(cmd: list[str], totale: float) -> None:
                comandi.append(cmd)
                Path(cmd[-1]).write_bytes(b"video")

            with (
                mock.patch.object(video, "_prepare_slides_for_concat", return_value=[base / "a.png", base / "a.png"]),
                mock.patch.object(video, "_write_concat_file"),
                mock.patch.object(video, "_audio_si_puo_copiare", return_value=True),
                mock.patch.object(video, "_tentativi_encoding", return_value=[("libx264", False)]),
                mock.patch.object(video, "_ripristina_video_precedente"),
                mock.patch.object(video, "_run_ffmpeg", side_effect=cattura),
            ):
                video._build_video_ffmpeg(
                    [str(base / "a.png")], [1.0, float("nan")], base / "audio.m4a",
                    base / "out.mp4", 5, 4,
                )
        self.assertTrue(comandi)
        self.assertNotIn("nan", comandi[0])
        indice = comandi[0].index("-t")
        self.assertTrue(float(comandi[0][indice + 1]) > 0)

    def test_lingue_multiple_non_rifiutate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pdf = base / "a.pdf"
            doc = fitz.open()
            doc.new_page().insert_text((20, 30), "testo")
            doc.save(pdf)
            doc.close()
            viste: list[str] = []

            def falso_ocr(path: Path, lang: str) -> str:
                viste.append(str(lang))
                return "TESTO OCR"

            with (
                mock.patch.object(ocr, "_lingue_disponibili", return_value=["ita", "eng"]),
                mock.patch.object(ocr, "_ocr_single_slide", side_effect=falso_ocr),
            ):
                ocr.extract_slides_text_ocr(pdf, base / "out", lang="ita+eng", dpi=72, workers=1)
        self.assertIn("ita+eng", viste)

    def test_testo_digitale_lungo_non_duplicato(self) -> None:
        nativo = (
            "Il confronto tra le immagini e gliancoraggi testuali permette di "
            "verificare la corrispondenza fra quello che viene detto e la slide "
            "mostrata, riducendo gli errori di sincronizzazione che si verificano "
            "quando il relatore richiama una pagina gia' trattata in precedenza."
        )
        ocr_testo = nativo.replace("immagini", "imagini").replace("ancoraggi", "ancoragi")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pdf = base / "a.pdf"
            doc = fitz.open()
            pagina = doc.new_page()
            pagina.insert_textbox(fitz.Rect(10, 10, 580, 800), nativo, fontsize=6)
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), False)
            pix.clear_with(255)
            pagina.insert_image(pagina.rect, stream=pix.tobytes("png"))
            doc.save(pdf)
            doc.close()
            with (
                mock.patch.object(ocr, "_ocr_single_slide", return_value=ocr_testo),
                mock.patch.object(ocr, "_lingue_disponibili", return_value=["ita"]),
            ):
                _, testi = ocr.extract_slides_text_ocr(pdf, base / "out", dpi=72, workers=1)
        self.assertEqual(testi[0].count("Il confronto"), 1)


class TestTitoliETrascrizione(unittest.TestCase):
    def test_carattere_quadrato_non_distrugge_i_capitoli(self) -> None:
        testo = subtitles.build_capitoli({1: 0.0}, ["² Nota a piede pagina"])
        self.assertIn("0:00", testo)

    def test_anno_resta_e_numero_pagina_via(self) -> None:
        self.assertEqual(
            subtitles._titolo_capitolo("1984 George Orwell", 3), "1984 George Orwell"
        )
        self.assertEqual(
            subtitles._titolo_capitolo("1004 La via della pace", 1004), "La via della pace"
        )

    def test_ripetizione_legittima_dopo_il_taglio_sopravvive(self) -> None:
        segmento = SimpleNamespace(
            text="ciao e poi ciao",
            start=10.0,
            end=12.2,
            words=[
                SimpleNamespace(word="ciao", start=10.0),
                SimpleNamespace(word="e", start=10.4),
                SimpleNamespace(word="poi", start=10.6),
                SimpleNamespace(word="ciao", start=12.0),
            ],
        )
        parole = transcription._collect_words(
            [segmento], offset=10.0, precedenti=[{"word": "prima", "start": 9.0}]
        )
        self.assertEqual([p["word"] for p in parole].count("ciao"), 2)

    def test_sysfs_assente_non_e_gpu_assente(self) -> None:
        # /sys/class/drm inesistente + fonti precedenti fallite => il probe
        # resta fallito; se la cartella esiste ma e' vuota => "nessuna GPU".
        with (
            mock.patch.object(machine_setup, "_run", return_value=""),
            mock.patch("glob.glob", return_value=[]),
            mock.patch.object(Path, "is_dir", return_value=False),
        ):
            machine_setup._ULTIMO_PROBE_FALLITO = True
            self.assertEqual(machine_setup._gpus_linux(), [])
            self.assertTrue(machine_setup._ULTIMO_PROBE_FALLITO)
        with (
            mock.patch.object(machine_setup, "_run", return_value=""),
            mock.patch("glob.glob", return_value=[]),
            mock.patch.object(Path, "is_dir", return_value=True),
        ):
            machine_setup._ULTIMO_PROBE_FALLITO = True
            self.assertEqual(machine_setup._gpus_linux(), [])
            self.assertFalse(machine_setup._ULTIMO_PROBE_FALLITO)


class TestScript(unittest.TestCase):
    def test_pulisci_usa_lo_python_del_progetto(self) -> None:
        testo = (ROOT / "pulisci.bat").read_text(encoding="utf-8")
        self.assertIn('call "%~dp0_python.bat"', testo)
        self.assertIn("!PY_CMD! -c", testo)
        self.assertNotIn("for /f \"usebackq delims=\" %%P in (`python -c", testo)

    def test_confronta_valuta_i_modelli_usabili(self) -> None:
        testo = (ROOT / "confronta-embedding.ps1").read_text(encoding="utf-8")
        self.assertIn('Anomalie -ne "ERRORE"', testo)


if __name__ == "__main__":
    unittest.main()
