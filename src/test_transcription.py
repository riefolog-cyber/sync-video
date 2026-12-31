#!/usr/bin/env python3
"""
Test unitari per la correzione dei nomi propri nella trascrizione
(transcription.correct_transcript_names).
Esegui con: python -m unittest test_transcription -v
"""

import sys
import tempfile
import unittest
import wave
from pathlib import Path
from typing import cast
from unittest import mock

import aiuti_test
import transcription
from transcription import (
    correct_transcript_names,
    openvino_usable,
    resolved_transcriber,
    vocabolario_del_deck,
)


def _words(items):
    """Converte [(word, start)] in lista di dict Whisper con end/conf."""
    return [{"word": w, "start": float(t), "end": float(t) + 0.3, "conf": 1.0} for w, t in items]


def _modello_ir_finto(directory: Path) -> Path:
    """Crea una cartella che passi il controllo di completezza dell'IR.

    Serve perche' `exists()` non basta piu': config.openvino_model_complete
    chiede config.json + un .xml + un .bin non vuoti.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text("{}", encoding="utf-8")
    (directory / "openvino_encoder_model.xml").write_bytes(b"<net/>")
    (directory / "openvino_encoder_model.bin").write_bytes(b"pesi-finti")
    return directory


class _FakeFWWord:
    def __init__(self, word, start):
        self.word = word
        self.start = start


class _FakeFWSeg:
    def __init__(self, words):
        self.words = [_FakeFWWord(w, s) for w, s in words]
        self.text = " ".join(w for w, _ in words)


def _fake_faster_whisper(rel_words):
    """Modulo faster_whisper fasullo con parole a tempi relativi alla clip."""
    import types

    mod = types.ModuleType("faster_whisper")

    class _FakeModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, *args, **kwargs):
            return ([_FakeFWSeg(rel_words)], None)

    mod.WhisperModel = _FakeModel
    return mod


def _fake_run_ok(cmd, **kwargs):
    """ffmpeg fasullo: crea la clip e dice ok."""
    Path(cmd[-1]).touch()
    return mock.Mock(returncode=0)


class TestRetranscribeZone(unittest.TestCase):
    """Ritrascrizione mirata delle zone con buchi sequenziali di ancore."""

    def setUp(self):
        # Questi test sostituiscono il modulo di faster-whisper, ma la cache dei
        # modelli delle zone e' per configurazione: senza svuotarla il modello
        # finto di un test verrebbe riusato dal successivo, e l'esito
        # dipenderebbe dall'ordine di esecuzione dei test.
        transcription.reset_zone_models()

    def tearDown(self):
        transcription.reset_zone_models()

    @staticmethod
    def _fake_registrato(registro: list[dict]):
        """Modulo faster_whisper finto che registra come viene costruito il modello."""
        import types

        mod = types.ModuleType("faster_whisper")

        class _Modello:
            def __init__(self, *args, **kwargs):
                registro.append(kwargs)

            def transcribe(self, *args, **kwargs):
                return ([_FakeFWSeg([("slide", 16.0)])], None)

        mod.WhisperModel = _Modello
        return mod

    def test_offset_assoluti_e_filtro_finestra(self):
        from transcription import retranscribe_zone

        fake_fw = _fake_faster_whisper(
            [("scarto", 2.0), ("slide", 16.0), ("tre", 16.2), ("scarto", 30.0)]
        )
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_fw}), mock.patch(
            "shutil.which", return_value="/usr/bin/ffmpeg"
        ), mock.patch("subprocess.run", side_effect=_fake_run_ok):
            out = retranscribe_zone(Path("audio.m4a"), 200.0, 220.0)
        self.assertEqual(
            [(w["word"], w["start"]) for w in out or []],
            [("slide", 211.0), ("tre", 211.2)],
        )

    def test_senza_ffmpeg_none(self):
        from transcription import retranscribe_zone

        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(retranscribe_zone(Path("audio.m4a"), 200.0, 220.0))

    def test_ffmpeg_fallito_none(self):
        from transcription import retranscribe_zone

        with mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch(
            "subprocess.run", return_value=mock.Mock(returncode=1)
        ):
            self.assertIsNone(retranscribe_zone(Path("audio.m4a"), 200.0, 220.0))

    def test_modello_fallito_none(self):
        import types

        mod = types.ModuleType("faster_whisper")

        class _Boom:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("no model")

        mod.WhisperModel = _Boom
        from transcription import retranscribe_zone

        with mock.patch.dict(sys.modules, {"faster_whisper": mod}), mock.patch(
            "shutil.which", return_value="/usr/bin/ffmpeg"
        ), mock.patch("subprocess.run", side_effect=_fake_run_ok):
            self.assertIsNone(retranscribe_zone(Path("audio.m4a"), 200.0, 220.0))

    def test_budget_thread_esplicito_arriva_al_motore(self):
        """Il budget dei thread deve essere dichiarato, non lasciato al default.

        Misurato sulla zona reale del run del 15/10: default 32.6s, 8 thread
        24.7s, testo identico. Il default del motore si comporta come 4 thread.
        """
        registro: list[dict] = []
        fake = self._fake_registrato(registro)
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": fake}),
            mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch("subprocess.run", side_effect=_fake_run_ok),
        ):
            transcription.retranscribe_zone(Path("audio.m4a"), 200.0, 220.0, cpu_threads=8)
        self.assertEqual(registro[0].get("cpu_threads"), 8)

    def test_senza_budget_usa_il_default_della_run(self):
        from config import DEFAULT_WHISPER_THREADS

        registro: list[dict] = []
        fake = self._fake_registrato(registro)
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": fake}),
            mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch("subprocess.run", side_effect=_fake_run_ok),
        ):
            transcription.retranscribe_zone(Path("audio.m4a"), 200.0, 220.0)
        self.assertEqual(registro[0].get("cpu_threads"), DEFAULT_WHISPER_THREADS)

    def test_due_zone_non_ricaricano_i_pesi(self):
        """La seconda zona riusa il modello: e' il punto della cache."""
        registro: list[dict] = []
        fake = self._fake_registrato(registro)
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": fake}),
            mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch("subprocess.run", side_effect=_fake_run_ok),
        ):
            transcription.retranscribe_zone(Path("audio.m4a"), 200.0, 220.0, cpu_threads=8)
            transcription.retranscribe_zone(Path("audio.m4a"), 300.0, 320.0, cpu_threads=8)
        self.assertEqual(len(registro), 1, "la seconda zona ha ricostruito il modello")

    def test_configurazione_diversa_non_riusa_il_modello(self):
        """Il riuso non e' un globale unico: thread diversi vogliono un altro modello.

        Su un decoder vero condividere l'istanza fra due configurazioni
        significherebbe decodificare con i parametri di un'altra.
        """
        registro: list[dict] = []
        fake = self._fake_registrato(registro)
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": fake}),
            mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch("subprocess.run", side_effect=_fake_run_ok),
        ):
            transcription.retranscribe_zone(Path("audio.m4a"), 200.0, 220.0, cpu_threads=8)
            transcription.retranscribe_zone(Path("audio.m4a"), 300.0, 320.0, cpu_threads=4)
        self.assertEqual(len(registro), 2)


class TestCorrectTranscriptNames(unittest.TestCase):
    """Dizionario dei nomi propri che Whisper storpi sistematicamente."""

    def test_single_word_correction(self):
        words = _words([("sigmond", 10.0), ("freud", 10.4)])
        out = correct_transcript_names(words)
        self.assertEqual([w["word"] for w in out], ["sigmund", "freud"])

    def test_multi_word_phrase_collapses(self):
        # "thomas mur" -> "thomas more": il gruppo diventa una parola sola,
        # le successive vengono scartate e l'intervallo temporale è conservato.
        words = _words([("thomas", 5.0), ("mur", 5.4), ("invento", 6.0)])
        out = correct_transcript_names(words)
        self.assertEqual([w["word"] for w in out], ["thomas more", "invento"])
        self.assertAlmostEqual(out[0]["end"], 5.7)  # fine dell'ultima parola del gruppo

    def test_case_and_punctuation_insensitive(self):
        words = _words([("Mark", 1.0), ("chiuse!", 1.5)])
        out = correct_transcript_names(words)
        self.assertEqual([w["word"] for w in out], ["marcuse"])

    def test_phrase_split_by_other_words_not_corrected(self):
        # "kep curo" deve comparire come coppia consecutiva per essere corretto
        words = _words([("kep", 0.0), ("non", 0.5), ("curo", 1.0)])
        out = correct_transcript_names(words)
        self.assertEqual([w["word"] for w in out], ["kep", "non", "curo"])

    def test_unchanged_words_left_intact(self):
        words = _words([("ciao", 0.0), ("mondo", 1.0)])
        out = correct_transcript_names(words)
        self.assertEqual([w["word"] for w in out], ["ciao", "mondo"])

    def test_original_list_not_mutated(self):
        words = _words([("on", 0.0), ("lock", 0.5)])
        correct_transcript_names(words)
        self.assertEqual([w["word"] for w in words], ["on", "lock"])

    def test_empty_input(self):
        self.assertEqual(correct_transcript_names([]), [])


class TestVocabolarioDelDeck(unittest.TestCase):
    """I nomi propri del deck correggono la trascrizione, per QUALSIASI deck.

    Fin qui c'era un dizionario scritto a mano (6 nomi di un deck solo). Il
    vocabolario del deck lo rende automatico: i nomi sono le parole INIZIALI
    MAIUSCOLE dell'OCR che ricorrono piu' volte.
    """

    def test_solo_le_maiuscole_ricorrenti(self):
        vocabolario = vocabolario_del_deck(
            [
                "Sigmund Freud e la psicanalisi",
                "Il pensiero di Sigmund Freud",
                "Freud e il caso clinico",
            ]
        )
        self.assertIn("freud", vocabolario)
        # "Il" e' maiuscolo ma compare una volta sola: non e' un nome.
        self.assertNotIn("il", vocabolario)
        # "Psicanalisi" e' maiuscolo (inizio di frase) ma una volta sola.
        self.assertNotIn("psicanalisi", vocabolario)

    def test_il_vocabulario_correggia_il_nome_storpiato(self):
        # Il deck dice "Sigmund Freud": Whisper ha scritto "Sigmond freud".
        vocabolario = vocabolario_del_deck(
            ["Sigmund Freud", "Freud e il caso clinico", "Il Freud di Freud"]
        )
        words = _words([("sigmond", 10.0), ("freud", 10.4), ("parlava", 11.0)])
        out = correct_transcript_names(words, vocabolario)
        self.assertEqual([w["word"] for w in out], ["sigmund", "freud", "parlava"])

    def test_una_parola_giu_giusta_non_si_tocca(self):
        # "freud" e' gia' nel deck: non si corregge (niente rischi).
        vocabolario = vocabolario_del_deck(["Freud", "Freud e il caso"])
        words = _words([("freud", 10.0)])
        out = correct_transcript_names(words, vocabolario)
        self.assertEqual([w["word"] for w in out], ["freud"])

    def test_parola_ambigua_non_si_corregge(self):
        # Due nomi del deck a distanza 1 dalla stessa parola: la correzione
        # sarebbe un lancio della moneta, quindi non si corregge.
        vocabolario = vocabolario_del_deck(["Freud", "Freud e il caso", "Kant", "Kant e la morale"])
        words = _words([("frand", 10.0)])
        out = correct_transcript_names(words, vocabolario)
        self.assertEqual([w["word"] for w in out], ["frand"])

    def test_il_tempo_del_gruppo_e_conservato(self):
        vocabolario = vocabolario_del_deck(["Freud", "Freud e il caso"])
        words = _words([("freudd", 10.0), ("freud", 10.4)])
        out = correct_transcript_names(words, vocabolario)
        self.assertEqual([w["word"] for w in out], ["freud", "freud"])


class TestOpenvinoUsable(unittest.TestCase):
    """openvino_usable: l'avviso OpenVINO va mostrato solo se percorribile.

    Non guarda la decisione di machine_setup (non viene piu' persistita): le tre
    condizioni sono runtime importabile + modello IR presente + device GPU reale.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.model_dir = _modello_ir_finto(Path(self._tmp.name) / "openvino_model")

    def _patch_runtime(self, genai_ok: bool, devices: list[str] | None = None):
        """Simula la presenza/assenza del runtime OpenVINO in sys.modules."""
        modules = {"openvino_genai": mock.MagicMock() if genai_ok else None}
        if genai_ok:
            core = mock.MagicMock(return_value=mock.MagicMock(available_devices=devices or []))
            modules["openvino"] = mock.MagicMock(Core=core)
        else:
            modules["openvino"] = None
        return mock.patch.dict(sys.modules, modules)

    def test_usable_with_runtime_model_and_igpu(self):
        with self._patch_runtime(genai_ok=True, devices=["GPU"]):
            self.assertTrue(openvino_usable(self.model_dir))

    def test_not_usable_without_runtime(self):
        with self._patch_runtime(genai_ok=False):
            self.assertFalse(openvino_usable(self.model_dir))

    def test_not_usable_without_model(self):
        # Runtime presente e iGPU presente, ma il modello IR manca: ogni run lo
        # riscaricherebbe, quindi l'avviso "usa OpenVINO" non sta in piedi.
        with self._patch_runtime(genai_ok=True, devices=["GPU"]):
            self.assertFalse(openvino_usable(self.model_dir / "inesistente"))

    def test_not_usable_cpu_only(self):
        # openvino installato ma solo CPU (es. ARM/AMD): senza iGPU non c'e'
        # guadagno di velocita' -> avviso soppresso (caso Snapdragon).
        with self._patch_runtime(genai_ok=True, devices=["CPU"]):
            self.assertFalse(openvino_usable(self.model_dir))

    def test_not_usable_runtime_without_devices(self):
        with self._patch_runtime(genai_ok=True, devices=[]):
            self.assertFalse(openvino_usable(self.model_dir))

    def test_defaults_to_default_model_dir(self):
        # Senza argomento si guarda DEFAULT_OPENVINO_MODEL_DIR, non un path
        # arbitrario: e' il modo in cui la chiama chi non ne ha uno proprio.
        with (
            self._patch_runtime(genai_ok=True, devices=["GPU"]),
            mock.patch("transcription.DEFAULT_OPENVINO_MODEL_DIR", self.model_dir),
        ):
            self.assertTrue(openvino_usable())

    def test_uses_the_given_model_dir_not_the_default(self):
        # Con --openvino-model-dir personalizzato il probe deve guardare lo
        # stesso percorso che la pipeline usera' davvero: qui il default esiste
        # ma il percorso richiesto no, quindi l'unico risultato corretto e' False.
        with (
            self._patch_runtime(genai_ok=True, devices=["GPU"]),
            mock.patch("transcription.DEFAULT_OPENVINO_MODEL_DIR", self.model_dir),
        ):
            self.assertFalse(openvino_usable(self.model_dir / "personalizzato_inesistente"))

    def test_given_model_dir_that_exists_is_usable(self):
        altro = _modello_ir_finto(self.model_dir / "personalizzato")
        with (
            self._patch_runtime(genai_ok=True, devices=["GPU"]),
            mock.patch("transcription.DEFAULT_OPENVINO_MODEL_DIR", self.model_dir / "inesistente"),
        ):
            self.assertTrue(openvino_usable(altro))

    def test_not_usable_with_incomplete_model(self):
        """Cartella presente ma IR a meta': non deve essere creduta valida."""
        parziale = self.model_dir / "parziale"
        parziale.mkdir()
        (parziale / "config.json").write_text("{}", encoding="utf-8")
        (parziale / "openvino_encoder_model.xml").write_bytes(b"<net/>")
        with self._patch_runtime(genai_ok=True, devices=["GPU"]):
            self.assertFalse(openvino_usable(parziale))


class TestDownloadOpenvinoModel(unittest.TestCase):
    """Il download va in temporanea e diventa visibile solo se e' completo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.radice = Path(self.tmp.name)
        self.dest = self.radice / "modello_ir"

    @staticmethod
    def _snapshot(completo: bool):
        def scarica(model_id: str, revision: str | None = None, local_dir: str | None = None):
            if local_dir is None:
                raise ValueError("snapshot_download senza local_dir")
            cartella = Path(local_dir)
            cartella.mkdir(parents=True, exist_ok=True)
            (cartella / "config.json").write_text("{}", encoding="utf-8")
            (cartella / "openvino_encoder_model.xml").write_bytes(b"<net/>")
            if completo:
                (cartella / "openvino_encoder_model.bin").write_bytes(b"pesi-finti")
            else:
                (cartella / "openvino_encoder_model.bin.incomplete").write_bytes(b"a meta'")
                raise OSError("rete interrotta")

        return scarica

    def _temporanee(self) -> list[Path]:
        return [p for p in self.radice.iterdir() if ".tmp-" in p.name]

    def test_download_completo_rinomina_e_non_lascia_temporanee(self):
        with mock.patch("huggingface_hub.snapshot_download", side_effect=self._snapshot(True)) as snap:
            esito = transcription.download_openvino_model(self.dest)
        self.assertEqual(esito, self.dest)
        self.assertTrue((self.dest / "config.json").is_file())
        self.assertTrue((self.dest / "openvino_encoder_model.bin").is_file())
        self.assertEqual(self._temporanee(), [])
        self.assertNotEqual(Path(snap.call_args.kwargs["local_dir"]), self.dest)

    def test_download_interrotto_rimuove_la_parziale(self):
        with (
            mock.patch("huggingface_hub.snapshot_download", side_effect=self._snapshot(False)),
            self.assertRaises(OSError),
        ):
            transcription.download_openvino_model(self.dest)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self._temporanee(), [])

    def test_cartella_parziale_gia_presente_viene_riscaricata(self):
        self.dest.mkdir()
        (self.dest / "config.json").write_text("{}", encoding="utf-8")
        with mock.patch("huggingface_hub.snapshot_download", side_effect=self._snapshot(True)):
            transcription.download_openvino_model(self.dest)
        self.assertTrue((self.dest / "openvino_encoder_model.bin").is_file())
        self.assertEqual(self._temporanee(), [])

    def test_modello_gia_completo_non_riscarica(self):
        _modello_ir_finto(self.dest)
        with mock.patch("huggingface_hub.snapshot_download") as snap:
            transcription.download_openvino_model(self.dest)
        snap.assert_not_called()


class TestWhisperBeamConfig(unittest.TestCase):
    """Beam size di faster-whisper configurabile (env/CLI) e inoltrato al motore."""

    def test_default_beam_matches_config(self):
        import inspect

        from config import DEFAULT_WHISPER_BEAM
        from transcription import transcribe_with_whisper

        sig = inspect.signature(transcribe_with_whisper)
        self.assertEqual(sig.parameters["beam_size"].default, DEFAULT_WHISPER_BEAM)
        self.assertGreaterEqual(DEFAULT_WHISPER_BEAM, 1)

    def test_transcribe_audio_forwards_beam_size(self):
        from transcription import transcribe_audio

        with mock.patch("transcription.transcribe_with_whisper", return_value=("", [])) as m:
            transcribe_audio(Path("audio.mp3"), transcriber="whisper", whisper_beam=2)
        m.assert_called_once()
        self.assertEqual(m.call_args.kwargs.get("beam_size"), 2)

    def test_transcribe_audio_forwards_batch_size(self):
        from transcription import transcribe_audio

        with mock.patch("transcription.transcribe_with_whisper", return_value=("", [])) as m:
            transcribe_audio(Path("audio.mp3"), transcriber="whisper", whisper_batch=4)
        self.assertEqual(m.call_args.kwargs.get("batch_size"), 4)


def _fake_segments(items):
    """Segmenti minimi compatibili con _collect_words (testo + parole)."""
    segs = []
    for words in items:
        seg = mock.MagicMock()
        seg.text = " ".join(w for w, _t in words)
        seg.words = [mock.MagicMock(word=w, start=t) for w, t in words]
        segs.append(seg)
    return segs


class TestBatchedDecoding(unittest.TestCase):
    """Decoding a batch: stesso modello, solo più throughput, mai fatale."""

    def test_default_batch_matches_config(self):
        import inspect

        from config import DEFAULT_WHISPER_BATCH
        from transcription import transcribe_with_whisper

        sig = inspect.signature(transcribe_with_whisper)
        self.assertEqual(sig.parameters["batch_size"].default, DEFAULT_WHISPER_BATCH)
        self.assertGreaterEqual(DEFAULT_WHISPER_BATCH, 0)

    def _run(self, batch_size, pipe_side_effect=None, pipe_exists=True):
        from transcription import _transcribe_with_fallback

        model = mock.MagicMock()
        model.transcribe.return_value = (_fake_segments([[("ciao", 0.0)]]), mock.MagicMock())
        pipe_cls = mock.MagicMock()
        if pipe_side_effect is not None:
            pipe_cls.return_value.transcribe.side_effect = pipe_side_effect
        else:
            pipe_cls.return_value.transcribe.return_value = (
                _fake_segments([[("ciao", 0.0)], [("mondo", 1.0)]]),
                mock.MagicMock(),
            )
        modules = {"faster_whisper": mock.MagicMock(BatchedInferencePipeline=pipe_cls)}
        if not pipe_exists:
            modules = {"faster_whisper": mock.MagicMock(spec=[])}
        with mock.patch.dict(sys.modules, modules):
            words, _info = _transcribe_with_fallback(
                model,
                Path("audio.mp3"),
                language="it",
                beam_size=1,
                vad_filter=True,
                vad_parameters={},
                batch_size=batch_size,
            )
        return words, model, pipe_cls

    def test_batch_used_when_enabled(self):
        words, model, pipe_cls = self._run(batch_size=8)
        pipe_cls.return_value.transcribe.assert_called_once()
        self.assertEqual(pipe_cls.return_value.transcribe.call_args.kwargs.get("batch_size"), 8)
        model.transcribe.assert_not_called()
        self.assertEqual([w["word"] for w in words], ["ciao", "mondo"])

    def test_sequential_when_batch_disabled(self):
        _words, model, pipe_cls = self._run(batch_size=1)
        model.transcribe.assert_called_once()
        pipe_cls.return_value.transcribe.assert_not_called()

    def test_falls_back_to_sequential_on_failure(self):
        # Un guasto del decoding a batch non deve far fallire la trascrizione.
        _words, model, _pipe = self._run(batch_size=8, pipe_side_effect=RuntimeError("boom"))
        model.transcribe.assert_called_once()

    def test_falls_back_when_pipeline_missing(self):
        # Versione di faster-whisper senza BatchedInferencePipeline.
        _words, model, _pipe = self._run(batch_size=8, pipe_exists=False)
        model.transcribe.assert_called_once()

    def test_words_still_extracted_without_word_timestamps(self):
        # Ramo di riserva: nessun timestamp per parola. I token si distribuiscono
        # DENTRO il segmento: lo stesso inizio per tutti produceva decine di
        # parole sullo stesso istante (sottotitoli sovrapposti).
        from transcription import _collect_words

        seg = mock.MagicMock(text="uno due", words=None)
        seg.start = 3.5
        seg.end = 4.5
        words = _collect_words([seg])
        self.assertEqual([w["word"] for w in words], ["uno", "due"])
        self.assertEqual([w["start"] for w in words], [3.5, 4.0])

    def test_senza_word_timestamps_i_tempi_non_sono_tutti_uguali(self):
        from transcription import _collect_words

        seg = mock.MagicMock(text="alfa beta gamma delta", words=None)
        seg.start = 720.45
        seg.end = 723.25
        words = _collect_words([seg])
        inizi = [w["start"] for w in words]
        self.assertEqual(inizi, sorted(inizi))
        self.assertEqual(len(set(inizi)), len(inizi), inizi)
        self.assertGreaterEqual(inizi[0], 720.45)
        self.assertLess(inizi[-1], 723.25)


class TestCudaLibsPreflight(unittest.TestCase):
    """Senza cuBLAS/cuDNN non si deve morire a meta' trascrizione.

    CTranslate2 carica quelle librerie al primo calcolo, non alla costruzione
    del modello: senza il controllo preventivo la run arrivava a decodificare e
    poi falliva con "Library cublas64_12.dll is not found or cannot be loaded".
    """

    def _run(self, mancante, device_explicit=False):
        from transcription import transcribe_with_whisper

        modello = mock.MagicMock()
        faster_whisper = mock.MagicMock(WhisperModel=modello)
        info = mock.MagicMock(language="it", language_probability=0.99)
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": faster_whisper}),
            mock.patch("transcription.cuda_runtime_lib_mancante", return_value=mancante),
            mock.patch("transcription._transcribe_with_fallback", return_value=([], info)),
            mock.patch("transcription._write_raw_transcript"),
        ):
            transcribe_with_whisper(
                Path("audio.mp3"),
                device="cuda",
                compute_type="float16",
                device_explicit=device_explicit,
                openvino_available=False,
            )
        return modello

    def test_missing_libs_fall_back_to_cpu(self):
        modello = self._run("cublas64_12.dll")
        self.assertEqual(modello.call_args.kwargs["device"], "cpu")
        self.assertEqual(modello.call_args.kwargs["compute_type"], "int8")

    def test_explicit_cuda_does_not_fall_back_silently(self):
        # Chi ha chiesto CUDA deve sapere subito perche' non si puo' usare,
        # non ritrovarsi su CPU senza capire.
        with self.assertRaises(RuntimeError):
            self._run("cublas64_12.dll", device_explicit=True)

    def test_libs_present_keeps_cuda(self):
        modello = self._run(None)
        self.assertEqual(modello.call_args.kwargs["device"], "cuda")
        self.assertEqual(modello.call_args.kwargs["compute_type"], "float16")


class TestResolvedTranscriber(unittest.TestCase):
    """Motore RISOLTO: è ciò che finisce nella chiave di cache della trascrizione."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.model_dir = Path(self._tmp.name) / "whisper_openvino_small"

    def _runtime(self, installed: bool):
        return mock.patch.dict(sys.modules, {"openvino_genai": mock.MagicMock() if installed else None})

    def test_explicit_whisper(self):

        with self._runtime(installed=True):
            self.assertEqual(resolved_transcriber("whisper", self.model_dir), "whisper")

    def test_auto_without_runtime(self):

        with self._runtime(installed=False):
            self.assertEqual(resolved_transcriber("auto", self.model_dir), "whisper")

    def test_auto_without_model(self):

        with self._runtime(installed=True):
            self.assertEqual(resolved_transcriber("auto", self.model_dir), "whisper")

    def test_auto_with_model(self):

        _modello_ir_finto(self.model_dir)
        with self._runtime(installed=True):
            self.assertEqual(resolved_transcriber("auto", self.model_dir), "openvino")

    def test_accepts_str_model_dir(self):
        # Una str è il tipo naturale con cui il percorso arriva da argparse.
        # Chiamare .exists() su una str crashava con AttributeError, quindi qui
        # il risultato è verificato anche quando il percorso NON esiste: era
        # esattamente quel ramo a mandare in crash.

        _modello_ir_finto(self.model_dir)
        # Con None la funzione guarda la cartella DI DEFAULT, che su questa
        # macchina puo' contenere un modello vero: la si punta a una cartella
        # vuota per verificare il ramo "nessun modello".
        col_default = mock.patch.object(
            transcription, "DEFAULT_OPENVINO_MODEL_DIR", str(self.model_dir / "no")
        )
        with self._runtime(installed=True), col_default:
            self.assertEqual(resolved_transcriber("auto", str(self.model_dir)), "openvino")
            self.assertEqual(resolved_transcriber("auto", str(self.model_dir / "no")), "whisper")
            self.assertEqual(resolved_transcriber("auto", None), "whisper")

    def test_auto_con_none_guarda_la_cartella_di_default(self):
        # `transcribe_audio` ha openvino_model_dir=None come default: senza
        # questo, 'auto' tornava sempre whisper anche con il modello di default
        # completo, contraddicendo openvino_usable e download_openvino_model.
        _modello_ir_finto(self.model_dir)
        with (
            self._runtime(installed=True),
            mock.patch.object(
                transcription, "DEFAULT_OPENVINO_MODEL_DIR", str(self.model_dir)
            ),
        ):
            self.assertEqual(resolved_transcriber("auto", None), "openvino")

    def test_openvino_explicit_without_model_stays_openvino(self):
        # Il modello verrà scaricato da transcribe_audio: la scelta è comunque
        # OpenVINO, e la cache deve saperlo prima del download.

        with self._runtime(installed=True):
            self.assertEqual(resolved_transcriber("openvino", self.model_dir), "openvino")

    def test_auto_warns_only_with_runtime(self):
        """L'avviso OpenVINO compare solo se il runtime c'è ma il modello manca."""
        from transcription import transcribe_audio

        with (
            self._runtime(installed=True),
            mock.patch("transcription.transcribe_with_whisper", return_value=("", [])),
            mock.patch("transcription.log.warning") as warn,
        ):
            transcribe_audio(Path("a.mp3"), transcriber="auto", openvino_model_dir=self.model_dir)
        self.assertTrue(any("OpenVINO" in str(c.args[0]) for c in warn.call_args_list))

        with (
            self._runtime(installed=False),
            mock.patch("transcription.transcribe_with_whisper", return_value=("", [])),
            mock.patch("transcription.log.warning") as warn,
        ):
            transcribe_audio(Path("a.mp3"), transcriber="auto", openvino_model_dir=self.model_dir)
        self.assertFalse(any("OpenVINO" in str(c.args[0]) for c in warn.call_args_list))

    def test_explicit_openvino_without_runtime_raises(self):
        from transcription import transcribe_audio

        with self._runtime(installed=False), self.assertRaises(RuntimeError):
            transcribe_audio(Path("a.mp3"), transcriber="openvino", openvino_model_dir=self.model_dir)


class TestTranscriptCacheKey(unittest.TestCase):
    """La chiave di cache deve descrivere tutte le scelte che cambiano il testo."""

    def _args(self, **overrides):
        base = {
            "lang": "ita",
            "whisper_model": "small",
            "transcriber": "whisper",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8",
            "whisper_beam": 1,
            "whisper_batch": 8,
            "openvino_device": "GPU",
            "openvino_model_dir": str(Path(tempfile.gettempdir()) / "non_esiste_ov"),
        }
        base.update(overrides)
        return mock.MagicMock(**base)

    def test_key_changes_with_beam_batch_and_compute(self):
        from main import _transcript_cache_key

        base = _transcript_cache_key("a" * 32, self._args())
        self.assertNotEqual(base, _transcript_cache_key("a" * 32, self._args(whisper_beam=5)))
        self.assertNotEqual(base, _transcript_cache_key("a" * 32, self._args(whisper_batch=1)))
        self.assertNotEqual(base, _transcript_cache_key("a" * 32, self._args(whisper_compute_type="float32")))
        self.assertNotEqual(base, _transcript_cache_key("a" * 32, self._args(whisper_device="cuda")))
        self.assertNotEqual(base, _transcript_cache_key("a" * 32, self._args(whisper_model="base")))
        self.assertNotEqual(base, _transcript_cache_key("b" * 32, self._args()))

    def test_auto_and_whisper_agree_when_engine_resolves_to_whisper(self):
        # 'auto' senza modello OpenVINO È faster-whisper: stessa cache, nessuna
        # trascrizione rifatta inutilmente al cambio di flag.
        from main import _transcript_cache_key

        with mock.patch.dict(sys.modules, {"openvino_genai": None}):
            auto = _transcript_cache_key("a" * 32, self._args(transcriber="auto"))
            whisper = _transcript_cache_key("a" * 32, self._args(transcriber="whisper"))
        self.assertEqual(auto, whisper)

    def test_openvino_engine_gets_its_own_key(self):
        # Se il modello IR esiste, 'auto' passa a OpenVINO: la chiave DEVE
        # cambiare, altrimenti si riuserebbe un testo prodotto dall'altro motore.
        from main import _transcript_cache_key

        with tempfile.TemporaryDirectory() as tmp:
            model_dir = _modello_ir_finto(Path(tmp) / "ov")
            with mock.patch.dict(sys.modules, {"openvino_genai": mock.MagicMock()}):
                auto = _transcript_cache_key(
                    "a" * 32, self._args(transcriber="auto", openvino_model_dir=str(model_dir))
                )
                whisper = _transcript_cache_key("a" * 32, self._args(transcriber="whisper"))
        self.assertNotEqual(auto, whisper)
        self.assertIn("openvino", auto)


class TestSpiegaTrascrizioneRifatta(unittest.TestCase):
    """Perché i minuti si rifanno: la run lo dice invece di tacere.

    La chiave contiene hash dell'audio e parametri di decodifica: cambiarne uno
    costa 7 minuti e, prima di questa riga, l'unico segnale era il tempo che
    passava.
    """

    def setUp(self):
        import main

        self._main = main
        self._old_cache_dir = main.CACHE_DIR
        # Una cartella temporanea vera: con mkdtemp la cartella restava li'
        # (su questa macchina %TEMP% e' la radice del progetto, quindi ogni
        # suite lasciava una decina di tmp* fra i file del progetto).
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        main.CACHE_DIR = self._tmpdir = Path(self._tmp.name)
        self.addCleanup(self._restore_cache_dir)

    def _restore_cache_dir(self):
        self._main.CACHE_DIR = self._old_cache_dir

    def _chiave(self, audio_hash="a" * 32, **overrides):
        base = {
            "lang": "ita",
            "whisper_model": "small",
            "transcriber": "whisper",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8",
            "whisper_beam": 1,
            "whisper_batch": 8,
            "openvino_device": "GPU",
            "openvino_model_dir": str(Path(tempfile.gettempdir()) / "non_esiste_ov"),
        }
        base.update(overrides)
        return self._main._transcript_cache_key(audio_hash, mock.MagicMock(**base))

    def _spiega(self, chiave, audio_hash="a" * 32):
        from pipeline_trascrizione import _spiega_trascrizione_rifatta

        return _spiega_trascrizione_rifatta(
            chiave, audio_hash, cache_dir=self._main.CACHE_DIR
        )

    def test_stesso_audio_parametri_diversi_nominati(self):
        in_cache = self._chiave(whisper_batch=16)
        self._main._save_cache(in_cache, {"transcript": "vecchia", "words_raw": []})
        messaggio = self._spiega(self._chiave(whisper_batch=8))
        self.assertIn("stesso audio", messaggio)
        # Direzione esplicita: prima cosa c'era in cache, poi cosa c'è adesso.
        self.assertIn("in cache -> adesso", messaggio)
        self.assertIn("batch: batch16 -> batch8", messaggio)

    def test_modello_diverso_e_una_differenza_di_parametri(self):
        in_cache = self._chiave(whisper_model="large-v3")
        self._main._save_cache(in_cache, {"transcript": "vecchia", "words_raw": []})
        messaggio = self._spiega(self._chiave(whisper_model="small"))
        self.assertIn("modello: large-v3 -> small", messaggio)

    def test_audio_diverso_detto_come_tale(self):
        altro_audio = self._chiave(audio_hash="b" * 32)
        self._main._save_cache(altro_audio, {"transcript": "vecchia", "words_raw": []})
        messaggio = self._spiega(self._chiave())
        self.assertIn("l'audio è cambiato", messaggio)
        self.assertIn("bbbbbbbbbbbb", messaggio)

    def test_prima_volta_per_questo_audio(self):
        self.assertIn("nessuna trascrizione in cache", self._spiega(self._chiave()))

    def test_cache_incompleta_detta_come_tale(self):
        # File presente sotto la chiave giusta ma senza testo dentro (scratch
        # interrotto): il messaggio deve dirlo, non incolpare i parametri.
        chiave = self._chiave()
        self._main._save_cache(chiave, {"words_raw": []})
        self.assertIn("file incompleto", self._spiega(chiave))

    def test_formato_di_chiave_diverso_non_si_indovina(self):
        # Chiave con meno campi e stesso audio: mappare i nomi sarebbe una
        # bugia, quindi il messaggio resta generico invece di indovinare.
        self._main._save_cache("transcript_aaaaaaaaaaaa_ita_small_whisper", {"transcript": "x"})
        self.assertIn("formato di chiave diverso", self._spiega(self._chiave()))

    def test_non_guarda_le_cache_delle_slide(self):
        self._main._save_cache("slides_aaaaaaaaaaaa_300_ita", {"slides": []})
        self.assertIn("nessuna trascrizione in cache", self._spiega(self._chiave()))


class TestAutoBeamPolicy(unittest.TestCase):
    """Beam automatico: veloce quando le ancore vincolano, accurato quando no."""

    def _enabled(self, beam, auto_beam=True):
        import pipeline_beam as m

        return m._beam_auto_enabled(mock.MagicMock(whisper_beam=beam, auto_beam=auto_beam))

    def test_active_only_with_greedy_beam(self):
        self.assertTrue(self._enabled(1))
        # beam 2-5 = l'utente ha già scelto l'accuratezza: non c'è nulla da rifare.
        self.assertFalse(self._enabled(2))
        self.assertFalse(self._enabled(5))

    def test_disabled_by_flag(self):
        self.assertFalse(self._enabled(1, auto_beam=False))

    def test_accurate_beam_needed_when_few_anchors(self):
        import pipeline_beam as m

        self.assertFalse(m._needs_accurate_beam(10, 11))  # 10/10 vincolate: fissata
        self.assertFalse(m._needs_accurate_beam(5, 11))  # 5/10 = 0.5 (soglia)
        self.assertTrue(m._needs_accurate_beam(4, 11))  # 4/10 = 0.4
        self.assertTrue(m._needs_accurate_beam(0, 11))  # nessuna ancora
        self.assertTrue(m._needs_accurate_beam(0, 15))  # nessuna ancora, deck grande

    def test_single_slide_deck_never_escalates(self):
        import pipeline_beam as m

        self.assertFalse(m._needs_accurate_beam(0, 1))

    def test_threshold_is_configurable(self):
        # Con AUTO_BEAM_PINNED_RATIO=1.1 ricade nel percorso accurato anche un
        # deck completamente ancorato: serve per provarlo sui dati reali.
        import pipeline_beam as m

        with mock.patch.object(m, "AUTO_BEAM_PINNED_RATIO", 1.1):
            self.assertTrue(m._needs_accurate_beam(10, 11))


class TestAccurateBeamEscalation(unittest.TestCase):
    """Seconda trascrizione: solo quando il contenuto decide, e mai due volte."""

    def setUp(self):
        import main

        self._main = main
        self._old_cache_dir = main.CACHE_DIR
        # Una cartella temporanea vera: con mkdtemp la cartella restava li'
        # (su questa macchina %TEMP% e' la radice del progetto, quindi ogni
        # suite lasciava una decina di tmp* fra i file del progetto).
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        main.CACHE_DIR = self._tmpdir = Path(self._tmp.name)
        self.addCleanup(self._restore_cache_dir)

    def _restore_cache_dir(self):
        self._main.CACHE_DIR = self._old_cache_dir

    def _args(self, **overrides):
        base = {
            "lang": "ita",
            "whisper_model": "small",
            "transcriber": "whisper",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8",
            "whisper_beam": 1,
            "whisper_batch": 8,
            "auto_beam": True,
            "no_cache": False,
            "openvino_device": "GPU",
            "openvino_model_dir": str(Path(tempfile.gettempdir()) / "non_esiste_ov"),
        }
        base.update(overrides)
        return mock.MagicMock(**base)

    def test_transcribes_with_accurate_beam_and_keeps_both_caches(self):
        m = self._main
        args = self._args()
        key = m._transcript_cache_key("a" * 32, args, beam=m.DEFAULT_WHISPER_BEAM_ACCURATE)
        words = [{"word": "slide", "start": 1.0}]
        with mock.patch.object(m, "transcribe_audio", return_value=("testo", words)) as tr:
            transcript, out_words, note = m._transcribe_with_accurate_beam(Path("a.m4a"), args, key)
        self.assertEqual(transcript, "testo")
        self.assertEqual(out_words, words)
        self.assertEqual(note["accurate_beam"], m.DEFAULT_WHISPER_BEAM_ACCURATE)
        self.assertEqual(tr.call_args.kwargs.get("whisper_beam"), m.DEFAULT_WHISPER_BEAM_ACCURATE)
        self.assertEqual(tr.call_args.kwargs.get("whisper_batch"), 8)
        # La chiave non è quella della decodifica veloce: le due trascrizioni
        # convivono in cache invece di sovrascriversi.
        self.assertNotEqual(key, m._transcript_cache_key("a" * 32, args))
        cached = cast("dict", m._load_cache(key))
        self.assertEqual(cached["words_raw"], words)

    def test_second_call_reuses_cache_without_retranscribing(self):
        m = self._main
        args = self._args()
        key = m._transcript_cache_key("a" * 32, args, beam=m.DEFAULT_WHISPER_BEAM_ACCURATE)
        with mock.patch.object(
            m, "transcribe_audio", return_value=("testo", [{"word": "x", "start": 0.0}])
        ):
            m._transcribe_with_accurate_beam(Path("a.m4a"), args, key)
        with mock.patch.object(m, "transcribe_audio") as tr:
            transcript, _words, note = m._transcribe_with_accurate_beam(Path("a.m4a"), args, key)
        tr.assert_not_called()
        self.assertEqual(transcript, "testo")
        self.assertTrue(note.get("accurate_from_cache"))

    def test_both_transcripts_survive_orphan_cleanup(self):
        m = self._main
        args = self._args()
        greedy = m._transcript_cache_key("a" * 32, args)
        accurate = m._transcript_cache_key("a" * 32, args, beam=m.DEFAULT_WHISPER_BEAM_ACCURATE)
        m._save_cache(greedy, {"transcript": "veloce"})
        m._save_cache(accurate, {"transcript": "accurata"})
        # Entrambe sono cache ATTIVE: cancellare l'accurata a fine run farebbe
        # ripagare una seconda trascrizione a ogni esecuzione.
        from pipeline_cache import clean_orphan_cache

        self.assertEqual(
            clean_orphan_cache({"slides_x", greedy, accurate}, cache_dir=m.CACHE_DIR), 0
        )
        self.assertIsNotNone(m._load_cache(accurate))


class TestBeamAbReport(unittest.TestCase):
    """Il confronto fra le due trascrizioni: la misura registrata e riusata."""

    def setUp(self):
        import main

        self._main = main
        self._old_cache_dir = main.CACHE_DIR
        # Una cartella temporanea vera: con mkdtemp la cartella restava li'
        # (su questa macchina %TEMP% e' la radice del progetto, quindi ogni
        # suite lasciava una decina di tmp* fra i file del progetto).
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        main.CACHE_DIR = self._tmpdir = Path(self._tmp.name)
        self.addCleanup(self._restore_cache_dir)

    def _restore_cache_dir(self):
        self._main.CACHE_DIR = self._old_cache_dir

    def _args(self, **overrides):
        base = {
            "semantic_model": "intfloat/multilingual-e5-large",
            "semantic_cache_dir": str(Path(tempfile.gettempdir()) / "emb"),
            "semantic_window": 4.0,
            "semantic_min_duration": 3.0,
            "semantic_min_z": 0.45,
            "semantic_temperature": 0.15,
            "no_cache": False,
        }
        base.update(overrides)
        return mock.MagicMock(**base)

    def _compare(self, greedy_z, accurate_z):
        import main as m

        def fake(slide_texts, words, total_slides, total_duration, options=None, anchors=None, embed_fn=None):
            z = greedy_z if words == [{"word": "veloce"}] else accurate_z
            if z is None:
                return None
            return {"avg_sim": 0.83, "avg_z": z, "concordance": 0.62, "confusability": 1.0, "blocks": 263.0}

        with mock.patch.object(m, "alignment_quality_from_words", side_effect=fake):
            return m._compare_transcript_alignment(
                self._args(),
                ["slide uno", "slide due"],
                2,
                120.0,
                [{"word": "veloce"}],
                [{"word": "accurata"}],
            )

    def test_accurate_wins_when_better(self):
        note = self._compare(greedy_z=0.70, accurate_z=0.75)
        self.assertEqual(note["would_have_won"], "accurate")
        self.assertAlmostEqual(cast(float, note["delta_avg_z"]), 0.05, places=4)

    def test_greedy_win_is_measured(self):
        # Caso reale (13/09): la decodifica veloce dava un picco PIÙ alto.
        note = self._compare(greedy_z=0.753, accurate_z=0.733)
        self.assertEqual(note["would_have_won"], "greedy")
        self.assertLess(cast(float, note["delta_avg_z"]), 0)

    def test_tie_is_reported_as_tie(self):
        self.assertEqual(self._compare(greedy_z=0.70, accurate_z=0.70)["would_have_won"], "pari")

    def test_unmeasurable_comparison_is_declared(self):
        # Senza segnale non si inventa un vincitore: si dichiara che il
        # confronto non è calcolabile.
        note = self._compare(greedy_z=0.70, accurate_z=None)
        self.assertIn("error", note)
        self.assertNotIn("would_have_won", note)

    def test_report_keeps_the_context_of_the_comparison(self):
        # concordance/confusability restano nel report: su un deck confondibile
        # il confronto è rumore e va riconosciuto come tale.
        note = self._compare(greedy_z=0.70, accurate_z=0.75)
        self.assertEqual(cast(dict, note["greedy"])["confusability"], 1.0)
        self.assertEqual(cast(dict, note["accurate"])["concordance"], 0.62)

    def test_measure_is_cached_and_not_recomputed(self):
        # Due embedding completi per una decisione che non cambia: la misura si
        # fa una volta per audio+slide+modello, poi si legge.
        m = self._main
        args = self._args()
        key = m._beam_ab_cache_key("slides_abc_300_ita", "a" * 32, args)
        m._save_cache(key, {"ab": {"delta_avg_z": -0.02, "would_have_won": "greedy"}})
        with mock.patch.object(m, "alignment_quality_from_words") as q:
            note = m._compare_transcript_alignment(
                args, ["slide"], 2, 100.0, [{"word": "a"}], [{"word": "b"}], key
            )
        q.assert_not_called()
        self.assertTrue(note["from_cache"])
        self.assertEqual(note["delta_avg_z"], -0.02)

    def test_measure_is_written_to_cache(self):
        m = self._main
        args = self._args()
        key = m._beam_ab_cache_key("slides_abc_300_ita", "a" * 32, args)
        self._compare(greedy_z=0.70, accurate_z=0.75)  # scalda la funzione finta
        with mock.patch.object(m, "alignment_quality_from_words", side_effect=self._fake_quality):
            m._compare_transcript_alignment(
                args, ["slide"], 2, 100.0, [{"word": "veloce"}], [{"word": "accurata"}], key
            )
        cached = cast("dict", m._load_cache(key))
        self.assertIn("ab", cached)
        self.assertEqual(cached["ab"]["would_have_won"], "accurate")

    @staticmethod
    def _fake_quality(slide_texts, words, total_slides, total_duration, options=None, anchors=None, embed_fn=None):
        z = 0.70 if words == [{"word": "veloce"}] else 0.75
        return {"avg_sim": 0.83, "avg_z": z, "concordance": 0.62, "confusability": 1.0, "blocks": 263.0}


class TestBeamChoice(unittest.TestCase):
    """La misura decide quale trascrizione usare, senza pagarne una nuova."""

    def _decide(self, ab, accurate_anchors=0, greedy_anchors=0):
        import pipeline_beam as m

        return m._use_accurate_transcript(ab, accurate_anchors, greedy_anchors)

    def test_accurate_wins(self):
        use_accurate, reason = self._decide({"delta_avg_z": 0.05})
        self.assertTrue(use_accurate)
        self.assertIn("accurata ha il segnale migliore", reason)

    def test_fast_wins_so_the_accurate_is_not_used(self):
        # È la richiesta esplicita: se il segnale migliore ce l'ha la veloce,
        # non si paga (né si usa) la decodifica accurata.
        use_accurate, reason = self._decide({"delta_avg_z": -0.0203})
        self.assertFalse(use_accurate)
        self.assertIn("veloce ha il segnale migliore", reason)

    def test_tie_keeps_the_prudent_choice(self):
        use_accurate, _ = self._decide({"delta_avg_z": 0.0})
        self.assertTrue(use_accurate)

    def test_delta_sporco_non_solleva(self):
        for sporco in ("n/d", 10**400, float("nan"), float("inf")):
            with self.subTest(sporco=sporco):
                use_accurate, _ = self._decide({"delta_avg_z": sporco})
                self.assertTrue(use_accurate)

    def test_margin_makes_the_choice_more_prudent(self):
        import pipeline_beam as m

        ab = {"delta_avg_z": 0.02}
        self.assertTrue(self._decide(ab)[0])
        with mock.patch.object(m, "AUTO_BEAM_AB_MARGIN", 0.05):
            self.assertFalse(self._decide(ab)[0])

    def test_new_anchors_trump_the_measurement(self):
        # Le ancore sono riferimenti espliciti: se le trova solo la decodifica
        # accurata, resta quella anche se il proxy di somiglianza preferirebbe
        # la veloce.
        use_accurate, reason = self._decide(
            {"delta_avg_z": -0.30}, accurate_anchors=2, greedy_anchors=1
        )
        self.assertTrue(use_accurate)
        self.assertIn("ancore", reason)

    def test_lost_anchors_beat_a_better_score(self):
        # Caso reale (25/09): la decodifica beam 5 ha saltato 10,4s di parlato con
        # l'annuncio "passiamo slide 2", passando da 2 ancore a 1. Il punteggio
        # (Δ +0.029) non può compensare la perdita: si usa la veloce.
        use_accurate, reason = self._decide(
            {"delta_avg_z": 0.0289}, accurate_anchors=1, greedy_anchors=2
        )
        self.assertFalse(use_accurate)
        self.assertIn("PERSO", reason)
        self.assertIn("1 contro 2", reason)

    def test_lost_anchors_win_over_everything(self):
        # La perdita di ancore è un segnale forte: nessun margine, nessun deck
        # confondibile e nessuna nota di errore la ribaltano.
        ab = {
            "delta_avg_z": 0.9,
            "greedy": {"confusability": 0.0},
            "accurate": {"confusability": 0.0},
        }
        self.assertFalse(self._decide(ab, accurate_anchors=0, greedy_anchors=3)[0])

    def test_equal_anchors_let_the_measurement_decide(self):
        # Stesso numero di ancore: qui il punteggio è l'unica differenza fra le
        # due decodifiche, quindi decide (Δ negativo -> veloce).
        use_accurate, reason = self._decide(
            {"delta_avg_z": -0.40}, accurate_anchors=2, greedy_anchors=2
        )
        self.assertFalse(use_accurate)
        self.assertIn("veloce ha il segnale migliore", reason)

    def test_unmeasurable_comparison_keeps_the_accurate(self):
        use_accurate, reason = self._decide({"error": "qualità non calcolabile"})
        self.assertTrue(use_accurate)
        self.assertIn("non calcolabile", reason)

    def test_confusable_deck_invalidates_the_comparison(self):
        # Deck con slide quasi-duplicate (confusability 1.0): la misura è rumore,
        # quindi il Δ NON decide. Caso reale: Δ +0.029 su confusability 1.0.
        ab = {
            "delta_avg_z": 0.0289,
            "greedy": {"confusability": 1.0},
            "accurate": {"confusability": 1.0},
        }
        use_accurate, reason = self._decide(ab, accurate_anchors=1, greedy_anchors=1)
        self.assertTrue(use_accurate)
        self.assertIn("non affidabile", reason)
        self.assertIn("100%", reason)

    def test_confusability_also_voids_a_negative_delta(self):
        # La stessa misura, quando è rumore, non deve poter far vincere la veloce
        # né far perdere l'accurata: la decisione torna alle ancore/prudenza.
        ab = {
            "delta_avg_z": -0.30,
            "greedy": {"confusability": 0.9},
            "accurate": {"confusability": 0.8},
        }
        use_accurate, reason = self._decide(ab)
        self.assertTrue(use_accurate)
        self.assertIn("non affidabile", reason)

    def test_low_confusability_keeps_the_score_usable(self):
        ab = {
            "delta_avg_z": -0.30,
            "greedy": {"confusability": 0.4},
            "accurate": {"confusability": 0.1},
        }
        use_accurate, reason = self._decide(ab)
        self.assertFalse(use_accurate)
        self.assertIn("veloce ha il segnale migliore", reason)

    def test_confusability_threshold_is_configurable(self):
        import pipeline_beam as m

        ab = {
            "delta_avg_z": -0.30,
            "greedy": {"confusability": 0.4},
            "accurate": {"confusability": 0.1},
        }
        with mock.patch.object(m, "AUTO_BEAM_CONFUSABILITY_MAX", 0.05):
            use_accurate, reason = self._decide(ab)
        self.assertTrue(use_accurate)
        self.assertIn("non affidabile", reason)

    def test_confusability_absent_from_the_cached_measure_is_tolerated(self):
        # Le misure salvate prima di questa regola non hanno il campo: assente =
        # sconosciuto, non "confondibile" (il punteggio resta utilizzabile).
        use_accurate, reason = self._decide({"delta_avg_z": -0.30})
        self.assertFalse(use_accurate)
        self.assertIn("veloce ha il segnale migliore", reason)

    def test_confusability_helper_takes_the_worst_side_and_ignores_garbage(self):
        import pipeline_beam as m

        self.assertIsNone(m._ab_confusability({}))
        self.assertIsNone(m._ab_confusability({"error": "x"}))
        self.assertEqual(m._ab_confusability({"greedy": {"confusability": 0.3}}), 0.3)
        self.assertEqual(
            m._ab_confusability({"greedy": {"confusability": 0.3}, "accurate": {"confusability": 0.8}}),
            0.8,
        )
        self.assertEqual(
            m._ab_confusability({"greedy": {"confusability": "n/d"}, "accurate": {"confusability": 0.2}}),
            0.2,
        )
        self.assertIsNone(m._ab_confusability({"greedy": {"confusability": 10**400}}))
        self.assertIsNone(m._ab_confusability({"greedy": {"confusability": float("inf")}}))
        self.assertIsNone(m._ab_confusability({"greedy": {"confusability": float("nan")}}))
        self.assertEqual(
            m._ab_confusability(
                {"greedy": {"confusability": float("inf")}, "accurate": {"confusability": 0.2}}
            ),
            0.2,
        )

    def test_cache_key_ignores_the_margin_but_not_the_engine(self):
        import main as m

        args = mock.MagicMock(
            semantic_model="intfloat/multilingual-e5-large",
            semantic_window=4.0,
            semantic_min_duration=3.0,
            semantic_temperature=0.15,
        )
        base = m._beam_ab_cache_key("slides_abc_300_ita", "a" * 32, args)
        # Cambiare la soglia di scelta non invalida la misura: è un dato, la
        # decisione si riapplica a ogni run.
        import pipeline_beam

        with mock.patch.object(pipeline_beam, "AUTO_BEAM_AB_MARGIN", 0.9):
            self.assertEqual(base, m._beam_ab_cache_key("slides_abc_300_ita", "a" * 32, args))
        for changed in (
            {"semantic_model": "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"},
            {"semantic_window": 8.0},
            {"semantic_min_duration": 6.0},
            {"semantic_temperature": 0.30},
        ):
            other = m._beam_ab_cache_key("slides_abc_300_ita", "a" * 32, mock.MagicMock(**{**args.__dict__, **changed}))
            self.assertNotEqual(base, other)
        self.assertNotEqual(base, m._beam_ab_cache_key("slides_xyz_300_ita", "a" * 32, args))
        self.assertNotEqual(base, m._beam_ab_cache_key("slides_abc_300_ita", "b" * 32, args))

    def test_cache_key_is_short_with_long_model_path(self) -> None:
        # Il file di cache sta sotto la cartella del progetto: una chiave di
        # ~195 caratteri superava il limite di 260 di Windows con percorsi
        # profondi (OneDrive, nome utente lungo). I campi restano nell'impronta,
        # il nome resta corto e tiene l'hash dell'audio al posto giusto.
        import main as m

        args = mock.MagicMock(
            semantic_model="intfloat/multilingual-e5-large",
            semantic_window=4.0,
            semantic_min_duration=3.0,
            semantic_temperature=0.15,
            openvino_model_dir="C:/Users/Mario Rossi/" + "cartella lunga/" * 12,
        )
        chiave = m._beam_ab_cache_key(
            "slides_abcdef123456_300_ita_v2", "a" * 32, args
        )
        self.assertLess(len(chiave) + len(".json"), 80)
        self.assertTrue(
            chiave.startswith("beamab_slides_abcdef123456_300_ita_v2_aaaaaaaaaaaa_")
        )
        self.assertRegex(chiave, r"_[0-9a-f]{16}$")

    def test_transcript_cache_key_has_no_path_separators(self) -> None:
        # Un repo HuggingFace ("Systran/faster-whisper-small") o un percorso
        # locale non devono mettere una barra nel nome del file di cache:
        # finirebbe in una sottocartella inesistente e la cache fallirebbe.
        import main as m

        base = {
            "transcriber": "whisper",
            "openvino_model_dir": "",
            "openvino_device": "CPU",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8",
            "whisper_beam": 1,
            "whisper_batch": 8,
            "lang": "ita",
        }
        for modello in (
            "Systran/faster-whisper-small",
            "C:\\modelli\\faster-whisper-large",
            "small",
        ):
            with self.subTest(modello=modello):
                args = mock.MagicMock(**base, whisper_model=modello)
                chiave = m._transcript_cache_key("a" * 32, args)
                for cattivo in ("/", "\\", ":"):
                    self.assertNotIn(cattivo, chiave)
                self.assertLess(len(chiave) + len(".json"), 140)
        # I nomi standard restano quelli di prima (cache gia' scritta riusata).
        self.assertTrue(
            m._transcript_cache_key(
                "a" * 32, mock.MagicMock(**base, whisper_model="small")
            ).startswith("transcript_aaaaaaaaaaaa_ita_small_")
        )

    def test_all_cache_keys_stay_short_with_long_options(self) -> None:
        # Guardia per il limite di 260 caratteri di Windows: le chiavi che
        # diventano nomi di file devono restare corte anche con opzioni lunghe.
        import main as m

        args = mock.MagicMock(
            semantic_model="sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
            semantic_window=4.0,
            semantic_min_duration=3.0,
            semantic_temperature=0.15,
            transcriber="whisper",
            openvino_model_dir="C:/Users/Mario Rossi/" + "cartella lunga/" * 10,
            openvino_device="CPU",
            whisper_device="cpu",
            whisper_compute_type="int8",
            whisper_beam=1,
            whisper_batch=8,
            lang="ita",
            whisper_model="mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            dpi=300,
        )
        slides = m._cache_key_slides("a" * 64, args.dpi, args.lang)
        chiavi = (
            slides,
            m._transcript_cache_key("a" * 32, args),
            m._beam_ab_cache_key(slides, "a" * 32, args),
        )
        for chiave in chiavi:
            with self.subTest(chiave=chiave):
                self.assertLess(len(chiave) + len(".json"), 140)
                self.assertNotIn("/", chiave)
                self.assertNotIn("\\", chiave)

    def test_old_long_ab_key_is_cleaned_as_orphan(self) -> None:
        # Le misure A/B scritte con il vecchio nome lungo non sono piu' vive:
        # la pulizia all'avvio le rimuove come orfane e la misura si rifa'.
        import main as m
        from pipeline_cache import clean_orphan_cache

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            vecchia = cache / (
                "beamab_slides_abc_300_ita_v2_aaaaaaaaaaaa_e5_w4.0_d3.0_t0.15"
                "_trwhisper_msmall_dvcpu_ctint8_bm1.json"
            )
            vecchia.write_text("{}", encoding="utf-8")
            args = mock.MagicMock(
                semantic_model="e5", semantic_window=4.0,
                semantic_min_duration=3.0, semantic_temperature=0.15,
                transcriber="whisper", openvino_model_dir="",
                openvino_device="CPU", whisper_device="cpu",
                whisper_compute_type="int8", whisper_beam=1, whisper_batch=8,
                lang="ita", whisper_model="small",
            )
            nuova = m._beam_ab_cache_key("slides_abc_300_ita_v2", "a" * 32, args)
            self.assertNotEqual(vecchia.stem, nuova)
            self.assertEqual(clean_orphan_cache({nuova}, cache), 1)
            self.assertFalse(vecchia.exists())


class TestDecideTranscriber(unittest.TestCase):
    """Ripiego automatico GPU -> CPU: marker dei crash + gate sulla RAM libera.

    Il caso reale e' una morte dentro il codice nativo OpenVINO (nessun
    traceback): senza marker la run dopo riproverebbe identico all'infinito.
    """

    GIUSTA = 10 * 1024**3
    POCA = 100 * 1024**2

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.radice = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.audio = self.radice / "podcast.m4a"
        self.audio.write_bytes(b"finto-audio")
        self.modelli = self.radice / "ir"
        self.modelli.mkdir()
        (self.modelli / "modello.xml").write_bytes(b"x" * 1000)
        # Isolamento: il marker vive nel tmpdir, mai nella .cache/ vera.
        patch_cache = mock.patch.object(transcription, "CACHE_DIR", self.radice)
        patch_cache.start()
        self.addCleanup(patch_cache.stop)

    def _decidi(
        self,
        transcriber: str = "auto",
        ram: int | None = GIUSTA,
        resolved: str = "openvino",
    ) -> tuple[str, str | None]:
        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value=resolved),
            mock.patch.object(transcription, "ram_available_bytes", return_value=ram),
            mock.patch.object(transcription, "openvino_device_available", return_value=True),
        ):
            return transcription.decide_transcriber(transcriber, self.modelli, self.audio)

    def test_cpu_di_default_resta_cpu(self) -> None:
        self.assertEqual(self._decidi(resolved="whisper"), ("whisper", None))

    def test_scelta_esplicita_non_si_discute(self) -> None:
        """--transcriber openvino bypassa marker e gate (via di fuga)."""
        transcription._write_attempt(self.audio)
        motore, motivo = self._decidi(transcriber="openvino", ram=self.POCA)
        self.assertEqual((motore, motivo), ("openvino", None))

    def test_via_libera_senza_marker_e_con_ram(self) -> None:
        self.assertEqual(self._decidi(), ("openvino", None))

    def test_device_assente_manda_su_cpu(self) -> None:
        """Modello IR presente ma iGPU disattivata: ripiega, non muore."""
        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value="openvino"),
            mock.patch.object(transcription, "ram_available_bytes", return_value=self.GIUSTA),
            mock.patch.object(transcription, "openvino_device_available", return_value=False),
        ):
            motore, motivo = transcription.decide_transcriber("auto", self.modelli, self.audio)
        self.assertEqual(motore, "whisper")
        self.assertIn("device", cast(str, motivo))

    def test_poca_ram_manda_su_cpu(self) -> None:
        motore, motivo = self._decidi(ram=self.POCA)
        self.assertEqual(motore, "whisper")
        self.assertIsNotNone(motivo)
        self.assertIn("RAM libera", cast(str, motivo))

    def test_ram_sconosciuta_non_blocca(self) -> None:
        """Sensore rotto = si procede (fail-open), mai un fermo alla cieca."""
        self.assertEqual(self._decidi(ram=None), ("openvino", None))

    def test_crash_precedente_sullo_stesso_audio_manda_su_cpu(self) -> None:
        transcription._write_attempt(self.audio)
        motore, motivo = self._decidi()
        self.assertEqual(motore, "whisper")
        self.assertIsNotNone(motivo)
        self.assertIn("non e' finito", cast(str, motivo))

    def test_marker_di_altro_audio_non_conta(self) -> None:
        altro = self.radice / "altro.m4a"
        altro.write_bytes(b"altro-audio-diverso")
        transcription._write_attempt(altro)
        self.assertEqual(self._decidi(), ("openvino", None))

    def test_marker_corrotto_non_conta(self) -> None:
        (self.radice / "openvino_attempt.json").write_text("{non json", encoding="utf-8")
        self.assertEqual(self._decidi(), ("openvino", None))

    def test_audio_sostituito_non_conta(self) -> None:
        """Stesso nome ma contenuto riscritto: e' un altro lavoro."""
        transcription._write_attempt(self.audio)
        self.audio.write_bytes(b"contenuto-completamente-diverso-e-piu-lungo")
        self.assertEqual(self._decidi(), ("openvino", None))


class TestFallbackIntegrazione(unittest.TestCase):
    """Il fallback dentro transcribe_audio: avviso, CPU vera, marker pulito."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.radice = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.audio = self.radice / "podcast.m4a"
        self.audio.write_bytes(b"finto-audio")
        # Cartella COMPLETA: altrimenti transcribe_audio la ritiene parziale
        # e tenta un download reale da HuggingFace durante il test.
        self.modelli = _modello_ir_finto(self.radice / "ir")
        patch_cache = mock.patch.object(transcription, "CACHE_DIR", self.radice)
        patch_cache.start()
        self.addCleanup(patch_cache.stop)
        # Questi test simulano una GPU presente: senza il device iGPU il nuovo
        # guard di `decide_transcriber` ripiegherebbe su CPU e non raggiungerebbe
        # il percorso OpenVINO che qui si vuole esercitare.
        patch_dev = mock.patch.object(transcription, "openvino_device_available", return_value=True)
        patch_dev.start()
        self.addCleanup(patch_dev.stop)

    def test_modello_mancante_usa_soglia_fissa(self) -> None:
        """Senza cartella modello non si misura: 2 GiB fissi, qui sufficienti."""
        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value="openvino"),
            mock.patch.object(transcription, "ram_available_bytes", return_value=10 * 1024**3),
        ):
            self.assertEqual(
                transcription.decide_transcriber("auto", None, self.audio), ("openvino", None)
            )

    def test_poca_ram_usa_davvero_la_cpu_e_avvisa(self) -> None:
        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value="openvino"),
            mock.patch.object(transcription, "ram_available_bytes", return_value=100 * 1024**2),
            mock.patch.object(transcription, "openvino_usable", return_value=False),
            mock.patch.object(
                transcription, "transcribe_with_whisper", return_value=("testo cpu", [])
            ) as cpu,
            mock.patch.object(transcription, "transcribe_with_openvino") as gpu,
            self.assertLogs("slide2video", level="WARNING") as catturati,
        ):
            uscita = transcription.transcribe_audio(
                self.audio, transcriber="auto", openvino_model_dir=self.modelli
            )
        self.assertEqual(uscita, ("testo cpu", []))
        cpu.assert_called_once()
        gpu.assert_not_called()
        # Stesso valore che userebbe il percorso CPU normale, non un True fisso.
        self.assertFalse(cpu.call_args.kwargs["openvino_available"])
        self.assertIn("faster-whisper su CPU", "\n".join(catturati.output))
        # Nessun tentativo GPU: nessun marker da pulire.
        self.assertFalse((self.radice / "openvino_attempt.json").exists())

    def test_marker_presente_durante_il_tentativo_e_via_dopo(self) -> None:
        visti: list[bool] = []

        def finta_gpu(audio_path: object, **kwargs: object) -> tuple[str, list[dict[str, object]]]:
            visti.append((self.radice / "openvino_attempt.json").exists())
            return ("testo gpu", [])

        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value="openvino"),
            mock.patch.object(transcription, "ram_available_bytes", return_value=10 * 1024**3),
            mock.patch.object(transcription, "transcribe_with_openvino", side_effect=finta_gpu),
        ):
            uscita = transcription.transcribe_audio(
                self.audio, transcriber="auto", openvino_model_dir=self.modelli
            )
        self.assertEqual(uscita, ("testo gpu", []))
        self.assertEqual(visti, [True])
        self.assertFalse((self.radice / "openvino_attempt.json").exists())

    def test_keyboardinterrupt_rilancia_e_pulisce(self) -> None:
        """Ctrl+C non deve avvelenare la prossima run (il finally pulisce)."""
        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value="openvino"),
            mock.patch.object(transcription, "ram_available_bytes", return_value=10 * 1024**3),
            mock.patch.object(
                transcription, "transcribe_with_openvino", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            transcription.transcribe_audio(
                self.audio, transcriber="auto", openvino_model_dir=self.modelli
            )
        self.assertFalse((self.radice / "openvino_attempt.json").exists())


class TestTranscriptRawInCache(unittest.TestCase):
    """Il RAW è per-audio, vive nella cache e una scrittura fallita non è fatale."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.radice = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        patch_cache = mock.patch.object(transcription, "CACHE_DIR", self.radice / ".cache")
        patch_cache.start()
        self.addCleanup(patch_cache.stop)

    def test_due_audio_stessa_cartella_non_si_sovrascrivono(self) -> None:
        uno = self.radice / "uno.m4a"
        due = self.radice / "due.m4a"
        uno.write_bytes(b"a")
        due.write_bytes(b"b")
        self.assertNotEqual(
            transcription.raw_transcript_path(uno),
            transcription.raw_transcript_path(due),
        )
        self.assertEqual(transcription.raw_transcript_path(uno).parent, self.radice / ".cache")

    def test_scrittura_fallita_non_e_fatale(self) -> None:
        audio = self.radice / "podcast.m4a"
        audio.write_bytes(b"a")
        parole = cast(list, [{"word": "ciao", "start": 1.0}])
        with mock.patch.object(
            transcription, "atomic_write_text", side_effect=OSError("disco pieno")
        ):
            self.assertIsNone(transcription._write_raw_transcript(parole, audio))


class TestLoadAudio16k(unittest.TestCase):
    """Decodifica audio in streaming: forma e tipo giusti, niente crash."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.radice = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        # WAV 0.5s, 44.1kHz, stereo, 16-bit: esercita il resampling e il downmix.
        import math
        import struct
        import wave

        self.audio = self.radice / "test.wav"
        sr = 44100
        n = sr // 2
        with wave.open(str(self.audio), "w") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            for i in range(n):
                v = int(32767 * 0.1 * math.sin(2 * math.pi * 440 * i / sr))
                w.writeframes(struct.pack("<hh", v, v))

    def test_decodifica_in_float32_mono_16k(self) -> None:
        import numpy as np

        from transcription import _load_audio_16k

        samples, sr = _load_audio_16k(self.audio)
        self.assertEqual(sr, 16000)
        self.assertEqual(samples.dtype, np.float32)
        # 0.5s a 16kHz = 8000 campioni (con tolleranza del resampler).
        self.assertGreater(samples.shape[0], 7000)
        self.assertLess(samples.shape[0], 9000)
        self.assertLessEqual(float(np.abs(samples).max()), 1.0)


class TestRamAvailable(unittest.TestCase):
    """Il sensore di RAM libera risponde un numero sensato (o None)."""

    def test_su_questa_macchina(self) -> None:
        from hardware import ram_available_bytes, ram_total_bytes

        libera = ram_available_bytes()
        totale = ram_total_bytes()
        if libera is None:
            self.assertIsNone(libera)  # piattaforma senza sensore: fail-open
        else:
            self.assertGreaterEqual(libera, 0)
            if totale:
                self.assertLessEqual(libera, totale)


class TestContrattoAv(unittest.TestCase):
    """faster-whisper chiama av.open(..., metadata_errors='ignore'): l'av
    installato deve accettare quel kwarg, altrimenti la trascrizione muore
    a runtime con TypeError mentre l'import riesce (caso PC LENOVO)."""

    def test_kwarg_accettato(self) -> None:
        try:
            import av
        except ImportError:
            self.skipTest("av non installato in questo ambiente")
            return
        try:
            av.open("file-che-non-esiste-12345.m4a", mode="r", metadata_errors="ignore")
        except TypeError as e:
            self.fail(f"av {av.__version__} non accetta metadata_errors: {e}")
        except Exception:
            pass  # qualsiasi altro errore (file mancante, ecc.) va bene


class TestModelloNonApplicabileAOpenVino(unittest.TestCase):
    """`--whisper-model` non cambia il modello IR di OpenVINO: va detto.

    Il percorso OpenVINO usa un IR gia' convertito (default small). Accettare
    la taglia e non applicarla, in silenzio, fa credere di aver alzato la
    qualita' quando non e' cambiato niente.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.radice = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.audio = self.radice / "podcast.m4a"
        self.audio.write_bytes(b"finto-audio")
        self.modelli = _modello_ir_finto(self.radice / "ir")

    def _chiama(self, model_size: str) -> tuple[str, list[dict[str, object]]]:
        with (
            mock.patch.object(transcription, "resolved_transcriber", return_value="openvino"),
            mock.patch.object(
                transcription, "transcribe_with_openvino", return_value=("testo gpu", [])
            ) as gpu,
        ):
            uscita = transcription.transcribe_audio(
                self.audio,
                transcriber="openvino",
                model_size=model_size,
                openvino_model_dir=self.modelli,
            )
        gpu.assert_called_once()
        return uscita

    def test_taglia_diversa_da_small_avvisa(self) -> None:
        with self.assertLogs("slide2video", level="WARNING") as catturati:
            self._chiama("medium")
        testo = "\n".join(catturati.output)
        self.assertIn("--whisper-model medium", testo)
        self.assertIn("NON si applica", testo)

    def test_small_non_avvisa(self) -> None:
        with self.assertNoLogs("slide2video", level="WARNING"):
            self._chiama("small")


class TestLoadAudioPipeRotta(unittest.TestCase):
    """Se la lettura del PCM solleva, il figlio ffmpeg non resta zombie."""

    class _StdoutRotta:
        def __init__(self) -> None:
            self.chiusa = False

        def read(self, quanti: int) -> bytes:
            raise OSError("pipe rotta")

        def close(self) -> None:
            self.chiusa = True

    class _StderrFinita:
        def read(self) -> bytes:
            return b""

        def close(self) -> None:
            pass

    class _ProcFinto:
        def __init__(self) -> None:
            self.stdout = TestLoadAudioPipeRotta._StdoutRotta()
            self.stderr = TestLoadAudioPipeRotta._StderrFinita()
            self.killato = False
            self.attese = 0
            self._vivo = True

        def poll(self) -> int | None:
            return None if self._vivo else -9

        def kill(self) -> None:
            self.killato = True
            self._vivo = False

        def wait(self) -> int:
            self.attese += 1
            return -9

    def test_letto_errore_finchiuso_e_atteso(self) -> None:
        proc = self._ProcFinto()
        with (
            mock.patch("shutil.which", return_value="/ffmpeg"),
            mock.patch.object(transcription.subprocess, "Popen", return_value=proc),
            self.assertRaisesRegex(OSError, "pipe rotta"),
        ):
            transcription._load_audio_16k(Path("audio.wav"))
        # Prima il wait() stava DOPO il finally: con l'eccezione veniva saltato
        # e il processo restava zombie. Deve essere chiamato una volta, anche
        # se la lettura e' fallita.
        self.assertTrue(proc.killato)
        self.assertEqual(proc.attese, 1)
        self.assertTrue(proc.stdout.chiusa)


class TestIndiceCorrezioneNomi(unittest.TestCase):
    def test_indice_equivalente_all_implementazione_lenta(self) -> None:
        """L'indice wildcard/cancellazioni deve dare gli stessi vicini.

        `_distanza_le_1` e' l'oracle lento lasciato nel modulo: se l'indice
        veloce cambia, qui si vede subito senza dover guardingare un deck reale.
        """
        import random

        casuale = random.Random(11)
        alfabeto = "abcde"
        vocabolario = {
            "".join(casuale.choice(alfabeto) for _ in range(casuale.randint(4, 8)))
            for _ in range(150)
        }
        parole = ["".join(casuale.choice(alfabeto) for _ in range(casuale.randint(4, 8))) for _ in range(200)]

        # Occorre passare per LA FUNZIONE DI PRODUZIONE: ricostruire l'indice
        # dentro il test lo rendeva vacuo (un bug nell'indice veloce non si
        # vedeva, perche' il test usava il suo indice, non quello del modulo).
        words = [{"word": p, "start": float(i)} for i, p in enumerate(parole)]
        correzioni: list[str] = []
        transcription.correct_transcript_names(
            words, vocabolario=dict.fromkeys(vocabolario, 2), correzioni=correzioni
        )
        corrette = {c.split(" -> ")[0] for c in correzioni}
        for parola in parole:
            attesi = {
                c for c in vocabolario if transcription._distanza_le_1(parola, c)
            }
            # Un vicino solo -> correzione; zero o due -> la parola resta.
            if len(attesi) == 1 and parola not in vocabolario:
                self.assertIn(parola, corrette, f"mancata correzione di {parola!r}")
            else:
                self.assertNotIn(parola, corrette, f"correzione indebita di {parola!r}")


class TestFallbackPydub8Bit(unittest.TestCase):
    def test_silenzio_8_bit_resta_zero(self) -> None:
        """Il PCM 8 bit e' unsigned: il centro e' 128, non 0.

        `set_sample_width(2)` lo mappa a -32768, e il vecchio fallback
        restituiva -1.0 per il silenzio (il modello sentiva un tono pieno).
        """
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            audio = Path(td) / "silenzio.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(1)
                wav.setframerate(16000)
                wav.writeframes(b"\x80" * 160)
            with mock.patch("shutil.which", return_value=None):
                samples, sr = transcription._load_audio_16k(audio)
            # pydub apre il file e non lo chiude: il wav restava "in uso" fino
            # alla garbage collection, e su Windows il rename qui sotto (come
            # la pulizia della cartella temporanea) falliva con PermissionError.
            audio.rename(audio.with_name("spostato.wav"))
        self.assertEqual(sr, 16000)
        self.assertLess(float(np.max(np.abs(samples))), 0.01)


class TestCartellaModelloNonCancellabile(unittest.TestCase):
    """Il download non deve cancellare cartelle che non sono un modello.

    --openvino-model-dir prende un percorso libero e il download elimina
    quello che trova per rifarlo: prima della guardia un refuso
    (--openvino-model-dir .) faceva rmtree sul progetto o sulla cartella
    personale, non su un modello.
    """

    def test_il_progetto_non_si_cancella(self):
        motivo = transcription._motivo_non_cancellabile(transcription.BASE_DIR)
        self.assertIsNotNone(motivo)
        self.assertIn('progetto', motivo or '')

    def test_cartella_personale_non_si_cancella(self):
        self.assertIsNotNone(transcription._motivo_non_cancellabile(Path.home()))

    def test_file_dell_utente_fuori_cache_non_si_cancellano(self):
        with tempfile.TemporaryDirectory() as td:
            cartella = Path(td) / 'documenti'
            cartella.mkdir()
            (cartella / 'tesi.docx').write_bytes(b'contenuto')
            # BASE_DIR finto accanto alla cartella: dove finisce il temp
            # dipende dalla macchina (in sandbox ripiega sulla cwd, cioe' sul
            # progetto: vedi aiuti_test.progetto_finto_accanto). Senza, la
            # cartella di prova sarebbe DENTRO il progetto e si verificherebbe
            # l'altro ramo della guardia.
            with mock.patch.object(
                transcription, 'BASE_DIR', aiuti_test.progetto_finto_accanto(td)
            ):
                motivo = transcription._motivo_non_cancellabile(cartella)
                self.assertIn('non contiene un modello', motivo or '')
                with self.assertRaises(RuntimeError) as ctx:
                    transcription.download_openvino_model(cartella, 'un/modello')
                self.assertIn('non la elimino', str(ctx.exception))
            self.assertTrue((cartella / 'tesi.docx').exists())

    def test_file_al_posto_della_cartella_non_si_cancella(self):
        with tempfile.TemporaryDirectory() as td:
            percorso = Path(td) / 'modello.bin'
            percorso.write_bytes(b'pesi')
            motivo = transcription._motivo_non_cancellabile(percorso)
            self.assertIn('non una cartella', motivo or '')
            with self.assertRaises(RuntimeError) as ctx:
                transcription.download_openvino_model(percorso, 'un/modello')
            self.assertIn('non una cartella', str(ctx.exception))
            self.assertTrue(percorso.exists())

    def test_percorso_con_un_file_in_mezzo_diventa_un_messaggio(self):
        with tempfile.TemporaryDirectory() as td:
            blocco = Path(td) / 'blocco'
            blocco.write_bytes(b'non una cartella')
            destinazione = blocco / 'modello'
            with self.assertRaises(RuntimeError) as ctx:
                transcription.download_openvino_model(destinazione, 'un/modello')
            messaggio = str(ctx.exception)
            self.assertIn('Impossibile preparare la cartella', messaggio)
            self.assertTrue(blocco.is_file())

    def test_repository_git_non_si_cancella(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / '.git').mkdir()
            motivo = transcription._motivo_non_cancellabile(Path(td))
            self.assertIn('repository git', motivo or '')

    def test_cartella_vuota_fuori_cache_si_puo_riscaricare(self):
        with tempfile.TemporaryDirectory() as td:
            cartella = Path(td) / 'nuova'
            cartella.mkdir()
            self.assertIsNone(transcription._motivo_non_cancellabile(cartella))

    def test_modello_parziale_fuori_cache_si_puo_riscaricare(self):
        with tempfile.TemporaryDirectory() as td:
            cartella = _modello_ir_finto(Path(td) / 'parziale')
            self.assertTrue(transcription.openvino_model_complete(cartella))
            self.assertIsNone(transcription._motivo_non_cancellabile(cartella))

    def test_dentro_la_cache_si_cancella_anche_senza_marche_di_modello(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / 'cache'
            cartella = cache / 'whisper_openvino_small'
            cartella.mkdir(parents=True)
            (cartella / 'avanzi.log').write_text('x', encoding='utf-8')
            with mock.patch.object(transcription, 'CACHE_DIR', cache):
                self.assertIsNone(transcription._motivo_non_cancellabile(cartella))

    def test_documentazione_del_progetto_non_si_cancella(self):
        """`--openvino-model-dir docs` non deve eliminare la documentazione.

        Prima bastava un .json qualsiasi (docs/ ne ha uno) perche' la cartella
        passasse per "un modello": il rmtree portava via le pagine del
        progetto. Riprodotto: `_motivo_non_cancellabile(BASE_DIR / 'docs')`
        rispondeva None, cioe' "cancellabile".
        """
        motivo = transcription._motivo_non_cancellabile(transcription.BASE_DIR / 'docs')
        self.assertIn('dentro il progetto', motivo or '')

    def test_un_json_qualsiasi_non_e_un_modello(self):
        """`docs/` contiene un .json (il diagramma) e bastava quello.

        Il config di un modello resta una prova (vedi
        test_cartella_parziale_gia_presente_viene_riscaricata): un .json
        qualsiasi no.
        """
        with tempfile.TemporaryDirectory() as td:
            cartella = Path(td) / 'architettura'
            cartella.mkdir()
            (cartella / 'sync-video-architecture.json').write_text('{}', encoding='utf-8')
            # Stesso motivo del test sopra: BASE_DIR finto accanto alla
            # cartella, cosi' si verifica il ramo dichiarato anche in sandbox.
            with mock.patch.object(
                transcription, 'BASE_DIR', aiuti_test.progetto_finto_accanto(td)
            ):
                motivo = transcription._motivo_non_cancellabile(cartella)
            self.assertIn('non contiene un modello', motivo or '')

    def test_struttura_del_progetto_non_si_cancella(self):
        motivo = transcription._motivo_non_cancellabile(transcription.BASE_DIR / 'src')
        self.assertIn('dentro il progetto', motivo or '')

    def test_un_modello_dentro_il_progetto_si_puo_riscaricare(self):
        """La guardia ferma le cartelle del progetto che non sono modelli, non
        i pesi messi in `modelli/`: interrompere un download li' dentro e poi
        non poterlo rifare sarebbe un vicolo cieco."""
        with tempfile.TemporaryDirectory() as td:
            progetto = (Path(td) / 'progetto').resolve()
            progetto.mkdir()
            (progetto / 'main.py').write_text('', encoding='utf-8')
            cartella = _modello_ir_finto(progetto / 'modelli' / 'openvino')
            with mock.patch.object(transcription, 'BASE_DIR', progetto):
                self.assertIsNone(transcription._motivo_non_cancellabile(cartella))

    def test_collegamento_simbolico_non_si_cancella(self):
        with tempfile.TemporaryDirectory() as td:
            vero = Path(td) / 'vero'
            vero.mkdir()
            collegamento = Path(td) / 'collegamento'
            try:
                collegamento.symlink_to(vero, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('servono privilegi per i collegamenti simbolici su Windows')
            motivo = transcription._motivo_non_cancellabile(collegamento)
            self.assertIn('collegamento simbolico', motivo or '')


class TestLinkSimboliciNegatiAlDownload(unittest.TestCase):
    """Su Windows senza Developer Mode il download parallelo dei pesi puo'
    fallire su os.symlink (WinError 1314). I pesi sono gia' scaricati: un
    secondo tentativo copia i file. Prima il primo avvio moriva qui."""

    @staticmethod
    def _errore_1314() -> OSError:
        errore = OSError('[WinError 1314] Il privilegio richiesto non appartiene al client')
        errore.winerror = 1314
        return errore

    def test_riprova_una_volta_se_i_link_sono_negati(self) -> None:
        finto = object()
        with mock.patch(
            'faster_whisper.WhisperModel', side_effect=[self._errore_1314(), finto]
        ) as modello:
            self.assertIs(transcription._apri_modello_whisper('small', device='cpu'), finto)
        self.assertEqual(modello.call_count, 2)

    def test_altri_errori_non_si_riprovano(self) -> None:
        with (
            mock.patch('faster_whisper.WhisperModel', side_effect=PermissionError('Accesso negato')) as modello,
            self.assertRaises(PermissionError),
        ):
            transcription._apri_modello_whisper('small', device='cpu')
        self.assertEqual(modello.call_count, 1)


if __name__ == '__main__':
    unittest.main()
