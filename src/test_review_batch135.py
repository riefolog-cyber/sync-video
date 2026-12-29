#!/usr/bin/env python3
"""Batch 135: tema Faro, salti al minuto, riepilogo condivisibile e review.

Verifica:
- la pagina Faro non usa piu' il blur fisso della barra sticky;
- barre e tabella aprono il video al minuto, ma solo con un nome sicuro;
- il riepilogo condivisibile omette sorgenti, nomi, titoli, anteprime e data;
- lo storico dei tempi ignora NaN/inf e legge solo le ultime righe;
- lo storico JSON non scrive valori non finiti.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import config
import pipeline_progress
import pipeline_report
import riepilogo


def _report(**extra: object) -> dict[str, object]:
    report: dict[str, object] = {
        "schema_report": pipeline_report.SCHEMA_REPORT,
        "versione": "1.2.3",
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


class TestTemaFaro(unittest.TestCase):
    def test_niente_blur_fisso_nella_barra(self) -> None:
        """La barra sticky resta fluida: niente backdrop-filter."""
        css = riepilogo._CSS_RIEPILOGO
        self.assertNotIn("backdrop-filter", css)
        self.assertNotIn("background-attachment: fixed", css)


class TestSaltiAlMinuto(unittest.TestCase):
    def test_barra_e_tabella_aprono_il_video_al_secondo(self) -> None:
        pagina = riepilogo.riepilogo_html(_report(), "video_finale.mp4")
        svg = pagina.split("<svg", 1)[1].split("</svg>", 1)[0]
        self.assertIn('href="video_finale.mp4#t=0"', svg)
        self.assertIn('href="video_finale.mp4#t=120"', svg)
        self.assertIn('href="video_finale.mp4#t=120"', pagina)
        self.assertIn("Apri il video al minuto 2:00 (slide 2)", pagina)

    def test_nome_video_non_sicuro_e_prova_secca_senza_salti(self) -> None:
        cattivo = riepilogo.riepilogo_html(_report(), "javascript:alert(1).mp4")
        self.assertNotIn("#t=", cattivo)
        secco = riepilogo.riepilogo_html(_report(), "video_finale.mp4", dry_run=True)
        self.assertNotIn("#t=", secco)


class TestRiepilogoCondivisibile(unittest.TestCase):
    def _report_privato(self) -> dict[str, object]:
        return _report(
            sorgenti={"pdf": "cartella/privata/pres.pdf", "audio": "voce_personale.m4a"},
            correzioni_nomi=["segreto -> pubblico"],
            pagine_mai_discusse=[
                {"slide": 4, "somiglianza": 0.1, "titolo": "Titolo riservato"}
            ],
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [
                    {
                        "slide": 2,
                        "mention": 60.0,
                        "declared": 75.0,
                        "preview": "C:/Users/Mario/.cache/review/frame_2.png",
                    }
                ],
            },
        )

    def test_omette_dati_personali_e_lo_dichiara(self) -> None:
        pagina = riepilogo.riepilogo_html(
            self._report_privato(), "video_finale.mp4", "13/12/2026", condiviso=True
        )
        for privato in (
            "cartella/privata/pres.pdf",
            "voce_personale.m4a",
            "segreto -> pubblico",
            "Titolo riservato",
            "frame_2.png",
            "13/12/2026",
            "video_finale.mp4#t=",
            'href="video_finale.mp4"',
        ):
            self.assertNotIn(privato, pagina)
        self.assertIn("Versione condivisibile", pagina)
        self.assertIn("non incluso in questa copia", pagina)
        self.assertIn("sorgenti e nomi dei file omessi", pagina)
        self.assertIn("slide 2: annunciata a 1m00s", pagina)

    def test_omette_percorsi_windows_e_titoli_anche_con_nome_utente(self) -> None:
        # Percorsi Windows con nome utente, titoli e correzioni non devono
        # comparire nella copia condivisibile (mentre restano in quella normale).
        report = _report(
            sorgenti={
                "pdf": "C:\\Users\\Mario Rossi\\Desktop\\corso\\presentazione.pdf",
                "audio": "C:\\Users\\Mario Rossi\\Desktop\\corso\\podcast.m4a",
            },
            correzioni_nomi=["Giovanni -> Gianni"],
            pagine_mai_discusse=[
                {"slide": 3, "somiglianza": 0.1, "titolo": "Piano riservato 2027"}
            ],
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [
                    {
                        "slide": 2,
                        "mention": 60.0,
                        "declared": 75.0,
                        "preview": "C:\\Users\\Mario Rossi\\.cache\\review\\frame_2.png",
                    }
                ],
            },
        )
        condiviso = riepilogo.riepilogo_html(
            report, "lezione_privata.mp4", condiviso=True
        )
        normale = riepilogo.riepilogo_html(report, "lezione_privata.mp4")
        for privato in (
            "Mario Rossi",
            "C:\\Users",
            "presentazione.pdf",
            "podcast.m4a",
            "Giovanni",
            "Gianni",
            "Piano riservato 2027",
            "frame_2.png",
            "lezione_privata.mp4",
        ):
            self.assertNotIn(privato, condiviso)
        self.assertIn("Mario Rossi", normale)
        self.assertIn("Piano riservato 2027", normale)

    def test_scrive_un_file_separato(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video_finale.mp4"
            video.write_bytes(b"x")
            normale = riepilogo.scrivi_riepilogo(
                self._report_privato(), video, data="13/12/2026"
            )
            condiviso = riepilogo.scrivi_riepilogo(
                self._report_privato(), video, data="13/12/2026", condiviso=True
            )
            assert normale is not None and condiviso is not None
            self.assertEqual(normale.name, "riepilogo.html")
            self.assertEqual(condiviso.name, "riepilogo_condiviso.html")
            self.assertNotIn("cartella/privata", condiviso.read_text(encoding="utf-8"))
            self.assertIn("cartella/privata", normale.read_text(encoding="utf-8"))

    def test_rigenera_condiviso_e_cli(self) -> None:
        self.assertTrue(config.parse_args(["--riepilogo-condivisibile"]).riepilogo_condivisibile)
        with self.assertRaises(SystemExit):
            config.parse_args(["--solo-riepilogo", "--riepilogo-condivisibile"])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(
                json.dumps(self._report_privato()), encoding="utf-8"
            )
            (base / "video_finale.mp4").write_bytes(b"x")
            self.assertEqual(
                riepilogo.rigenera(base, base / "video_finale.mp4", condiviso=True), 0
            )
            self.assertTrue((base / "riepilogo_condiviso.html").exists())
            self.assertFalse((base / "riepilogo.html").exists())
        import main as m

        vecchio = m.CACHE_DIR
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            (base / "video_finale.mp4").write_bytes(b"x")
            m.CACHE_DIR = base
            try:
                with self.assertRaises(SystemExit) as ctx:
                    m.main(["--riepilogo-condivisibile", "--output", str(base / "video_finale.mp4")])
            finally:
                m.CACHE_DIR = vecchio
            self.assertEqual(ctx.exception.code, 0)
            self.assertTrue((base / "riepilogo_condiviso.html").exists())


class TestStoricoTempiRobusto(unittest.TestCase):
    def test_ignora_inf_nan_e_legge_solo_le_ultime_cinque(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            righe = [
                json.dumps({"ocr": 999.0}),
                json.dumps({"ocr": 10.0}),
                json.dumps({"ocr": 10.0}),
                json.dumps({"ocr": 10.0}),
                json.dumps({"ocr": 10.0}),
                json.dumps({"ocr": 10.0}),
            ]
            testo = "\n".join(righe) + "\n"
            (cache / "timing_history.jsonl").write_text(testo, encoding="utf-8")
            self.assertEqual(pipeline_progress.stima_fase(cache, "ocr"), 10.0)
            # inf/nan non entrano nella media
            with (cache / "timing_history.jsonl").open("a", encoding="utf-8") as f:
                f.write('{"ocr": Infinity}\n{"ocr": NaN}\n')
            self.assertEqual(pipeline_progress.stima_fase(cache, "ocr"), 10.0)

    def test_fase_completata_con_valore_non_finito(self) -> None:
        for valore in (float("nan"), float("inf")):
            with self.subTest(valore=valore), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                pipeline_progress.inizia_run(cache)
                pipeline_progress.fase_completata(cache, "ocr", valore)
                dati = json.loads((cache / "run_progress.json").read_text(encoding="utf-8"))
                self.assertEqual(dati["tempi"]["ocr"], 0.0)


class TestStoricoJsonSicuro(unittest.TestCase):
    def test_non_scrive_nan_ne_inf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with self.assertLogs("slide2video", level="DEBUG") as logs:
                pipeline_report.append_timing_history(
                    1.0,
                    float("nan"),
                    3.0,
                    0.0,
                    2.0,
                    float("inf"),
                    cache_dir=cache,
                )
            history = cache / "timing_history.jsonl"
            if history.exists():
                testo = history.read_text(encoding="utf-8")
                self.assertNotIn("NaN", testo)
                self.assertNotIn("Infinity", testo)
            self.assertTrue(any("storico tempi" in str(r) for r in logs.output))


if __name__ == "__main__":
    unittest.main()
