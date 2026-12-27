#!/usr/bin/env python3
"""
Test unitari per il modulo video (motore ffmpeg concat demuxer + dispatch).

Esegui con: python -m unittest test_video -v
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

from PIL import Image, UnidentifiedImageError

import video
from video import (
    _build_video_ffmpeg,
    _canvas_size,
    _compose_sheet,
    _concat_quote,
    _extract_frame,
    _extract_frames_batch,
    _fitted_size_from_size,
    _frame_tmp,
    _letterbox,
    _letterbox_references,
    _open_slide_retry,
    _prepare_slides_for_concat,
    _reference_matrix,
    _run_ffmpeg,
    _similarities,
    _write_concat_file,
    boundary_review_sheet,
    build_video,
    frame_consistency_check,
    image_similarity,
)


class _FakeStdout:
    """Iterabile simile a proc.stdout per mockare Popen."""

    def __init__(self, lines: list[str]):
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)

    def close(self) -> None:
        pass


def _fake_popen(returncode: int, lines: list[str]) -> MagicMock:
    proc = MagicMock()
    proc.stdout = _FakeStdout(lines)
    proc.wait.return_value = returncode
    return proc


def _righe_encoding(finto_log: MagicMock) -> list[str]:
    """Quello che l'utente legge in console: le righe `Encoding: N%` loggate.

    `_run_ffmpeg` logga i passi del progresso con
    ``log.info("   Encoding: %d%%", pct)`` e il 100% con un argomento solo:
    qui si normalizzano le due forme, altrimenti l'asserzione dovrebbe
    conoscere la forma del formato invece del testo prodotto.
    """
    righe = []
    for chiamata in finto_log.info.call_args_list:
        testo = str(chiamata.args[0])
        if len(chiamata.args) > 1:
            testo = testo % chiamata.args[1:]
        righe.append(testo)
    return righe


class TestConcatQuote(unittest.TestCase):
    def test_windows_path_converted_to_slashes(self):
        quoted = _concat_quote(Path(r"C:\tmp\slide 1.png"))
        self.assertTrue(quoted.startswith("'"))
        self.assertTrue(quoted.endswith("'"))
        self.assertNotIn("\\", quoted)

    def test_apostrophe_escaped(self):
        quoted = _concat_quote(Path("/tmp/it's.png"))
        self.assertIn("'\\''", quoted)


class TestWriteConcatFile(unittest.TestCase):
    def test_entries_and_last_file_repeated(self):
        entries = [(Path("/tmp/a.png"), 1.5), (Path("/tmp/b.png"), 2.0)]
        with tempfile.TemporaryDirectory() as td:
            list_path = Path(td) / "concat.txt"
            _write_concat_file(entries, list_path)
            lines = list_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "ffconcat version 1.0")
        # 2 entry x 2 righe + ripetizione finale
        self.assertEqual(len(lines), 6)
        self.assertIn("duration 1.500000", lines)
        self.assertIn("duration 2.000000", lines)
        self.assertEqual(lines[-1], lines[-3])  # ultimo file ripetuto senza duration
        self.assertNotIn("duration", lines[-1])

    def test_non_positive_duration_diventa_un_frame(self):
        # Una slide incastrata fra due ancore puo' avere durata zero: il
        # percorso MoviePy la tollera, e anche ffmpeg deve farlo (un frame in
        # piu' e' meglio di un video intero non prodotto).
        entries = [(Path("/tmp/a.png"), 0.0)]
        with tempfile.TemporaryDirectory() as td:
            list_path = Path(td) / "concat.txt"
            _write_concat_file(entries, list_path, fps=5)
            lines = list_path.read_text(encoding="utf-8").splitlines()
        self.assertIn("duration 0.200000", lines)


class TestPrepareSlides(unittest.TestCase):
    def test_uniform_canvas_for_mixed_sizes(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            small = td_path / "small.png"
            big = td_path / "big.png"
            Image.new("RGB", (320, 200), (255, 0, 0)).save(small)
            Image.new("RGB", (640, 480), (0, 255, 0)).save(big)

            out_dir = td_path / "out"
            out_dir.mkdir()
            prepared = _prepare_slides_for_concat([str(small), str(big)], out_dir)

            self.assertEqual(len(prepared), 2)
            sizes = set()
            for p in prepared:
                with Image.open(p) as img:
                    sizes.add(img.size)
            # Tutti i segmenti devono avere la STESSA risoluzione (canvas unico)
            self.assertEqual(len(sizes), 1)
            # Il canvas è la slide adattata più grande (640x480, già pari)
            self.assertEqual(sizes.pop(), (640, 480))

    def test_letterbox_references_match_what_the_encoder_produces(self):
        """La reference della verifica deve essere IDENTICA all'output dell'encoder.

        Prima le reference erano i PNG originali, mentre il frame estratto dal
        video aveva il letterbox: su una slide 4:3 in un deck 16:9 la
        similarità scendeva a -0.55 contro una soglia di 0.85, cioè ogni
        segmento non allineato al canvas finiva fra i mismatches e la
        riparazione automatica spostava il confine su rumore.
        """
        from PIL import Image, ImageDraw

        def slide(size, color):
            # Contenuto non uniforme: su un'immagine a colore piatto il vettore
            # di _gray_vector ha norma zero e image_similarity restituisce 0.0
            # per definizione, quindi il confronto non significherebbe nulla.
            img = Image.new("RGB", size, (245, 245, 245))
            d = ImageDraw.Draw(img)
            d.rectangle([size[0] // 8, size[1] // 8, size[0] * 7 // 8, size[1] * 7 // 8], fill=color)
            return img

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            wide = td_path / "wide.png"
            four_three = td_path / "four_three.png"
            slide((1920, 1080), (40, 80, 180)).save(wide)
            slide((1024, 768), (200, 60, 40)).save(four_three)
            slides = [str(wide), str(four_three)]

            prepared = _prepare_slides_for_concat(slides, td_path / "enc")
            refs = _letterbox_references(slides, td_path / "ref")
            self.assertIsNotNone(refs)
            assert refs is not None
            self.assertEqual(len(refs), len(prepared))

            # Ogni reference deve corrispondere a ciò che l'encoder mette nel
            # video: è la condizione perché il confronto valga. La soglia è
            # 0.999 e non 1.0 perché il vettore è float32 (norma e prodotto
            # accumulano errore di arrotondamento).
            for enc, ref in zip(prepared, refs, strict=True):
                self.assertGreaterEqual(image_similarity(enc, ref), 0.999)
                with Image.open(enc) as a, Image.open(ref) as b:
                    self.assertEqual(a.size, b.size)

    def test_letterbox_references_survive_unreadable_slide(self):
        """Una slide rotta non azzera la verifica delle altre.

        Prestava un reference nero (vettore nullo -> similarita' 0.0) e
        segnalava l'indice: il chiamante controlla il resto del deck e dichiara
        il controllo incompleto invece di dire "checked=0" per tutto.
        """
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            good = td_path / "good.png"
            img = _half_image(320, 200, vertical=True).convert("RGB")
            img.save(good)
            non_letta: list[int] = []
            with patch("video.time.sleep"):  # retry senza 4.5s di attesa
                refs = _letterbox_references(
                    [str(good), str(td_path / "no.png")],
                    td_path / "ref",
                    unreadable_out=non_letta,
                )
            self.assertEqual(len(refs), 2)
            self.assertEqual(non_letta, [1])
            sims = _similarities(refs[0], _reference_matrix(refs))
            self.assertGreater(float(sims[0]), 0.99)
            self.assertAlmostEqual(float(sims[1]), 0.0, places=6)


class TestExtractFrame(unittest.TestCase):
    """Un frame non va dato per buono solo perché il file esiste.

    ffmpeg puo' uscire con errore DOPO aver scritto un file parziale: senza il
    controllo del codice di uscita quel file passava il test "esiste ed e' non
    vuoto" e veniva confrontato con le slide come se fosse il frame giusto.
    """

    def test_ritorno_di_errore_scarta_il_file_parziale(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "frame.png"
            out.write_bytes(b"parziale")
            finto = MagicMock(returncode=1, stderr=b"Invalid data found")
            with patch("video.subprocess.run", return_value=finto):
                self.assertFalse(_extract_frame(tmp / "video.mp4", 1.0, out))
            self.assertFalse(out.exists(), "il file parziale deve essere rimosso")

    def test_uscita_zero_ma_file_mancante(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            finto = MagicMock(returncode=0, stderr=b"")
            with patch("video.subprocess.run", return_value=finto):
                self.assertFalse(_extract_frame(tmp / "video.mp4", 1.0, tmp / "frame.png"))
            self.assertFalse(_frame_tmp(tmp / "frame.png").exists())

    def test_timeout_non_lascia_frame_parziale(self):
        # Il vecchio codice faceva l'unlink solo nel ramo returncode != 0:
        # timeout e OSError lasciavano un PNG troncato che la verifica
        # accettava come frame vero.
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "frame.png"

            def scade(cmd, *args, **kwargs):
                Path(cmd[-1]).write_bytes(b"parziale")
                raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=60)

            with patch("video.subprocess.run", side_effect=scade):
                self.assertFalse(_extract_frame(tmp / "video.mp4", 1.0, out))
            self.assertFalse(out.exists())
            self.assertFalse(_frame_tmp(out).exists())

    def test_oserror_non_lascia_frame_parziale(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "frame.png"

            def fallisce(*args, **kwargs):
                raise OSError("ffmpeg non eseguibile")

            with patch("video.subprocess.run", side_effect=fallisce):
                self.assertFalse(_extract_frame(tmp / "video.mp4", 1.0, out))
            self.assertFalse(out.exists())
            self.assertFalse(_frame_tmp(out).exists())


class TestRunFfmpeg(unittest.TestCase):
    def test_success_with_progress(self):
        """Il progresso arriva a passi interi e il 100% solo a fine corsa."""
        lines = [
            "out_time=00:00:05.000000",
            "out_time=00:00:10.000000",
            "progress=end",
        ]
        with (
            patch("video.subprocess.Popen", return_value=_fake_popen(0, lines)),
            patch("video.log") as finto_log,
        ):
            _run_ffmpeg(["ffmpeg"], 10.0)
        # 5s su 10 = 50%; il 100% non si stampa durante il loop (ffmpeg puo'
        # morire nel muxing): compare solo dopo l'uscita pulita del processo.
        self.assertEqual(_righe_encoding(finto_log), ["   Encoding: 50%", "   Encoding: 100%"])

    def test_failure_raises_runtime_error_with_output(self):
        lines = ["out_time=00:00:01.000000", "Conversion failed!"]
        with (
            patch("video.subprocess.Popen", return_value=_fake_popen(1, lines)),
            self.assertRaises(RuntimeError) as ctx,
        ):
            _run_ffmpeg(["ffmpeg"], 10.0)
        self.assertIn("exit code 1", str(ctx.exception))
        self.assertIn("Conversion failed!", str(ctx.exception))

    def test_malformed_time_line_ignored(self):
        """Un `out_time` illeggibile non deve produrre percentuali inventate."""
        lines = ["out_time=not-a-time", "progress=end"]
        with (
            patch("video.subprocess.Popen", return_value=_fake_popen(0, lines)),
            patch("video.log") as finto_log,
        ):
            _run_ffmpeg(["ffmpeg"], 10.0)
        # Nessun passo intermedio: resta solo il 100% dell'uscita pulita.
        self.assertEqual(_righe_encoding(finto_log), ["   Encoding: 100%"])

    def test_progress_lines_non_mascherano_l_errore(self):
        """Le righe key=value del progresso non devono invadere la coda d'errore."""
        lines = [
            "frame=1",
            "fps=0.00",
            "bitrate=0.0kbits/s",
            "total_size=0",
            "out_time=00:00:01.000000",
            "dup_frames=0",
            "drop_frames=0",
            "speed=0.10x",
            "progress=continue",
            "stream_0_0_q=28.0",
            "Conversion failed!",
        ]
        with (
            patch("video.subprocess.Popen", return_value=_fake_popen(1, lines)),
            self.assertRaises(RuntimeError) as ctx,
        ):
            _run_ffmpeg(["ffmpeg"], 10.0)
        messaggio = str(ctx.exception)
        self.assertIn("Conversion failed!", messaggio)
        self.assertNotIn("frame=", messaggio)
        self.assertNotIn("stream_0_0_q=", messaggio)


class TestBuildVideoFfmpeg(unittest.TestCase):
    def test_missing_audio_raises(self):
        with self.assertRaises(FileNotFoundError):
            _build_video_ffmpeg(["s.png"], [1.0], Path("inesistente.m4a"), Path("out.mp4"), 5, 4)

    def test_invokes_ffmpeg_with_concat_and_audio(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            slide = td_path / "slide.png"
            Image.new("RGB", (64, 32), (10, 20, 30)).save(slide)
            audio = td_path / "audio.m4a"
            audio.write_bytes(b"\x00" * 16)
            out = td_path / "video_finale.mp4"

            captured: dict = {}

            def fake_run(cmd, total):
                captured["cmd"] = cmd
                captured["total"] = total
                # Il file concat esiste SOLO durante la TemporaryDirectory:
                # leggerne il contenuto qui dentro (dopo viene cancellata).
                concat_arg = cmd[cmd.index("-i") + 1]
                captured["concat_text"] = Path(concat_arg).read_text(encoding="utf-8")
                # ffmpeg scrive sul temporaneo: il codice lo rinomina a successo.
                Path(cmd[-1]).write_bytes(b"video finto")

            with patch("video._run_ffmpeg", side_effect=fake_run):
                _build_video_ffmpeg([str(slide)], [3.5], audio, out, 5, 4)

            cmd = captured["cmd"]
            self.assertEqual(cmd[0], "ffmpeg")
            self.assertIn("concat", cmd)
            self.assertIn(str(audio), cmd)
            # Temporaneo UNICO: due run non devono condividere lo stesso nome.
            self.assertTrue(cmd[-1].endswith(".tmp.mp4"))
            self.assertNotEqual(cmd[-1], str(out))
            self.assertTrue(out.exists())
            self.assertFalse(any(td_path.glob("*.tmp.mp4")))
            self.assertEqual(captured["total"], 3.5)
            # Il file ffconcat contiene l'ultima slide ripetuta senza duration
            lines = captured["concat_text"].splitlines()
            self.assertEqual(lines[0], "ffconcat version 1.0")
            self.assertIn("duration 3.500000", lines)
            self.assertNotIn("duration", lines[-1])

    def test_encoding_fallito_non_lascia_mp4_parziale(self):
        """Se tutti i tentativi falliscono, il nome buono resta pulito.

        ffmpeg scriveva direttamente in output_path: un errore a meta' lasciava
        un MP4 corrotto col nome finale, che il riuso della run successiva
        poteva considerare valido.
        """
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            slide = td_path / "slide.png"
            Image.new("RGB", (64, 32), (10, 20, 30)).save(slide)
            audio = td_path / "audio.m4a"
            audio.write_bytes(b"\x00" * 16)
            out = td_path / "video_finale.mp4"
            out.write_bytes(b"video buono della run precedente")
            tentativi: list[str] = []

            def fake_run(cmd, total):
                tentativi.append(cmd[-1])
                Path(cmd[-1]).write_bytes(b"parziale")  # ffmpeg interrotto
                raise RuntimeError("Encoding interrotto")

            with patch("video._run_ffmpeg", side_effect=fake_run), self.assertRaises(RuntimeError):
                _build_video_ffmpeg([str(slide)], [1.0], audio, out, 5, 4)

            self.assertFalse(any(td_path.glob("*.tmp.mp4")))
            self.assertEqual(out.read_bytes(), b"video buono della run precedente")
            self.assertGreaterEqual(len(tentativi), 2)

    def test_encoder_out_riporta_il_ripiego_effettivo(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            slide = td_path / "slide.png"
            Image.new("RGB", (64, 32), (10, 20, 30)).save(slide)
            audio = td_path / "audio.m4a"
            audio.write_bytes(b"\x00" * 16)
            out = td_path / "video.mp4"
            sequenza = iter([RuntimeError("no"), RuntimeError("no"), RuntimeError("no"), None])

            def fake_run(cmd, total):
                esito = next(sequenza)
                if isinstance(esito, Exception):
                    raise esito
                Path(cmd[-1]).write_bytes(b"video finto")

            encoder_out: list[str] = []
            with patch("video._run_ffmpeg", side_effect=fake_run):
                _build_video_ffmpeg(
                    [str(slide)], [1.0], audio, out, 5, 4,
                    encoder="h264_nvenc", encoder_out=encoder_out,
                )
            self.assertEqual(encoder_out[-1], "libx264")
            self.assertIn("h264_nvenc", encoder_out)

    def test_ripristina_backup_se_output_scomparso(self):
        """Dopo un fallimento il video buono torna al suo nome, se serve."""
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            slide = td_path / "slide.png"
            Image.new("RGB", (64, 32), (10, 20, 30)).save(slide)
            audio = td_path / "audio.m4a"
            audio.write_bytes(b"\x00" * 16)
            out = td_path / "video.mp4"
            backup = out.with_name("video (precedente).mp4")
            backup.write_bytes(b"video buono")

            def fake_run(cmd, total):
                raise RuntimeError("Encoding interrotto")

            with patch("video._run_ffmpeg", side_effect=fake_run), self.assertRaises(RuntimeError):
                _build_video_ffmpeg([str(slide)], [1.0], audio, out, 5, 4)
            self.assertEqual(out.read_bytes(), b"video buono")

    def test_replace_fallito_non_ricodifica_e_ripristina(self) -> None:
        """La sostituzione e' un passo distinto dall'encoding.

        Se `os.replace` fallisce (destinazione aperta da un altro programma,
        ACL) il video e' gia' pronto sul temporaneo: il vecchio codice lo
        leggeva come "encoding fallito" e ricodificava per minuti un video
        gia' fatto. Qui: un solo tentativo, temporaneo rimosso, video buono
        riportato al suo nome.
        """
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            slide = td_path / "slide.png"
            Image.new("RGB", (64, 32), (10, 20, 30)).save(slide)
            audio = td_path / "audio.m4a"
            audio.write_bytes(b"\x00" * 16)
            out = td_path / "video.mp4"
            backup = out.with_name("video (precedente).mp4")
            backup.write_bytes(b"video buono")
            tentativi: list[str] = []

            def fake_run(cmd, total):
                tentativi.append(cmd[-1])
                Path(cmd[-1]).write_bytes(b"video finto")

            with (
                patch("video._run_ffmpeg", side_effect=fake_run),
                patch("video.os.replace", side_effect=OSError(13, "Permission denied")),
                self.assertRaises(RuntimeError) as ctx,
            ):
                _build_video_ffmpeg([str(slide)], [1.0], audio, out, 5, 4)
            self.assertIn("Impossibile sostituire il video finale", str(ctx.exception))
            self.assertEqual(len(tentativi), 1, "un replace fallito non deve far ricodificare")
            self.assertFalse(any(td_path.glob("*.tmp.mp4")))
            self.assertEqual(out.read_bytes(), b"video buono")

class TestBuildVideoDispatch(unittest.TestCase):
    SLIDES: ClassVar[list[str]] = ["a.png", "b.png"]
    DURATIONS: ClassVar[list[float]] = [10.0, 10.0]

    def test_validation_empty(self):
        with self.assertRaises(ValueError):
            build_video([], [], "audio.m4a", Path("out.mp4"))

    def test_validation_length_mismatch(self):
        with self.assertRaises(ValueError):
            build_video(self.SLIDES, [10.0], "audio.m4a", Path("out.mp4"))

    def test_marca_riuso_salva_l_ultimo_encoder_non_il_primo(self):
        """Con ripiego GPU->CPU la marca deve dire libx264, non h264_nvenc.

        `_build_video_ffmpeg` accoda OGNI tentativo in encoder_out: l'encoder
        effettivo e' l'ultimo. Prendere il primo faceva mentire il riepilogo
        a ogni riuso del video.
        """
        import video_riuso
        from video import chiave_video

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            slide = td_path / "slide.png"
            Image.new("RGB", (64, 32), (10, 20, 30)).save(slide)
            audio = td_path / "audio.m4a"
            audio.write_bytes(b"\x00" * 16)
            out = td_path / "video.mp4"

            def finto(slides, durations, audio_path, output_path, fps, threads, **kw):
                Path(output_path).write_bytes(b"video finto")
                encoder_out = kw.get("encoder_out")
                if encoder_out is not None:
                    encoder_out.extend(["h264_nvenc", "libx264"])

            with (
                patch("video._build_video_ffmpeg", side_effect=finto),
                patch.object(video_riuso, "CACHE_DIR", td_path),
            ):
                build_video(
                    [str(slide)], [1.0], str(audio), out, 5, 4,
                    encoder="h264_nvenc", reuse=False, encoder_out=[],
                )
                out_enc: list[str] = ["h264_nvenc"]
                chiave = chiave_video(
                    [str(slide)], [1.0], audio, 5, 0.0, "ffmpeg", "h264_nvenc", 4
                )
                self.assertTrue(
                    video_riuso.video_riutilizzabile(
                        out, chiave, cache_dir=td_path, encoder_out=out_enc
                    )
                )
        self.assertEqual(out_enc, ["libx264"])

    def test_transitions_force_moviepy(self):
        with patch("video._build_video_moviepy") as mov, patch("video._build_video_ffmpeg") as ffm:
            build_video(
                self.SLIDES,
                self.DURATIONS,
                "audio.m4a",
                Path("out.mp4"),
                transition_duration=0.5,
                engine="ffmpeg",
            )
        mov.assert_called_once()
        ffm.assert_not_called()
        # Ultima durata = 10.0 + buffer 3.0 + compensazione transizioni 0.5 * (2-1) = 13.5
        args = mov.call_args.args
        self.assertAlmostEqual(args[1][-1], 10.0 + 3.0 + 0.5, places=6)

    def test_engine_moviepy_explicit(self):
        with patch("video._build_video_moviepy") as mov, patch("video._build_video_ffmpeg") as ffm:
            build_video(self.SLIDES, self.DURATIONS, "audio.m4a", Path("out.mp4"), engine="moviepy")
        mov.assert_called_once()
        ffm.assert_not_called()

    def test_engine_ffmpeg_with_path(self):
        with patch("video._build_video_moviepy") as mov, patch("video._build_video_ffmpeg") as ffm:
            build_video(self.SLIDES, self.DURATIONS, "audio.m4a", Path("out.mp4"), engine="ffmpeg")
        ffm.assert_called_once()
        mov.assert_not_called()
        # Buffer default (DEFAULT_VIDEO_BUFFER_SEC) aggiunto all'ultima durata
        args = ffm.call_args.args
        self.assertEqual(args[0], self.SLIDES)
        self.assertAlmostEqual(args[1][-1], 10.0 + 3.0, places=6)

    def test_encoder_auto_normalizzato_a_libx264(self):
        # Con --no-auto-setup nessuno risolve "auto": se arrival qui come GPU
        # si omettevano -threads e la chiave di riuso cambiava a ogni run.
        with patch("video._build_video_ffmpeg") as ffm:
            build_video(self.SLIDES, self.DURATIONS, "audio.m4a", Path("out.mp4"), encoder="auto")
        ffm.assert_called_once()
        self.assertEqual(ffm.call_args.kwargs["encoder"], "libx264")

    def test_audio_clip_without_filename_falls_back_to_moviepy(self):
        clip = MagicMock(spec=[])  # nessun attributo filename
        with patch("video._build_video_moviepy") as mov, patch("video._build_video_ffmpeg") as ffm:
            build_video(self.SLIDES, self.DURATIONS, clip, Path("out.mp4"), engine="ffmpeg")
        mov.assert_called_once()
        ffm.assert_not_called()


def _half_image(width: int, height: int, vertical: bool) -> Image.Image:
    """Immagine di test non uniforme: metà bianca, metà nera."""
    img = Image.new("L", (width, height), 0)
    if vertical:  # metà sinistra bianca
        img.paste(255, (0, 0, width // 2, height))
    else:  # metà alta bianca
        img.paste(255, (0, 0, width, height // 2))
    return img


class TestFrameConsistencyCheck(unittest.TestCase):
    """Verifica frame vs slide: la timeline può essere coerente e il video no."""

    def test_identical_images_are_similar(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.png"
            _half_image(80, 60, vertical=True).save(p)
            self.assertGreater(image_similarity(p, p), 0.99)

    def test_different_layouts_are_dissimilar(self):
        # Metà sinistra bianca vs metà alta bianca: pattern ortogonali.
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.png", Path(d) / "b.png"
            _half_image(80, 60, vertical=True).save(a)
            _half_image(80, 60, vertical=False).save(b)
            self.assertLess(image_similarity(a, b), 0.5)

    def test_unreadable_image_scores_zero(self):
        # Un file corrotto non deve alzare la similarità di un confronto.
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.png", Path(d) / "b.png"
            a.write_bytes(b"non e' un'immagine")
            _half_image(40, 30, vertical=True).save(b)
            self.assertEqual(image_similarity(a, b), 0.0)

    def test_slide_identiche_non_sono_un_mismatch(self):
        """np.argmax sceglie l'indice piu' basso: due slide uguali devono andare bene.

        Se la slide dichiarata e' pixel-identica a una precedente, la sua
        similarita' e' uguale al massimo ma l'argmax punta alla prima: il
        segmento veniva segnalato come sbagliato (e l'auto-riparazione spostava
        il confine su niente).
        """
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            slide1 = tmp / "s1.png"
            slide2 = tmp / "s2.png"
            img = _half_image(80, 60, vertical=True)
            img.save(slide1)
            img.save(slide2)
            files = [str(slide1), str(slide2)]
            refs = _letterbox_references(files, tmp / "ref")

            def fake_batch(video, times, outs):
                for out, ref in zip(outs, refs, strict=True):
                    shutil.copy2(ref, out)
                return True

            with patch("video._extract_frames_batch", side_effect=fake_batch):
                check = frame_consistency_check(
                    tmp / "v.mp4", [(1, 0.0, 10.0), (2, 10.0, 20.0)],
                    files, tmp / "frames", min_similarity=0.9,
                )
            self.assertEqual(check["mismatches"], [])
            self.assertEqual(check["checked"], 2)
            self.assertEqual(check["coherent"], 2)

    def test_slide_illeggibile_salta_solo_quei_segmenti(self):
        """Una slide rotta non disattiva tutta la verifica."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            good = tmp / "s1.png"
            _half_image(80, 60, vertical=True).convert("RGB").save(good)
            broken = tmp / "s2.png"
            broken.write_bytes(b"non un'immagine")
            files = [str(good), str(broken)]

            def fake_batch(video, times, outs):
                # Viene chiesto SOLO il frame della slide leggibile.
                shutil.copy2(files[0], outs[0])
                return True

            with patch("video.time.sleep"), patch("video._extract_frames_batch", side_effect=fake_batch):
                check = frame_consistency_check(
                    tmp / "v.mp4", [(1, 0.0, 10.0), (2, 10.0, 20.0)],
                    files, tmp / "frames", min_similarity=0.9,
                )
            self.assertEqual(check["checked"], 1)
            self.assertEqual(check["coherent"], 1)
            self.assertEqual(check["unreadable"], [2])
            self.assertEqual(check["skipped"], [1])
            self.assertTrue(check["incomplete"])

    def test_slide_con_header_buono_ma_pixel_rotti(self) -> None:
        """Header leggibile, corpo no: il file era a meta' (sync, antivirus).

        L'altro ramo (file che non e' nemmeno un'immagine) era coperto; questo
        no: passa il primo giro sugli header, poi `_open_slide_retry` fallisce
        sui pixel. Deve valere la stessa promessa — reference nero, indice in
        `unreadable_out`, le altre slide verificate — invece di far saltare la
        verifica intera.
        """
        import video

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            slides = []
            for i in (1, 2):
                p = tmp / f"s{i}.png"
                _half_image(80, 60, vertical=True).convert("RGB").save(p)
                slides.append(str(p))
            apri_vero = video._open_slide_retry

            def apri(percorso, *a, **k):
                if percorso.endswith("s2.png"):
                    raise RuntimeError("PNG troncato a meta'")
                return apri_vero(percorso, *a, **k)

            rotte: list[int] = []
            with patch("video._open_slide_retry", side_effect=apri):
                refs = video._letterbox_references(
                    slides, tmp / "ref", unreadable_out=rotte
                )
            self.assertEqual(rotte, [1], "indice 0-based della slide rotta")
            self.assertEqual(len(refs), 2, "il riferimento nero si crea lo stesso")
            nero = Image.open(refs[1]).convert("RGB")
            try:
                self.assertEqual(nero.getpixel((5, 5)), (0, 0, 0))
            finally:
                nero.close()

    def test_tutte_le_slide_illeggibili_canvas_default(self) -> None:
        """Nessun header valido: il canvas non si inventa, si usa il default.

        Il ramo `validi` vuoto decide le dimensioni del reference nero. Se
        sollevasse o desse un canvas 0x0, un deck di file corrotti farebbe
        fallire la verifica invece di dichiararla incompleta.
        """
        import video

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            rotte = [tmp / "a.png", tmp / "b.png"]
            for p in rotte:
                p.write_bytes(b"non un'immagine")
            indici: list[int] = []
            with patch("video.time.sleep"):
                refs = video._letterbox_references(
                    [str(p) for p in rotte], tmp / "ref", unreadable_out=indici
                )
            self.assertEqual(indici, [0, 1])
            self.assertEqual(len(refs), 2)
            with Image.open(refs[0]) as img:
                self.assertEqual(img.size, video.DEFAULT_VIDEO_RES)

    def test_missing_video_does_not_crash(self):
        # Video inesistente (o ffmpeg che fallisce): i segmenti vengono saltati
        # e la verifica non interrompe la pipeline.
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            slide = tmp / "s1.png"
            _half_image(40, 30, vertical=True).save(slide)
            check = frame_consistency_check(
                tmp / "manca.mp4",
                [(1, 0.0, 10.0)],
                [str(slide)],
                tmp / "frames",
            )
            self.assertEqual(check["checked"], 0)
            self.assertEqual(check["coherent"], 0)
            self.assertEqual(check["mismatches"], [])

    def test_stale_frames_are_removed_before_writing(self):
        # Bug osservato in produzione: la cartella dei frame cresceva di ~18 MB a
        # run (191 file / 297 MB) perché veniva svuotata solo nel ramo di
        # riparazione. Ora la pulizia sta dove i frame vengono scritti.
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            slide = tmp / "s1.png"
            _half_image(40, 30, vertical=True).save(slide)
            frames = tmp / "frames"
            frames.mkdir()
            stale = frames / "seg00_t0005.0_slide01.png"
            stale.write_bytes(b"frame di una run precedente")
            altro = frames / "nota.txt"
            altro.write_text("non è un frame della verifica", encoding="utf-8")
            frame_consistency_check(
                tmp / "manca.mp4",
                [(1, 0.0, 10.0)],
                [str(slide)],
                frames,
            )
            self.assertFalse(stale.exists())
            self.assertTrue(altro.exists())  # solo i frame, non tutta la cartella

    def test_segment_with_out_of_range_slide_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            slide = tmp / "s1.png"
            _half_image(40, 30, vertical=True).save(slide)
            check = frame_consistency_check(
                tmp / "manca.mp4",
                [(9, 0.0, 10.0)],
                [str(slide)],
                tmp / "frames",
            )
            self.assertEqual(check["checked"], 0)
            # Senza questi, `incomplete` restava False e --strict-sync non
            # si fermava anche se un segmento non era mai stato verificato.
            self.assertEqual(check["skipped"], [0])
            self.assertTrue(check["incomplete"])

    def test_frame_non_estratto_rende_la_verifica_incompleta(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            slide = tmp / "s1.png"
            _half_image(40, 30, vertical=True).save(slide)
            with (
                patch("video._extract_frames_batch", return_value=True),
                patch("video._extract_frame"),
            ):
                check = frame_consistency_check(
                    tmp / "video.mp4",
                    [(1, 0.0, 10.0)],
                    [str(slide)],
                    tmp / "frames",
                )
            self.assertEqual(check["checked"], 0)
            self.assertEqual(check["skipped"], [0])
            self.assertTrue(check["incomplete"])


class TestMixedAspectRatiosMatch(unittest.TestCase):
    """Su un deck con rapporti misti il confronto deve reggere.

    L'encoder applica il letterbox: una slide 4:3 in un canvas 16:9 appare
    centrata con barre nere. Confrontare il frame (col letterbox) con il PNG
    originale (senza) non trova la slide nemmeno quando è quella giusta: è il
    difetto che produceva i falsi mismatch. Qui si verifica che la reference
    sia ricostruita con lo stesso letterbox dell'encoder.
    """

    def _deck(self, tmp: Path) -> tuple[list[str], Path]:
        """Deck con una slide 16:9 e una 4:3; ritorna i path e il frame della 4:3.

        Il frame e' un Path (il PNG su disco), non un'Image in memoria:
        dichiararlo Image.Image faceva pensare al lettore che i due fossero
        interscambiabili, e i call site passavano il path dove ci si aspettava
        un'immagine. Individuato mettendo questo file sotto mypy.
        """
        s1 = Image.new("RGB", (1920, 1080), (20, 60, 140))
        s2 = Image.new("RGB", (1280, 1024), (200, 20, 20))
        s2.paste(Image.new("RGB", (640, 1024), (250, 250, 250)), (0, 0))
        files = []
        for name, img in (("s1", s1), ("s2", s2)):
            p = tmp / f"{name}.png"
            img.save(p)
            files.append(str(p))
        # Il frame della slide 4:3 COSÌ COME la mette nel video l'encoder.
        canvas = _canvas_size([_fitted_size_from_size(s1.size), _fitted_size_from_size(s2.size)])
        frame = tmp / "frame4x3.png"
        _letterbox(s2, *canvas).save(frame)
        return files, frame

    def test_letterboxed_reference_reaches_high_similarity(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            files, frame = self._deck(tmp)
            # Senza letterbox la similarità crolla sotto soglia.
            grezze = [
                image_similarity(frame, Path(f)) for f in files
            ]
            massimo_grezzo = max(grezze)
            self.assertLess(
                massimo_grezzo,
                0.85,
                f"il caso di riferimento non riproduce il difetto (max {massimo_grezzo:.3f})",
            )
            # Con il letterbox dell'encoder la slide giusta viene riconosciuta.
            refs = _letterbox_references(files, tmp / "ref")
            self.assertIsNotNone(refs)
            sims = _similarities(frame, _reference_matrix(refs))
            migliore = int(max(range(len(sims)), key=lambda i: sims[i])) + 1
            self.assertEqual(migliore, 2, "la slide 4:3 mostrata deve essere riconosciuta")
            self.assertGreaterEqual(float(max(sims)), 0.85)

    def test_letterbox_reference_is_what_encoder_produces(self):
        # La reference deve essere identica a ciò che `_prepare_slides_for_concat`
        # scrive per l'encoder: se i due divergono, i due strumenti contraddicono.
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            files, _frame = self._deck(tmp)
            encoder = _prepare_slides_for_concat(files, tmp / "enc")
            refs = _letterbox_references(files, tmp / "ref")
            for enc, ref in zip(encoder, refs, strict=True):
                self.assertEqual(enc.read_bytes(), ref.read_bytes())


class TestExtractFramesBatch(unittest.TestCase):
    """I frame di tutti i segmenti con UNA invocazione di ffmpeg.

    Un ffmpeg per segmento sono decine di processi e decine di aperture del
    container. Il blocco apre N input dello stesso video (uno per seek) e
    produce N file: la decodifica e' la stessa, i frame devono essere
    IDENTICI a quelli del percorso uno per uno (e' la reference).
    """

    def test_un_ingresso_per_frame_e_un_uscita_per_frame(self):
        finto = MagicMock(returncode=0, stderr=b"")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out1 = tmp / "a.png"
            out2 = tmp / "b.png"
            out1.write_bytes(b"x" * 10)
            out2.write_bytes(b"x" * 10)

            def fake_run(cmd, *args, **kwargs):
                # ffmpeg scrive sui temporanei; il codice li rinomina a successo.
                for arg in cmd:
                    if str(arg).endswith(".tmp.png"):
                        Path(arg).write_bytes(b"x" * 10)
                return finto

            with patch("video.subprocess.run", side_effect=fake_run) as run:
                ok = _extract_frames_batch(tmp / "v.mp4", [1.0, 2.0], [out1, out2])
            self.assertTrue(ok)
            cmd = run.call_args[0][0]
            self.assertEqual(cmd.count("-i"), 2, "un input per frame")
            self.assertEqual(cmd.count("-frames:v"), 2, "un output per frame")
            self.assertTrue(out1.exists())
            self.assertTrue(out2.exists())

    def test_ritorno_di_errore_non_inganna(self):
        finto = MagicMock(returncode=1, stderr=b"Invalid data found")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            out = tmp / "a.png"
            out.write_bytes(b"x" * 10)
            with patch("video.subprocess.run", return_value=finto):
                self.assertFalse(_extract_frames_batch(tmp / "v.mp4", [1.0], [out]))
            self.assertFalse(out.exists(), "il batch parziale non deve ingannare il ripiego")

    def test_batch_parziale_non_lascia_uscite(self):
        # returncode 0 ma solo uno dei due temporanei scritti: il ripiego uno
        # per uno deve girare, non trovare un file a meta' gia' li'.
        finto = MagicMock(returncode=0, stderr=b"")
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            outs = [tmp / "a.png", tmp / "b.png"]

            def fake_run(cmd, *args, **kwargs):
                temporanei = [a for a in cmd if str(a).endswith(".tmp.png")]
                Path(temporanei[0]).write_bytes(b"x" * 10)
                return finto

            with patch("video.subprocess.run", side_effect=fake_run):
                self.assertFalse(_extract_frames_batch(tmp / "v.mp4", [1.0, 2.0], outs))
            self.assertTrue(all(not p.exists() for p in outs))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg non disponibile")
    def test_i_frame_in_blocco_sono_identici_a_quelli_singoli(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            video = tmp / "v.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=red:s=320x240:r=5:d=3",
                    str(video),
                ],
                check=True,
                timeout=60,
            )
            tempi = [0.5, 1.5, 2.5]
            in_blocco = [tmp / f"blocco{i}.png" for i in range(len(tempi))]
            singoli = [tmp / f"singolo{i}.png" for i in range(len(tempi))]

            self.assertTrue(_extract_frames_batch(video, tempi, in_blocco))
            for t, out in zip(tempi, singoli, strict=True):
                self.assertTrue(_extract_frame(video, t, out))

            for a, b in zip(in_blocco, singoli, strict=True):
                self.assertEqual(a.read_bytes(), b.read_bytes())


class TestReferenceMatrix(unittest.TestCase):
    """Il confronto vettoriale deve essere EQUIVALENTE a image_similarity.

    Il percorso veloce pre-carica i reference e li confronta con un prodotto
    matriciale: se i due percorsi divergessero, la verifica dell'artefatto
    darebbe esiti diversi a seconda di quale dei due gira.
    """

    def _slides(self, tmp: Path, n: int = 5) -> list[str]:
        slides = []
        for i in range(n):
            p = tmp / f"s{i}.png"
            _half_image(80 + i * 7, 60 + i * 5, vertical=i % 2 == 0).save(p)
            slides.append(str(p))
        return slides

    def test_matches_image_similarity_on_every_frame(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            refs = _letterbox_references(self._slides(tmp), tmp / "ref")
            self.assertIsNotNone(refs)
            ref_matrix = _reference_matrix(refs)
            self.assertEqual(ref_matrix.shape[0], len(refs))
            for slide_path in self._slides(tmp):
                old = [image_similarity(Path(slide_path), r) for r in refs]
                new = [float(x) for x in _similarities(Path(slide_path), ref_matrix)]
                for a, b in zip(old, new, strict=True):
                    self.assertAlmostEqual(a, b, places=5)
                self.assertEqual(
                    int(max(range(len(old)), key=lambda i: old[i])),
                    int(max(range(len(new)), key=lambda i: new[i])),
                )

    def test_unreadable_reference_scores_zero(self):
        # Una reference illeggibile non deve far crashare né "regalare" un
        # abbinamento: la riga di zeri dà similarità 0.0 come prima.
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            buona = tmp / "buona.png"
            _half_image(80, 60, vertical=True).save(buona)
            rotta = tmp / "rotta.png"
            rotta.write_bytes(b"non e' un'immagine")
            ref_matrix = _reference_matrix([buona, rotta])
            sims = _similarities(buona, ref_matrix)
            self.assertEqual(sims.shape[0], 2)
            self.assertAlmostEqual(float(sims[1]), 0.0, places=6)
            self.assertGreater(float(sims[0]), 0.99)

    def test_uniform_reference_scores_zero(self):
        # Immagine tutta uniforme: vettore nullo, similarità 0.0 (non NaN).
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            piatta = tmp / "piatta.png"
            Image.new("L", (80, 60), 128).save(piatta)
            dettagliata = tmp / "dettagliata.png"
            _half_image(80, 60, vertical=True).save(dettagliata)
            sims = _similarities(dettagliata, _reference_matrix([piatta]))
            self.assertAlmostEqual(float(sims[0]), 0.0, places=6)

    def test_unreadable_frame_scores_zero_against_every_reference(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            buona = tmp / "buona.png"
            _half_image(80, 60, vertical=True).save(buona)
            rotto = tmp / "rotto.png"
            rotto.write_bytes(b"non e' un'immagine")
            sims = _similarities(rotto, _reference_matrix([buona, buona]))
            self.assertEqual(list(sims), [0.0, 0.0])


class TestOpenSlideRetry(unittest.TestCase):
    def _make_png(self, td: Path) -> Path:
        p = td / "ok.png"
        Image.new("RGB", (8, 6), "white").save(p, format="PNG")
        return p

    def test_valid_png_returns_rgb_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_png(Path(tmp))
            img = _open_slide_retry(str(p))
            self.assertEqual(img.size, (8, 6))
            self.assertEqual(img.mode, "RGB")
            img.close()

    def test_transient_failure_then_success(self):
        real_open = Image.open
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] == 1:
                raise UnidentifiedImageError("first read empty")
            return real_open(path)

        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_png(Path(tmp))
            with patch("video.Image.open", side_effect=flaky), patch("video.time.sleep") as sleep:
                img = _open_slide_retry(str(p))
            self.assertEqual(calls["n"], 2)
            sleep.assert_called_once()
            img.close()

    def test_l_immagine_originale_viene_chiusa(self):
        # L'handle della slide non deve restare aperto dopo la lettura: su
        # Windows blocca la cancellazione o sovrascrittura di temp_slides.
        class FintaImmagine:
            def __init__(self) -> None:
                self.chiusa = False

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                self.chiusa = True
                return False

            def convert(self, _modo: str) -> Image.Image:
                return Image.new("RGB", (2, 2))

        finta = FintaImmagine()
        with patch("video.Image.open", return_value=finta):
            img = _open_slide_retry("qualsiasi.png")
        self.assertTrue(finta.chiusa)
        img.close()

    def test_la_sonda_ffmpeg_decodifica_in_utf8(self):
        # Run del 27/12: un byte non ASCII nel titolo della traccia faceva
        # fallire la decodifica cp1252 dentro subprocess e la sonda rispondeva
        # "nessuna traccia audio" su un video con l'audio. La decodifica deve
        # essere esplicita, con i byte sbagliati sostituiti.
        with patch.object(video.subprocess, "run") as esegui:
            esegui.return_value.stderr = "Duration: 00:00:10.00\n  Stream #0:1: Audio: aac"
            video._info_ffmpeg(Path("a.mp4"))
        opzioni = esegui.call_args.kwargs
        self.assertEqual(opzioni.get("encoding"), "utf-8")
        self.assertEqual(opzioni.get("errors"), "replace")

    def test_la_dimensione_si_legge_una_volta_sola(self):
        # L'encoder legge la dimensione in due passate (canvas, poi reference):
        # la seconda non deve riaprire il file.
        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_png(Path(tmp))
            vero_open = Image.open
            chiamate = {"n": 0}

            def conta(path, *args, **kwargs):
                chiamate["n"] += 1
                return vero_open(path, *args, **kwargs)

            with patch("video.Image.open", side_effect=conta):
                prima = video._slide_header_size(str(p))
                seconda = video._slide_header_size(str(p))
            self.assertEqual(prima, seconda)
            self.assertEqual(prima, (8, 6))
            self.assertEqual(chiamate["n"], 1)

    def test_gives_up_after_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_png(Path(tmp))
            with patch("video.Image.open", side_effect=UnidentifiedImageError("bad")), patch(
                "video.time.sleep"
            ) as sleep, self.assertRaises(RuntimeError):
                _open_slide_retry(str(p))
            self.assertEqual(sleep.call_count, 3)  # 4 tentativi - 1


class TestBoundaryReviewSheet(unittest.TestCase):
    """Anteprima di un confine dubbio: fotogrammi affiancati ed etichettati."""

    def _png(self, path: Path, size: tuple[int, int] = (640, 360)) -> Path:
        img = Image.new("RGB", size, (240, 240, 240))
        for x in range(0, size[0], 40):
            for y in range(0, size[1], 40):
                img.putpixel((x, y), (10, 20, 30))
        img.save(path)
        return path

    def test_affianca_i_fotogrammi_in_un_foglio_solo(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            one = self._png(td / "a.png")
            two = self._png(td / "b.png")
            out = td / "out" / "foglio.png"
            sheet = _compose_sheet(
                [("annuncio a 16m57s", one), ("confine dichiarato 17m38s", two)],
                out,
                tile_width=320,
            )
            self.assertEqual(sheet, out)
            assert sheet is not None
            with Image.open(sheet) as img:
                # Due tessere larghe 320px (640x360 -> 320x180) affiancate.
                self.assertEqual(img.width, 640)
                # Sotto c'è la fascia delle didascalie: senza, il foglio non si
                # spiegherebbe da solo e tanto varrebbe guardare il video.
                self.assertGreater(img.height, 180)

    def test_fotogrammi_illeggibili_niente_foglio(self):
        """Un'anteprima mancante non deve mai interrompere la run."""
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            broken = td / "rotta.png"
            broken.write_bytes(b"non e' un png")
            self.assertIsNone(
                _compose_sheet([("didascalia", broken)], td / "foglio.png")
            )
            self.assertIsNone(_compose_sheet([], td / "foglio.png"))
            self.assertFalse((td / "foglio.png").exists())

    def test_video_assente_niente_anteprima(self):
        # Nel dry-run il video non esiste: il dubbio resta scritto senza
        # anteprima, invece di fallire o di citare un file inesistente.
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            self.assertIsNone(
                boundary_review_sheet(
                    td / "non_esiste.mp4",
                    [("annuncio", 10.0)],
                    td / "foglio.png",
                )
            )
            self.assertFalse((td / "foglio.png").exists())


class _ClipFinto:
    """Sostituto minimo di AudioFileClip: basta `duration` e `close`."""

    duration = 5.0

    def close(self) -> None:
        return None


class _EsitoFinto:
    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = b""


class TestAudioMoviepy(unittest.TestCase):
    """`apri_audio_clip`: materiale vero, non solo fixture.

    Su un video SENZA traccia audio `AudioFileClip` solleva `KeyError:
    'audio_bitrate'`: la pipeline moriva con un traceback grezzo (visto su un
    MP4 reale, solo video). Il messaggio now dice cosa manca; se invece
    l'audio c'e' ma manca il bitrate dichiarato, si converte in WAV e la run
    continua.
    """

    def setUp(self) -> None:
        video.reset_audio_compat_cache()

    def test_audio_regolare_apre_l_originale(self) -> None:
        clip = _ClipFinto()
        with (
            patch.object(video, "AudioFileClip", return_value=clip) as apri,
            patch.object(video, "_ha_traccia_audio", return_value=True),
            patch.object(video.subprocess, "run") as esegui,
        ):
            ottenuto = video.apri_audio_clip(Path("podcast.m4a"))
        self.assertIs(ottenuto, clip)
        self.assertEqual(apri.call_args.args[0], "podcast.m4a")
        esegui.assert_not_called()

    def test_manca_il_bitrate_ripiega_sul_wav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "podcast.mp4"
            audio.write_bytes(b"x")
            clip = _ClipFinto()

            def apri(percorso: object) -> _ClipFinto:
                if str(percorso).endswith(".wav"):
                    return clip
                raise KeyError("audio_bitrate")

            with (
                patch.object(video, "AudioFileClip", side_effect=apri),
                patch.object(video, "_ha_traccia_audio", return_value=True),
                patch.object(video.subprocess, "run", return_value=_EsitoFinto()) as esegui,
            ):
                ottenuto = video.apri_audio_clip(audio)
                video.apri_audio_clip(audio)  # seconda apertura: la cache evita la riconversione
        self.assertIs(ottenuto, clip)
        self.assertEqual(esegui.call_count, 1)
        comando = esegui.call_args.args[0]
        self.assertEqual(comando[0], "ffmpeg")
        self.assertTrue(comando[-1].endswith(".wav"))

    def test_video_senza_traccia_audio_errore_chiaro(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "muto.mp4"
            audio.write_bytes(b"x")
            with (
                patch.object(video, "AudioFileClip") as apri,
                patch.object(video, "_ha_traccia_audio", return_value=False),
                patch.object(video.subprocess, "run") as esegui,
                self.assertRaisesRegex(RuntimeError, "non contiene una traccia audio"),
            ):
                video.apri_audio_clip(audio)
        esegui.assert_not_called()
        # Nessun tentativo di aprire: e' la costruzione che stampa il
        # traceback "Exception ignored" della libreria.
        apri.assert_not_called()

    def test_conversione_fallita_riporta_la_coda_di_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "rotto.m4a"
            audio.write_bytes(b"x")
            with (
                patch.object(video, "AudioFileClip", side_effect=KeyError("audio_bitrate")),
                patch.object(video, "_ha_traccia_audio", return_value=True),
                patch.object(video.subprocess, "run", return_value=_EsitoFinto(1, "boom")),
                self.assertRaisesRegex(RuntimeError, "boom"),
            ):
                video.apri_audio_clip(audio)

if __name__ == "__main__":
    unittest.main()

