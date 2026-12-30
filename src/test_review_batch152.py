#!/usr/bin/env python3
"""Batch 152: capitoli incorporati nell'MP4 (ffmetadata), stessa fonte del .txt.

Verifica:
- `capitoli_da_sequenza` accumula gli inizi dalle durate (sequenza mostrata,
  con `--skip-slides` compreso) e usa i titoli come `capitoli_da_segmenti`;
- `capitoli_ffmetadata` produce il formato `;FFMETADATA1` con tempi in ms,
  escapa `= ; # \\`, scarta capitoli sporchi e chiude l'ultimo alla durata;
- l'impronta di riuso (`chiave_video`) cambia se cambiano i capitoli;
- il comando ffmpeg riceve il terzo input e `-map_chapters 2` solo quando ci
  sono capitoli, e `build_video` li passa al motore ffmpeg;
- con ffmpeg/ffprobe veri i capitoli si rileggono dal file prodotto.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from sottotitoli import (
    capitoli_da_sequenza,
    capitoli_ffmetadata,
    formatta_capitoli,
)
from video_riuso import chiave_video


class TestCapitoliSequenza(unittest.TestCase):
    def test_inizi_e_titoli(self) -> None:
        capitoli = capitoli_da_sequenza(
            [1, 2], [30.0, 40.0], {1: "Apertura", 2: "Tema"}
        )
        self.assertEqual(
            capitoli, [(0.0, "Slide 1 — Apertura"), (30.0, "Slide 2 — Tema")]
        )

    def test_senza_titoli_etichetta_generica(self) -> None:
        self.assertEqual(capitoli_da_sequenza([1], [10.0]), [(0.0, "Slide 1")])

    def test_slide_ripetuta_da_skip_slides_non_duplica(self) -> None:
        capitoli = capitoli_da_sequenza([1, 1, 2], [10.0, 10.0, 20.0], {1: "A", 2: "B"})
        self.assertEqual(
            capitoli, [(0.0, "Slide 1 — A"), (20.0, "Slide 2 — B")]
        )

    def test_formatta_capitoli_testo(self) -> None:
        testo = formatta_capitoli([(0.0, "Apertura"), (65.0, "Tema")])
        self.assertEqual(testo, "00:00 Apertura\n01:05 Tema\n")


class TestFfmetadata(unittest.TestCase):
    def test_formato_base(self) -> None:
        testo = capitoli_ffmetadata([(0.0, "Apertura"), (1.5, "Secondo")], 4.0)
        righe = testo.splitlines()
        self.assertEqual(righe[0], ";FFMETADATA1")
        self.assertEqual(righe[1], "[CHAPTER]")
        self.assertIn("TIMEBASE=1/1000", righe)
        self.assertIn("START=0", righe)
        self.assertIn("END=1500", righe)
        self.assertEqual(testo.count("[CHAPTER]"), 2)
        self.assertIn("START=1500", righe)
        self.assertIn("END=4000", righe)
        self.assertIn("title=Secondo", righe)

    def test_escaping_del_titolo(self) -> None:
        testo = capitoli_ffmetadata([(0.0, "Tema = uno; due #tre \\fine")], 5.0)
        self.assertIn("title=Tema \\= uno\\; due \\#tre \\\\fine", testo)

    def test_capitoli_sporchi_scartati_e_ordinati(self) -> None:
        capitoli = [
            (float("nan"), "rotto"),
            (-2.0, "negativo"),
            (9.0, "oltre la durata"),
            (2.0, "vuoto dopo"),
            (2.0, "  "),
            (1.0, "Primo"),
            (1.0, "Duplicato"),
            (3.0, "Terzo"),
        ]
        testo = capitoli_ffmetadata(capitoli, 5.0)
        self.assertEqual(testo.count("[CHAPTER]"), 3)
        self.assertIn("title=Primo", testo)
        self.assertNotIn("Duplicato", testo)
        self.assertNotIn("rotto", testo)
        self.assertNotIn("negativo", testo)
        self.assertIn("START=3000", testo)
        self.assertIn("END=5000", testo)

    def test_nessun_capitolo_valido(self) -> None:
        self.assertEqual(capitoli_ffmetadata([], 10.0), "")
        self.assertEqual(capitoli_ffmetadata([(0.0, "x")], 0.0), "")
        self.assertEqual(capitoli_ffmetadata([(0.0, "x")], float("nan")), "")
        self.assertEqual(capitoli_ffmetadata([(float("inf"), "x")], 10.0), "")


class TestChiaveConCapitoli(unittest.TestCase):
    def _base(self) -> dict[str, object]:
        return {
            "slide_files": [],
            "durations": [10.0],
            "audio_path": None,
            "fps": 5,
            "transition_duration": 0.0,
            "engine": "ffmpeg",
            "encoder": "libx264",
        }

    def test_capitoli_cambiano_l_impronta(self) -> None:
        base = self._base()
        senza = chiave_video(**base)  # type: ignore[arg-type]
        con = chiave_video(**base, capitoli=[(0.0, "A")])  # type: ignore[arg-type]
        altro_titolo = chiave_video(**base, capitoli=[(0.0, "B")])  # type: ignore[arg-type]
        altro_inizio = chiave_video(**base, capitoli=[(0.5, "A")])  # type: ignore[arg-type]
        self.assertNotEqual(senza, con)
        self.assertNotEqual(con, altro_titolo)
        self.assertNotEqual(con, altro_inizio)
        self.assertEqual(
            con, chiave_video(**base, capitoli=[(0.0, "A")])  # type: ignore[arg-type]
        )


class TestComandoFfmpeg(unittest.TestCase):
    def _comando(self, capitoli: object) -> dict[str, object]:
        import video

        visto: dict[str, object] = {}

        def finto(cmd: list[str], total: float) -> None:
            visto["cmd"] = list(cmd)
            ingressi = [i for i, a in enumerate(cmd) if a == "-i"]
            visto["ingressi"] = len(ingressi)
            if len(ingressi) >= 3:
                visto["ffmeta"] = Path(cmd[ingressi[2] + 1]).read_text(encoding="utf-8")
            Path(cmd[-1]).write_bytes(b"x" * 16)

        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = base / "s.png"
            Image.new("RGB", (64, 36), (10, 20, 30)).save(slide)
            audio = base / "a.wav"
            with wave.open(str(audio), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(b"\x00\x00" * 8000 * 2)
            with mock.patch.object(video, "_run_ffmpeg", side_effect=finto):
                video._build_video_ffmpeg(
                    [str(slide)],
                    [2.0],
                    audio,
                    base / "out.mp4",
                    5,
                    2,
                    capitoli=capitoli,  # type: ignore[arg-type]
                )
        return visto

    def test_con_capitoli_terzo_input_e_map_chapters(self) -> None:
        visto = self._comando([(0.0, "Uno"), (1.0, "Due")])
        cmd = visto["cmd"]
        assert isinstance(cmd, list)
        self.assertEqual(visto["ingressi"], 3)
        self.assertIn("-map_chapters", cmd)
        self.assertEqual(cmd[cmd.index("-map_chapters") + 1], "2")
        ffmeta = visto["ffmeta"]
        assert isinstance(ffmeta, str)
        self.assertTrue(ffmeta.startswith(";FFMETADATA1"))
        self.assertIn("title=Uno", ffmeta)
        self.assertIn("title=Due", ffmeta)

    def test_senza_capitoli_comando_invariato(self) -> None:
        visto = self._comando(None)
        cmd = visto["cmd"]
        assert isinstance(cmd, list)
        self.assertEqual(visto["ingressi"], 2)
        self.assertNotIn("-map_chapters", cmd)


class TestBuildVideoCapitoli(unittest.TestCase):
    def _file(self, base: Path) -> tuple[str, Path]:
        from PIL import Image

        slide = base / "s.png"
        Image.new("RGB", (64, 36), (10, 20, 30)).save(slide)
        audio = base / "a.wav"
        audio.write_bytes(b"finto")
        return str(slide), audio

    def test_ffmpeg_riceve_i_capitoli(self) -> None:
        import video

        with tempfile.TemporaryDirectory() as tmp:
            slide, audio = self._file(Path(tmp))
            with (
                mock.patch.object(video, "_build_video_ffmpeg") as ffm,
                mock.patch.object(video, "video_riutilizzabile", return_value=False),
                mock.patch.object(video, "segna_video"),
                mock.patch.object(video, "_salva_video_precedente"),
            ):
                video.build_video(
                    [slide], [1.0], audio, Path(tmp) / "out.mp4", engine="ffmpeg",
                    reuse=False, capitoli=[(0.0, "Intro")],
                )
            ffm.assert_called_once()
            self.assertEqual(ffm.call_args.kwargs["capitoli"], [(0.0, "Intro")])

    def test_moviepy_dichiara_che_i_capitoli_restano_nel_file(self) -> None:
        import video

        with tempfile.TemporaryDirectory() as tmp:
            slide, audio = self._file(Path(tmp))
            with (
                mock.patch.object(video, "_build_video_moviepy") as mov,
                mock.patch.object(video, "_build_video_ffmpeg") as ffm,
                mock.patch.object(video, "video_riutilizzabile", return_value=False),
                mock.patch.object(video, "segna_video"),
                mock.patch.object(video, "_salva_video_precedente"),
                self.assertLogs("slide2video", level="INFO") as logs,
            ):
                video.build_video(
                    [slide], [1.0], audio, Path(tmp) / "out.mp4", engine="moviepy",
                    reuse=False, capitoli=[(0.0, "Intro")],
                )
            mov.assert_called_once()
            ffm.assert_not_called()
        self.assertIn("MoviePy", "\n".join(str(r) for r in logs.output))


class TestCapitoliRealiConFfprobe(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe assenti")
    def test_i_capitoli_si_rileggono_dal_file(self) -> None:
        from PIL import Image

        import video

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = base / "s.png"
            Image.new("RGB", (160, 90), (40, 70, 20)).save(slide)
            audio = base / "a.wav"
            with wave.open(str(audio), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(b"\x00\x00" * 8000 * 2)
            out = base / "out.mp4"
            video._build_video_ffmpeg(
                [str(slide)], [2.0], audio, out, 5, 2,
                capitoli=[(0.0, "Apertura"), (1.0, "Tema = due; tre")],
            )
            esito = subprocess.run(
                ["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(out)],
                capture_output=True, text=True, check=False,
            )
        capitoli = json.loads(esito.stdout or "{}").get("chapters", [])
        self.assertEqual(len(capitoli), 2)
        self.assertEqual(capitoli[0]["tags"]["title"], "Apertura")
        self.assertEqual(capitoli[1]["tags"]["title"], "Tema = due; tre")
        self.assertAlmostEqual(float(capitoli[1]["start_time"]), 1.0, places=2)


class TestCapitoliDalVideo(unittest.TestCase):
    def test_titoli_dalle_slide(self) -> None:
        import pipeline_accessori

        capitoli = pipeline_accessori._capitoli_dal_video([1, 2], [30.0, 40.0], ["Apertura", "Tema"])
        self.assertEqual(
            capitoli, [(0.0, "Slide 1 — Apertura"), (30.0, "Slide 2 — Tema")]
        )

    def test_file_txt_e_capitoli_incorporati_coincidono(self) -> None:
        import pipeline_accessori

        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "v.mp4"
            pipeline_accessori._scrivi_file_accessori(video, [], [1, 2], [5.0, 5.0], ["A", "B"])
            testo = (Path(tmp) / "v.capitoli.txt").read_text(encoding="utf-8")
            capitoli = pipeline_accessori._capitoli_dal_video([1, 2], [5.0, 5.0], ["A", "B"])
        self.assertEqual(testo, formatta_capitoli(capitoli))
        self.assertTrue(capitoli_ffmetadata(capitoli, 10.0).startswith(";FFMETADATA1"))


class TestLinkTerminale(unittest.TestCase):
    def test_colori_spenti_resta_testo(self) -> None:
        import ui

        with mock.patch.object(ui, "colori_attivi", return_value=False):
            self.assertEqual(ui.link("video.mp4", Path("video.mp4")), "video.mp4")

    def test_terminale_vero_mette_osc8(self) -> None:
        import ui

        with mock.patch.object(ui, "colori_attivi", return_value=True):
            link = ui.link("il video", Path("cartella/video finale.mp4"))
        self.assertTrue(link.startswith("\033]8;;file://"))
        self.assertIn("video%20finale.mp4", link)
        self.assertIn("il video", link)
        self.assertTrue(link.endswith("\033]8;;\033\\"))

    def test_percorso_non_valido_resta_testo(self) -> None:
        import ui

        with (
            mock.patch.object(ui, "colori_attivi", return_value=True),
            mock.patch.object(Path, "resolve", side_effect=OSError("niente")),
        ):
            self.assertEqual(ui.link("x", Path("x")), "x")


if __name__ == "__main__":
    unittest.main()
