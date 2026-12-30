"""Caratterizzazione delle fasi estratte da `_main_impl`.

Le fasi sono funzioni a se' stanti: qui si fissa cosa entra e cosa esce, cosi'
spezzare ancora `_main_impl` non cambia il comportamento della pipeline.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import main


def _args(**extra: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "no_cache": False,
        "dpi": 300,
        "slides_dir": Path("slide"),
        "lang": "ita",
        "ocr_workers": None,
        "output_video": "video.mp4",
        "preview": True,
        "dry_run": False,
    }
    base.update(extra)
    return SimpleNamespace(**base)


class TestFaseSlideOcr(unittest.TestCase):
    def test_cache_valida_non_richiama_ocr_e_ripristina_dpi(self) -> None:
        args = _args()
        with (
            mock.patch.object(main, "_load_cache", return_value={
                "slide_files": ["s1.png", "s2.png"],
                "slide_texts": ["uno", "due"],
                "dpi_effettivo": 200,
            }),
            mock.patch.object(main, "slide_png_valida", return_value=True),
            mock.patch.object(main, "slide_png_dpi_corrisponde", return_value=True),
            mock.patch.object(main, "_set_dpi_effettivo") as set_dpi,
            mock.patch.object(main, "extract_slides_text_ocr") as extract,
            mock.patch.object(main, "_save_cache") as save,
            mock.patch.object(main, "_clean_directory") as clean,
            mock.patch.object(main.pipeline_progress, "fase_iniziata"),
            mock.patch.object(main.pipeline_progress, "fase_completata"),
        ):
            files, testi, _secondi = main._fase_slide_ocr(args, Path("deck.pdf"), "chiave")

        self.assertEqual(files, ["s1.png", "s2.png"])
        self.assertEqual(testi, ["uno", "due"])
        extract.assert_not_called()
        save.assert_not_called()
        clean.assert_not_called()
        set_dpi.assert_called_once_with(200)

    def test_cache_valida_ma_dpi_sbagliato_rigenera(self) -> None:
        args = _args()
        with (
            mock.patch.object(main, "_load_cache", return_value={
                "slide_files": ["s1.png"],
                "slide_texts": ["uno"],
            }),
            mock.patch.object(main, "slide_png_valida", return_value=True),
            mock.patch.object(main, "slide_png_dpi_corrisponde", return_value=False),
            mock.patch.object(main, "_set_dpi_effettivo") as set_dpi,
            mock.patch.object(main, "extract_slides_text_ocr", return_value=(["n1.png"], ["nuovo"])),
            mock.patch.object(main, "_save_cache") as save,
            mock.patch.object(main, "_clean_directory", return_value=0),
            mock.patch.object(main, "ultimo_dpi_effettivo", return_value=300),
            mock.patch.object(main.pipeline_progress, "fase_iniziata"),
            mock.patch.object(main.pipeline_progress, "fase_completata"),
        ):
            files, testi, _secondi = main._fase_slide_ocr(args, Path("deck.pdf"), "chiave")

        self.assertEqual(files, ["n1.png"])
        self.assertEqual(testi, ["nuovo"])
        set_dpi.assert_not_called()
        save.assert_called_once()
        self.assertEqual(save.call_args.args[1]["dpi_effettivo"], 300)

    def test_no_cache_salta_lettura_e_scrittura_cache(self) -> None:
        args = _args(no_cache=True)
        with (
            mock.patch.object(main, "_load_cache") as load,
            mock.patch.object(main, "extract_slides_text_ocr", return_value=(["n1.png"], ["testo"])),
            mock.patch.object(main, "_save_cache") as save,
            mock.patch.object(main, "_clean_directory", return_value=2),
            mock.patch.object(main.pipeline_progress, "fase_iniziata"),
            mock.patch.object(main.pipeline_progress, "fase_completata"),
        ):
            files, testi, _secondi = main._fase_slide_ocr(args, Path("deck.pdf"), "chiave")

        self.assertEqual((files, testi), (["n1.png"], ["testo"]))
        load.assert_not_called()
        save.assert_not_called()


class TestDurataAudioOAbort(unittest.TestCase):
    def test_header_ffmpeg_basta(self) -> None:
        with (
            mock.patch.object(main, "durata_audio", return_value=12.5),
            mock.patch.object(main, "apri_audio_clip") as apri,
        ):
            self.assertEqual(main._durata_audio_o_abort(Path("a.m4a")), 12.5)
        apri.assert_not_called()

    def test_ripiego_su_moviepy_chiude_la_clip(self) -> None:
        clip = mock.Mock(duration=7.0)
        with (
            mock.patch.object(main, "durata_audio", side_effect=OSError("no header")),
            mock.patch.object(main, "apri_audio_clip", return_value=clip),
        ):
            self.assertEqual(main._durata_audio_o_abort(Path("a.m4a")), 7.0)
        clip.close.assert_called_once_with()

    def test_close_che_solleva_non_cambia_la_durata(self) -> None:
        clip = mock.Mock(duration=7.0)
        clip.close.side_effect = RuntimeError("clip rotta")
        with (
            mock.patch.object(main, "durata_audio", side_effect=OSError("no header")),
            mock.patch.object(main, "apri_audio_clip", return_value=clip),
        ):
            self.assertEqual(main._durata_audio_o_abort(Path("a.m4a")), 7.0)

    def test_audio_illeggibile_abortisce_col_percorso(self) -> None:
        with (
            mock.patch.object(main, "durata_audio", side_effect=OSError("rotto")),
            mock.patch.object(main, "apri_audio_clip", side_effect=OSError("rotto")),
            mock.patch.object(main, "_abort", side_effect=SystemExit(1)) as abort,
            self.assertRaises(SystemExit),
        ):
            main._durata_audio_o_abort(Path("lezione.m4a"))
        self.assertIn("lezione.m4a", abort.call_args.args[0])


class TestVerificaDurataOutput(unittest.TestCase):
    def test_durata_ok(self) -> None:
        with (
            mock.patch.object(main, "durata_audio", return_value=10.0 + main.DEFAULT_VIDEO_BUFFER_SEC),
            self.assertLogs(main.log, level="INFO") as log,
        ):
            main._verifica_durata_output(Path("out.mp4"), 10.0)
        self.assertTrue(any("Verifica durata video OK" in r.getMessage() for r in log.records))

    def test_durata_diversa_avvisa(self) -> None:
        with (
            mock.patch.object(main, "durata_audio", return_value=1.0),
            self.assertLogs(main.log, level="WARNING") as log,
        ):
            main._verifica_durata_output(Path("out.mp4"), 10.0)
        self.assertTrue(any("possibili troncamenti" in r.getMessage() for r in log.records))

    def test_sonda_fallita_avvisa_senza_sollevare(self) -> None:
        with (
            mock.patch.object(main, "durata_audio", side_effect=OSError("no")),
            self.assertLogs(main.log, level="WARNING") as log,
        ):
            main._verifica_durata_output(Path("out.mp4"), 10.0)
        self.assertTrue(any("Impossibile verificare" in r.getMessage() for r in log.records))


class TestEseguiPreview(unittest.TestCase):
    def test_preview_salva_report_riepilogo_e_pulisce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = _args(output_video=str(Path(tmp) / "video.mp4"))
            report: dict[str, object] = {}
            note: dict[str, object] = {
                "anchors": {"anchored": 1, "transitions": 1, "unanchored_slides": []}
            }
            anteprime = {"1": str(Path(tmp) / "a.jpg")}
            dubbi = mock.Mock(return_value=[{"slide": 2}])
            with (
                mock.patch.object(main, "_save_sync_report") as save,
                mock.patch.object(main, "_write_boundary_previews") as pulisci,
                mock.patch.object(main, "_avvisa_verifica_non_eseguita") as avvisa,
                mock.patch.object(main, "_rimuovi_timeline_non_renderizzata") as rimuovi,
                mock.patch.object(main.pipeline_progress, "run_completata") as completata,
                mock.patch.object(main, "CACHE_DIR", Path(tmp)),
                mock.patch("riepilogo.scrivi_riepilogo") as scrivi,
            ):
                main._esegui_preview(
                    args,
                    durations=[4.0, 6.0],
                    slide_ids=[1, 2],
                    total_duration=10.0,
                    sync_report=report,
                    sync_notes=note,
                    anteprime=anteprime,
                    dubbi_annunci=dubbi,
                )

        dubbi.assert_called_once_with()
        self.assertIs(report["anteprima"], True)
        self.assertEqual(note["anchors"]["mentions_off"], [{"slide": 2}])  # type: ignore[index]
        save.assert_called_once_with(report)
        self.assertIs(scrivi.call_args.kwargs["dry_run"], True)
        self.assertEqual(scrivi.call_args.kwargs["anteprime"], anteprime)
        pulisci.assert_called_once_with(args.output_video, [], Path(tmp) / "review")
        avvisa.assert_called_once_with(args, "--preview")
        rimuovi.assert_called_once_with()
        completata.assert_called_once_with(Path(tmp))

    def test_preview_senza_ancore_non_tocca_mentions_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = _args(output_video=str(Path(tmp) / "video.mp4"))
            report: dict[str, object] = {}
            with (
                mock.patch.object(main, "_save_sync_report"),
                mock.patch.object(main, "_write_boundary_previews"),
                mock.patch.object(main, "_avvisa_verifica_non_eseguita"),
                mock.patch.object(main, "_rimuovi_timeline_non_renderizzata"),
                mock.patch.object(main.pipeline_progress, "run_completata"),
                mock.patch.object(main, "CACHE_DIR", Path(tmp)),
                mock.patch("riepilogo.scrivi_riepilogo"),
            ):
                main._esegui_preview(
                    args,
                    durations=[10.0],
                    slide_ids=[1],
                    total_duration=10.0,
                    sync_report=report,
                    sync_notes={},
                    anteprime=None,
                    dubbi_annunci=list,
                )
        self.assertEqual(report, {"anteprima": True})

    def test_preview_conserva_i_tempi_stampati(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = _args(output_video=str(Path(tmp) / "video.mp4"))
            with (
                mock.patch.object(main, "_save_sync_report"),
                mock.patch.object(main, "_write_boundary_previews"),
                mock.patch.object(main, "_avvisa_verifica_non_eseguita"),
                mock.patch.object(main, "_rimuovi_timeline_non_renderizzata"),
                mock.patch.object(main.pipeline_progress, "run_completata"),
                mock.patch.object(main, "CACHE_DIR", Path(tmp)),
                mock.patch("riepilogo.scrivi_riepilogo"),
                self.assertLogs(main.log, level="INFO") as log,
            ):
                main._esegui_preview(
                    args,
                    durations=[2.5, 7.5],
                    slide_ids=[1, 2],
                    total_duration=10.0,
                    sync_report={},
                    sync_notes={},
                    anteprime=None,
                    dubbi_annunci=list,
                )
        self.assertTrue(any("Slide  2:" in r.getMessage() for r in log.records))


if __name__ == "__main__":
    unittest.main()
