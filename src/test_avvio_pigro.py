#!/usr/bin/env python3
"""L'avvio non deve pagare quello che la run non usa.

Misurato con `-X importtime` su questa macchina: `import main` costava 2,99 s,
di cui 1,59 s di `fastembed` (con dentro `fastembed.image`: embedding di
IMMAGINI, che questa pipeline non usa) e 0,76 s di `moviepy`. Sono import che
servono solo se un vettore manca dalla cache (fastembed) o se il motore MoviePy
/ il ripiego WAV viene davvero usato (moviepy).

Qui si fissa il contratto:

- `fastembed` e `moviepy` NON si importano alla nascita dei moduli;
- i nomi restano raggiungibili e patchano come prima (`video.AudioFileClip`,
  `semantic_sync.TextEmbedding`), altrimenti la pigrizia diventerebbe un
  vincolo sui test invece di un risparmio;
- la durata dell'audio si legge da `ffmpeg -i`, senza aprire MoviePy.

Esegui con: python -m unittest test_avvio_pigro -v
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from unittest import mock

import semantic_sync
import video

SRC = Path(__file__).resolve().parent


def _import_a_livello_di_modulo(path: Path, modulo: str) -> list[int]:
    """Righe in cui `path` importa `modulo` FUORI da funzioni e TYPE_CHECKING.

    Un import dentro una funzione (o dentro `if TYPE_CHECKING`, che a runtime
    non esegue) non pesa sull'avvio: e' proprio la forma che vogliamo. Solo un
    `import` nel corpo del modulo torna a costare a ogni run.
    """
    albero = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    righe: list[int] = []
    for nodo in albero.body:
        if isinstance(nodo, ast.ImportFrom):
            if (nodo.module or "").split(".")[0] == modulo:
                righe.append(nodo.lineno)
        elif isinstance(nodo, ast.Import):
            for alias in nodo.names:
                if alias.name.split(".")[0] == modulo:
                    righe.append(nodo.lineno)
    return righe


class TestImportPigri(unittest.TestCase):
    """Nessun import pesante alla nascita dei moduli."""

    def test_semantic_sync_non_importa_fastembed(self) -> None:
        righe = _import_a_livello_di_modulo(SRC / "semantic_sync.py", "fastembed")
        self.assertEqual(
            righe,
            [],
            f"fastembed torna importato a livello di modulo (righe {righe}): "
            "sono 1,6 s su OGNI avvio, modello o non modello",
        )

    def test_video_non_importa_moviepy(self) -> None:
        righe = _import_a_livello_di_modulo(SRC / "video.py", "moviepy")
        self.assertEqual(
            righe,
            [],
            f"moviepy torna importato a livello di modulo (righe {righe}): "
            "0,76 s su ogni avvio, anche col motore ffmpeg",
        )

    def test_main_non_importa_moviepy(self) -> None:
        righe = _import_a_livello_di_modulo(SRC / "main.py", "moviepy")
        self.assertEqual(
            righe,
            [],
            f"moviepy torna importato a livello di modulo (righe {righe}): "
            "la durata audio ora la legge ffmpeg",
        )

    def test_la_scansione_guarda_il_corpo_del_modulo(self) -> None:
        """Senza questa rete un glob sbagliato renderebbe il test verde a vuoto.

        `semantic_sync.py` importa `numpy` in cima: se la funzione non vedesse
        nemmeno quello, i tre test sopra sarebbero decorativi.
        """
        self.assertNotEqual(_import_a_livello_di_modulo(SRC / "semantic_sync.py", "numpy"), [])


class TestNomiAncoraRaggiungibili(unittest.TestCase):
    """La pigrizia non deve rompere `patch.object(video, "AudioFileClip", ...)`."""

    def test_moviepy_rispetta_il_patch(self) -> None:
        finta = mock.Mock()
        with mock.patch.object(video, "AudioFileClip", finta):
            self.assertIs(video._moviepy("AudioFileClip"), finta)
            self.assertIs(video.AudioFileClip, finta)

    def test_moviepy_si_importa_al_primo_uso_vero(self) -> None:
        """Svuotando i nomi, `_moviepy` importa la libreria e li riempie."""
        with (
            mock.patch.object(video, "AudioFileClip", None),
            mock.patch.object(video, "ImageClip", None),
            mock.patch.object(video, "concatenate_videoclips", None),
        ):
            classe = video._moviepy("AudioFileClip")
            self.assertTrue(callable(classe))

    def test_nome_sconosciuto_resta_un_errore(self) -> None:
        with self.assertRaises(AttributeError):
            getattr(video, "nome_che_non_esiste")  # noqa: B009 - e' il punto del test

    def test_text_embedding_rispetta_il_patch(self) -> None:
        finta = mock.Mock()
        with mock.patch("semantic_sync.TextEmbedding", finta):
            self.assertIs(semantic_sync._text_embedding(), finta)

    def test_text_embedding_non_ritenta_se_fastembed_manca(self) -> None:
        with (
            mock.patch.dict(semantic_sync.__dict__, {"TextEmbedding": None}),
            mock.patch.object(semantic_sync, "_HAS_FASTEMBED", False),
        ):
            self.assertIsNone(semantic_sync._text_embedding())


class TestDurataAudio(unittest.TestCase):
    """La durata si legge dall'header di `ffmpeg -i`, senza aprire MoviePy.

    `AudioFileClip` costava l'import della libreria (0,76 s) piu' un lettore
    aperto per leggere un solo numero. Il valore e' lo stesso: `Duration:`
    nell'output di ffmpeg, che e' la sorgente da cui MoviePy lo prendeva.
    """

    @staticmethod
    def _ffmpeg(stderr: str) -> mock.Mock:
        return mock.Mock(returncode=1, stdout="", stderr=stderr)

    def test_legge_la_durata_dall_header(self) -> None:
        uscita = self._ffmpeg(
            "  Duration: 00:16:24.00, start: 0.000000, bitrate: 96 kb/s\n"
            "  Stream #0:1: Audio: aac (LC), 44100 Hz, stereo"
        )
        with mock.patch.object(video.subprocess, "run", return_value=uscita):
            self.assertAlmostEqual(video.durata_audio("podcast.m4a"), 984.0)

    def test_accetta_anche_la_virgola_decimale(self) -> None:
        """Alcune build di ffmpeg scrivono `00:01:02,50` invece del punto."""
        uscita = self._ffmpeg("Duration: 00:01:02,50\nStream #0:1: Audio: mp3")
        with mock.patch.object(video.subprocess, "run", return_value=uscita):
            self.assertAlmostEqual(video.durata_audio("a.mp3"), 62.5)

    def test_file_senza_traccia_audio_lo_dice(self) -> None:
        """Un MP4 solo video ha una `Duration:`: senza il controllo passerebbe."""
        uscita = self._ffmpeg(
            "  Duration: 00:00:10.00\n  Stream #0:0: Video: h264 (High)"
        )
        with (
            mock.patch.object(video.subprocess, "run", return_value=uscita),
            self.assertRaises(RuntimeError) as ctx,
        ):
            video.durata_audio("video.mp4")
        self.assertIn("non contiene una traccia audio", str(ctx.exception))

    def test_durata_illeggibile_e_un_errore(self) -> None:
        uscita = self._ffmpeg("Stream #0:1: Audio: aac")
        with (
            mock.patch.object(video.subprocess, "run", return_value=uscita),
            self.assertRaises(RuntimeError),
        ):
            video.durata_audio("x.m4a")

    def test_ffmpeg_assente_non_esplode_nella_sonda(self) -> None:
        """`_info_ffmpeg` risponde "non lo so" e il chiamante ripiega."""
        with mock.patch.object(video.subprocess, "run", side_effect=OSError("no ffmpeg")):
            self.assertEqual(video._info_ffmpeg(Path("x.m4a")), (None, True))
        with (
            mock.patch.object(video.subprocess, "run", side_effect=OSError("no ffmpeg")),
            self.assertRaises(RuntimeError),
        ):
            video.durata_audio("x.m4a")

    def test_la_traccia_audio_usa_la_stessa_sonda(self) -> None:
        """Un solo `ffmpeg -i`, non due: la durata e la traccia vengono insieme."""
        uscita = self._ffmpeg("Duration: 00:00:05.00\nStream #0:1: Audio: aac")
        with mock.patch.object(video.subprocess, "run", return_value=uscita) as sonda:
            self.assertTrue(video._ha_traccia_audio(Path("a.m4a")))
        self.assertEqual(sonda.call_count, 1)
