#!/usr/bin/env python3
"""Batch 137: Faro rifinito, lettura della sola coda e robustezza del riepilogo.

Verifica:
- `ultime_righe` legge solo la coda, scarta la riga tagliata e tollera byte
  non UTF-8 vecchi;
- storico tempi, avanzamento e diagnostica usano la coda;
- il confronto tempi ignora anche i valori sporchi della run corrente;
- un verdetto non stringa nel report non cancella la riga di tempo;
- la verifica frame non dichiara piu' frame coerenti dei controllati;
- restyling: pulsante del video, margine sotto la barra sticky, barra non
  sticky su schermo stretto, riga di tempo in un pannello;
- --elenca-lezioni usa il riquadro Faro a 66 colonne.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import lezioni
import pipeline_progress
import riepilogo
import ui


def _report(**extra: object) -> dict[str, object]:
    report: dict[str, object] = {
        "segments": [
            {"slide": 1, "start": 0.0, "end": 120.0, "duration": 120.0},
            {"slide": 2, "start": 120.0, "end": 150.0, "duration": 30.0},
        ],
        "anchors": {
            "transitions": 1,
            "anchored": 1,
            "unanchored_slides": [],
            "mentions_off": [],
        },
        "notes": {"tempi": {"ocr": 8, "trascrizione": 207, "sincronizzazione": 3}},
    }
    report.update(extra)
    return report


class TestUltimeRighe(unittest.TestCase):
    def test_legge_solo_la_coda(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "storico.jsonl"
            righe = [json.dumps({"ocr": i}) for i in range(300)]
            path.write_text("\n".join(righe) + "\n", encoding="utf-8")
            self.assertEqual(config.ultime_righe(path, 5), righe[-5:])

    def test_senza_newline_finale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "storico.txt"
            path.write_text("a\nb", encoding="utf-8")
            self.assertEqual(config.ultime_righe(path, 2), ["a", "b"])
            self.assertEqual(config.ultime_righe(path, 1), ["b"])
            path.write_text("", encoding="utf-8")
            self.assertEqual(config.ultime_righe(path, 5), [])

    def test_riga_tagliata_o_troppo_lunga(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "storico.txt"
            path.write_bytes(b"x" * 500 + b"\n" + b'{"ocr": 4}\n')
            self.assertEqual(config.ultime_righe(path, 1, max_byte=80), ['{"ocr": 4}'])
            path.write_bytes(b"x" * 100)  # nessun newline nel tetto
            self.assertEqual(config.ultime_righe(path, 1, max_byte=10), [])

    def test_byte_non_utf8_vecchi_non_rovinano_la_coda(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            path = cache / "timing_history.jsonl"
            valida = json.dumps({"ocr": 4.0, "transcribe": 20.0})
            path.write_bytes(
                b"\xff\xfe riga rotta\n" + b"x" * 100 + b"\n" + valida.encode("utf-8") + b"\n"
            )
            self.assertEqual(config.ultime_righe(path, 1), [valida])
            self.assertEqual(riepilogo._storico_tempi(cache), {"ocr": 4.0, "transcribe": 20.0})
            self.assertEqual(pipeline_progress.stima_fase(cache, "ocr"), 4.0)

    def test_file_assente_solleva_oserror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(OSError):
            config.ultime_righe(Path(tmp) / "manca.txt", 1)


class TestStoricoDallaCoda(unittest.TestCase):
    def test_riepilogo_e_avanzamento_leggono_la_coda(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            righe = [json.dumps({"ocr": 999.0})] * 995
            righe += [
                json.dumps({"ocr": 10.0, "transcribe": 20.0, "sync": 1.0}) for _ in range(5)
            ]
            (cache / "timing_history.jsonl").write_text(
                "\n".join(righe) + "\n", encoding="utf-8"
            )
            self.assertEqual(pipeline_progress.stima_fase(cache, "ocr"), 10.0)
            self.assertEqual(
                riepilogo._storico_tempi(cache),
                {"ocr": 10.0, "transcribe": 20.0, "sync": 1.0},
            )

    def test_confronto_ignora_valori_sporchi_della_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "timing_history.jsonl").write_text(
                json.dumps({"ocr": 8.0, "transcribe": 197.0, "sync": 3.0}) + "\n",
                encoding="utf-8",
            )
            confronto = riepilogo._confronto_tempi(
                {
                    "ocr": "rotto",
                    "trascrizione": 207.0,
                    "sincronizzazione": float("nan"),
                },
                cache,
            )
            self.assertEqual(confronto, "Rispetto alla run precedente: trascrizione +10 s.")
            sporco = riepilogo._confronto_tempi(
                {"ocr": None, "trascrizione": True, "sincronizzazione": "x"}, cache
            )
            self.assertEqual(sporco, "")


class TestRiepilogoRobusto(unittest.TestCase):
    def test_verdetto_non_stringa_non_rompe_la_timeline(self) -> None:
        report = _report(
            segments=[
                {"slide": 1, "start": 0.0, "end": 100.0, "verdict": {"x": 1}},
                {"slide": 2, "start": 100.0, "end": 150.0, "verdict": ["disallineata"]},
            ]
        )
        pagina = riepilogo.riepilogo_html(report, "video_finale.mp4")
        self.assertIn("La lezione in una riga di tempo", pagina)
        self.assertIn('class="segmento ancora"', pagina)
        self.assertNotIn("verdetto-", pagina.split("</style>", 1)[1])

    def test_frame_coerenti_non_superano_i_controllati(self) -> None:
        pagina = riepilogo.riepilogo_html(
            _report(frame_check={"checked": 2, "coherent": 9, "mismatches": []}),
            "video_finale.mp4",
        )
        self.assertIn("2 su 2 frame coerenti", pagina)
        self.assertNotIn("9 su 2", pagina)
        negativo = riepilogo.riepilogo_html(
            _report(frame_check={"checked": -2, "coherent": -2, "mismatches": []}),
            "video_finale.mp4",
        )
        self.assertNotIn("Verifica del video", negativo)


class TestRestylingFaro137(unittest.TestCase):
    def test_pulsante_video_solo_se_nome_sicuro(self) -> None:
        pagina = riepilogo.riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn(
            '<a class="video-link" href="video_finale.mp4">video_finale.mp4</a>', pagina
        )
        cattivo = riepilogo.riepilogo_html(_report(), "javascript:alert(1).mp4")
        self.assertNotIn('class="video-link"', cattivo)
        condiviso = riepilogo.riepilogo_html(_report(), "video_finale.mp4", condiviso=True)
        self.assertNotIn('class="video-link"', condiviso)

    def test_css_della_rifinitura(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("section[id] { scroll-margin-top: 96px; }", css)
        self.assertIn(".meta a.video-link {", css)
        self.assertIn(".meta a.video-link::before {", css)
        self.assertIn("padding: 8px 6px 2px;", css)  # riga di tempo in un pannello
        mobile = css[css.index("@media (max-width: 560px)") :]
        self.assertIn(".striscia { position: static; margin-top: 18px; }", mobile)
        self.assertIn(".tema { margin-left: 0; }", mobile)
        self.assertIn(".meta a.video-link { padding: 0; background: none; color: #000;", css)
        self.assertIn(".meta a.video-link { background: transparent; color: CanvasText;", css)

    def test_elenco_lezioni_nel_riquadro(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "lezioni" / "storia").mkdir(parents=True)
            (base / "lezioni" / "storia" / "video_finale.mp4").write_bytes(b"v")
            (base / "lezioni" / "storia" / "riepilogo.html").write_text("x", encoding="utf-8")
            with mock.patch.object(ui, "colori_attivi", return_value=False):
                righe = lezioni.formatta_elenco(base).splitlines()
        riquadro = righe[2:-1]
        self.assertGreaterEqual(len(riquadro), 5)
        self.assertTrue(riquadro[0].startswith("╔") and riquadro[0].endswith("╗"))
        self.assertTrue(riquadro[2].startswith("╠") and riquadro[2].endswith("╣"))
        self.assertTrue(riquadro[-1].startswith("╚") and riquadro[-1].endswith("╝"))
        for riga in riquadro:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn("LEZIONE", righe[3])
        self.assertIn("storia", righe[5])

    def test_elenco_colori_non_spostano_i_bordi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "lezioni" / "storia").mkdir(parents=True)
            with mock.patch.object(ui, "colori_attivi", return_value=True):
                testo = lezioni.formatta_elenco(base)
        self.assertIn(ui.CHIARO, testo)
        self.assertIn(ui.CIANO, testo)
        for riga in testo.splitlines()[2:-1]:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)


if __name__ == "__main__":
    unittest.main()
