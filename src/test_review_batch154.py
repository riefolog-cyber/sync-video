#!/usr/bin/env python3
"""Batch 154: sottotitoli incorporati nell'MP4 (traccia mov_text).

Verifica:
- `codice_lingua_sottotitoli` traduce `--lang` nel tag ISO 639-2 (``ita`` di
  default) e `pipeline_accessori._sottotitoli_dal_video` e' la stessa fonte del file `.srt`;
- l'impronta di riuso cambia se cambia il testo dei sottotitoli;
- il comando ffmpeg riceve il file SRT come input, `-c:s mov_text` e il tag
  lingua, con l'indice giusto anche insieme ai capitoli;
- con ffmpeg/ffprobe veri la traccia sottotitoli si rilegge dal file prodotto.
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

import pipeline_accessori
import video
from sottotitoli import codice_lingua_sottotitoli, srt_da_parole
from video_riuso import chiave_video


class TestCodiceLingua(unittest.TestCase):
    def test_case(self) -> None:
        self.assertEqual(codice_lingua_sottotitoli("it"), "ita")
        self.assertEqual(codice_lingua_sottotitoli("ita+eng"), "ita")
        self.assertEqual(codice_lingua_sottotitoli("en"), "eng")
        self.assertEqual(codice_lingua_sottotitoli("eng"), "eng")
        self.assertEqual(codice_lingua_sottotitoli("auto"), "ita")
        self.assertEqual(codice_lingua_sottotitoli(""), "ita")
        self.assertEqual(codice_lingua_sottotitoli("??"), "ita")

    def test_main_lingua_da_args(self) -> None:
        self.assertEqual(pipeline_accessori._lingua_sottotitoli("it"), "ita")
        self.assertEqual(pipeline_accessori._lingua_sottotitoli(None), "ita")


class TestSottotitoliDalVideo(unittest.TestCase):
    def test_stessa_fonte_del_file_srt(self) -> None:
        parole = [
            {"word": " Ciao", "start": 0.0, "end": 0.4},
            {"word": " mondo", "start": 0.5, "end": 0.9},
        ]
        atteso = srt_da_parole(parole, durata=25.0)
        self.assertEqual(pipeline_accessori._sottotitoli_dal_video(parole, [10.0, 15.0]), atteso)
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "v.mp4"
            pipeline_accessori._scrivi_file_accessori(video_path, parole, [1, 2], [10.0, 15.0], ["A", "B"])
            scritto = (Path(tmp) / "v.srt").read_text(encoding="utf-8")
        self.assertEqual(scritto, atteso)


class TestChiaveConSottotitoli(unittest.TestCase):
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

    def test_sottotitoli_cambiano_l_impronta(self) -> None:
        base = self._base()
        senza = chiave_video(**base)  # type: ignore[arg-type]
        con = chiave_video(**base, sottotitoli="1\n00:00:00,000 --> 00:00:01,000\nA\n")  # type: ignore[arg-type]
        altro = chiave_video(**base, sottotitoli="1\n00:00:00,000 --> 00:00:01,000\nB\n")  # type: ignore[arg-type]
        self.assertNotEqual(senza, con)
        self.assertNotEqual(con, altro)
        self.assertEqual(
            con,
            chiave_video(**base, sottotitoli="1\n00:00:00,000 --> 00:00:01,000\nA\n"),  # type: ignore[arg-type]
        )


class TestComandoSottotitoli(unittest.TestCase):
    SRT = "1\n00:00:00,000 --> 00:00:01,000\nCiao mondo\n"

    def _comando(self, **kw: object) -> dict[str, object]:
        visto: dict[str, object] = {}

        def finto(cmd: list[str], total: float) -> None:
            visto["cmd"] = list(cmd)
            ingressi = [i for i, a in enumerate(cmd) if a == "-i"]
            visto["ingressi"] = [cmd[i + 1] for i in ingressi]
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
                    [str(slide)], [2.0], audio, base / "out.mp4", 5, 2, **kw  # type: ignore[arg-type]
                )
        return visto

    def test_solo_sottotitoli_ingresso_due_e_mov_text(self) -> None:
        visto = self._comando(sottotitoli=self.SRT, lingua_sottotitoli="eng")
        cmd = visto["cmd"]
        assert isinstance(cmd, list)
        self.assertIn("-c:s", cmd)
        self.assertEqual(cmd[cmd.index("-c:s") + 1], "mov_text")
        mappe = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"]
        self.assertIn("2:s:0", mappe)
        self.assertEqual(cmd[cmd.index("-metadata:s:s:0") + 1], "language=eng")
        ingressi = visto["ingressi"]
        assert isinstance(ingressi, list)
        self.assertTrue(str(ingressi[2]).endswith("sottotitoli.srt"))

    def test_capitoli_e_sottotitoli_indice_tre(self) -> None:
        visto = self._comando(
            capitoli=[(0.0, "Apertura")], sottotitoli=self.SRT, lingua_sottotitoli="ita"
        )
        cmd = visto["cmd"]
        assert isinstance(cmd, list)
        self.assertEqual(cmd[cmd.index("-map_chapters") + 1], "2")
        mappe = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"]
        self.assertIn("3:s:0", mappe)
        self.assertIn("0:v:0", mappe)

    def test_senza_sottotitoli_nessun_mov_text(self) -> None:
        visto = self._comando()
        cmd = visto["cmd"]
        assert isinstance(cmd, list)
        self.assertNotIn("mov_text", cmd)
        self.assertNotIn("-metadata:s:s:0", cmd)


class TestBuildVideoSottotitoli(unittest.TestCase):
    def test_ffmpeg_riceve_testo_e_lingua(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slide = base / "s.png"
            Image.new("RGB", (64, 36), (10, 20, 30)).save(slide)
            audio = base / "a.wav"
            audio.write_bytes(b"finto")
            with (
                mock.patch.object(video, "_build_video_ffmpeg") as ffm,
                mock.patch.object(video, "video_riutilizzabile", return_value=False),
                mock.patch.object(video, "segna_video"),
                mock.patch.object(video, "_salva_video_precedente"),
            ):
                video.build_video(
                    [str(slide)], [1.0], audio, base / "out.mp4", engine="ffmpeg",
                    reuse=False, sottotitoli="srt", lingua_sottotitoli="eng",
                )
            kwargs = ffm.call_args.kwargs
            self.assertEqual(kwargs["sottotitoli"], "srt")
            self.assertEqual(kwargs["lingua_sottotitoli"], "eng")


class TestSottotitoliRealiConFfprobe(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe assenti")
    def test_traccia_sottotitoli_nel_file(self) -> None:
        from PIL import Image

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
                sottotitoli="1\n00:00:00,000 --> 00:00:01,000\nCiao mondo\n",
                lingua_sottotitoli="ita",
            )
            esito = subprocess.run(
                ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)],
                capture_output=True, text=True, check=False,
            )
        flussi = json.loads(esito.stdout or "{}").get("streams", [])
        sub = [s for s in flussi if s.get("codec_type") == "subtitle"]
        self.assertEqual(len(sub), 1)
        self.assertEqual(sub[0].get("codec_name"), "mov_text")
        self.assertEqual(sub[0].get("tags", {}).get("language"), "ita")


if __name__ == "__main__":
    unittest.main()
