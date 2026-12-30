#!/usr/bin/env python3
"""Cache HuggingFace: se la home non e' scrivibile si usa quella del progetto.

Regressione della run in cui faster-whisper moriva con
``PermissionError: [WinError 5] Accesso negato: C:\\Users\\...\\.cache\\huggingface``
perche' il processo girava a bassa integrita' (cartella di progetto etichettata
Low) e ``huggingface_hub`` puntava comunque a ``~/.cache/huggingface``.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import config
import pipeline_prefetch
import transcription


class TestSceltaCacheHuggingFace(unittest.TestCase):
    def test_home_non_scrivibile_ripiega_sul_progetto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fantasma = Path(tmp) / "home-hub"
            progetto = Path(tmp) / ".cache"
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(config, "CACHE_DIR", progetto),
                mock.patch.object(config, "_cache_hub_default", return_value=fantasma),
                mock.patch.object(config, "_cartella_scrivibile", return_value=False),
                mock.patch("huggingface_hub.constants.HF_HUB_CACHE", str(fantasma)),
            ):
                self.assertEqual(
                    config._cache_hub_huggingface(),
                    progetto / "huggingface" / "hub",
                )

    def test_home_scrivibile_resta_la_cache_di_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "home-hub"
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(config, "_cache_hub_default", return_value=hub),
                mock.patch.object(config, "_cartella_scrivibile", return_value=True),
                mock.patch("huggingface_hub.constants.HF_HUB_CACHE", str(hub)),
            ):
                self.assertEqual(config._cache_hub_huggingface(), hub)

    def test_scelta_esplicita_dell_utente_non_viene_sostituita(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            esplicita = Path(tmp) / "mio-hub"
            with (
                mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(esplicita)}, clear=True),
                mock.patch.object(config, "_cartella_scrivibile") as sonda,
                mock.patch("huggingface_hub.constants.HF_HUB_CACHE", ""),
            ):
                self.assertEqual(config._cache_hub_huggingface(), esplicita)
                sonda.assert_not_called()

    def test_prepara_imposta_HF_HOME_nel_progetto_se_la_home_non_si_scrive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            progetto = Path(tmp) / ".cache"
            home_hub = Path(tmp) / "home"
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(config, "CACHE_DIR", progetto),
                mock.patch.object(config, "_cache_hub_default", return_value=home_hub),
                mock.patch.object(config, "_cartella_scrivibile", return_value=False),
                mock.patch.object(config, "_HF_HOME_AUTOMATICO", None),
                mock.patch("huggingface_hub.constants.HF_HUB_CACHE", str(home_hub)),
            ):
                config._prepara_cache_huggingface()
                self.assertEqual(
                    os.environ.get("HF_HOME"),
                    str(progetto / "huggingface"),
                )
                self.assertEqual(
                    config._cache_hub_huggingface(),
                    progetto / "huggingface" / "hub",
                )

    def test_prepara_non_tocca_HF_HOME_esplicito(self) -> None:
        with (
            mock.patch.dict(os.environ, {"HF_HOME": "/scelto-da-me"}, clear=True),
            mock.patch.object(config, "_cartella_scrivibile") as sonda,
            mock.patch.object(config, "_HF_HOME_AUTOMATICO", None),
        ):
            config._prepara_cache_huggingface()
            self.assertEqual(os.environ.get("HF_HOME"), "/scelto-da-me")
            sonda.assert_not_called()

    def test_prepara_lascia_stare_la_home_scrivebile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "home-hub"
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(config, "_cache_hub_default", return_value=hub),
                mock.patch.object(config, "_cartella_scrivibile", return_value=True),
                mock.patch.object(config, "_HF_HOME_AUTOMATICO", None),
            ):
                config._prepara_cache_huggingface()
                self.assertNotIn("HF_HOME", os.environ)

    def test_HF_HOME_automatico_vince_sulla_costante_calcolata_prima(self) -> None:
        # Se huggingface_hub e' stato importato prima di config, la sua
        # costante HF_HUB_CACHE punta ancora alla cache della home non
        # scrivibile: la scelta automatica del progetto deve comunque vincere.
        # `_cache_hub_default` si fissa qui: senza patch il test passava su
        # Windows (Path.home() fallisce con l'ambiente svuotato) e falliva su
        # Linux, dove pwd risolve sempre la home (CI rossa del 18/12).
        with tempfile.TemporaryDirectory() as tmp:
            progetto = Path(tmp) / ".cache"
            vecchia_home = Path(tmp) / "vecchia-home"
            with (
                mock.patch.dict(
                    os.environ,
                    {"HF_HOME": str(progetto / "huggingface")},
                    clear=True,
                ),
                mock.patch.object(
                    config, "_HF_HOME_AUTOMATICO", str(progetto / "huggingface")
                ),
                mock.patch.object(config, "_cache_hub_default", return_value=vecchia_home),
                mock.patch("huggingface_hub.constants.HF_HUB_CACHE", str(vecchia_home)),
            ):
                self.assertEqual(
                    config._cache_hub_huggingface(),
                    progetto / "huggingface" / "hub",
                )


class TestCachePassataAlMotore(unittest.TestCase):
    def test_whisper_model_riceve_download_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio")
            chiamate: list[dict[str, object]] = []

            class ModelloFinto:
                def __init__(self, *_a: object, **kw: object) -> None:
                    chiamate.append(kw)

                def transcribe(self, *_a: object, **_k: object) -> tuple[list, dict]:
                    return [], {}

            info = mock.Mock(language="it", language_probability=0.99)
            cache = base / "hf"
            with (
                mock.patch.object(transcription, "CACHE_DIR", base),
                mock.patch.object(
                    transcription, "_cache_hub_huggingface", return_value=cache
                ),
                mock.patch("faster_whisper.WhisperModel", ModelloFinto),
                mock.patch.object(transcription, "openvino_usable", return_value=False),
                mock.patch.object(
                    transcription,
                    "_transcribe_with_fallback",
                    return_value=([], info),
                ),
                mock.patch.object(transcription, "_warn_cpu_transcription"),
            ):
                transcription.transcribe_with_whisper(
                    audio, device="cpu", compute_type="int8"
                )
            self.assertTrue(chiamate)
            self.assertEqual(
                [c.get("download_root") for c in chiamate], [str(cache)]
            )

    def test_permission_error_diventa_un_errore_azionabile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio")
            cache = base / "hf"

            class ModelloFinto:
                def __init__(self, *_a: object, **_k: object) -> None:
                    raise PermissionError("Accesso negato")

            with (
                mock.patch.object(
                    transcription, "_cache_hub_huggingface", return_value=cache
                ),
                mock.patch("faster_whisper.WhisperModel", ModelloFinto),
                mock.patch.object(transcription, "openvino_usable", return_value=False),
                self.assertRaisesRegex(
                    RuntimeError, "Cache del modello Whisper non scrivibile"
                ),
            ):
                transcription.transcribe_with_whisper(
                    audio, device="cpu", compute_type="int8"
                )

    def test_prefetch_whisper_usa_la_cache_scelta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            args = SimpleNamespace(
                semantic_model="e5",
                semantic_cache_dir=str(base / "emb"),
                semantic_model_alternate="",
                whisper_model="small",
                openvino_model_dir=str(base / "ov"),
                transcriber="whisper",
            )
            cache = base / "hf"
            with (
                mock.patch.object(pipeline_prefetch, "IS_ARM", False),
                mock.patch.object(
                    pipeline_prefetch, "whisper_repo", return_value="Systran/faster-whisper-small"
                ),
                mock.patch.object(
                    pipeline_prefetch, "_cache_hub_huggingface", return_value=cache
                ),
                mock.patch("semantic_sync._load_embed_model", return_value=object()),
                mock.patch("huggingface_hub.snapshot_download") as scarica,
            ):
                self.assertTrue(pipeline_prefetch._prefetch_models(args))
            scarica.assert_called_once()
            self.assertEqual(
                scarica.call_args.kwargs.get("cache_dir"), str(cache)
            )
            # Un thread solo: con il download parallelo huggingface_hub ha una
            # corsa nel controllo dei link simbolici su Windows senza Developer
            # Mode (WinError 1314) e il prefetch dichiarava i pesi non pronti
            # con la cache gia' piena.
            self.assertEqual(scarica.call_args.kwargs.get("max_workers"), 1)


if __name__ == "__main__":
    unittest.main()
