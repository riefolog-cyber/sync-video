"""Caratterizzazione di `pipeline_trascrizione_fase`.

Fase 2: cache della trascrizione (normale, ricucita, nome equivalente),
decodifica se manca, e fallback delle parole raw.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pipeline_trascrizione_fase as fase
from chunks import Word


def _args(**extra: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "no_cache": False,
        "lang": "ita",
        "whisper_model": "small",
        "transcriber": "whisper",
        "openvino_model_dir": "",
        "openvino_device": "CPU",
        "whisper_device": "cpu",
        "whisper_compute_type": "int8",
        "whisper_beam": 5,
        "whisper_batch": 8,
    }
    base.update(extra)
    return SimpleNamespace(**base)


def _parole() -> list[Word]:
    return [{"word": "ciao", "start": 1.0}]


class TestCaricaOTrascrivi(unittest.TestCase):
    def _kwargs(self, **over: object) -> SimpleNamespace:
        base: dict[str, object] = {
            "audio_path": Path("a.m4a"),
            "audio_hash": "hash_audio",
            "num_slides": 2,
            "total_duration": 10.0,
            "cache_key_transcript": "tr",
            "cache_key_transcript_gap": "tr_gap",
            "chiave_trascrizione_equivalente": None,
            "chiave_parole_effettiva": "tr",
            "load_cache": mock.Mock(return_value=None),
            "save_cache": mock.Mock(),
            "transcribe_audio": mock.Mock(return_value=("testo", _parole())),
            "spiega_rifatta": mock.Mock(return_value="audio nuovo"),
            "avviso_materiale_poco_denso": mock.Mock(),
            "transcript_params": mock.Mock(return_value={"audio": "hash_audio"}),
        }
        base.update(over)
        return SimpleNamespace(**base)

    def test_cache_con_zone_ricucite(self) -> None:
        cached = {
            "transcript": "ricucito",
            "words_raw": _parole(),
            "zones_tentate": ["z1", "z2"],
        }
        carica = mock.Mock(return_value=cached)
        kw = self._kwargs(load_cache=carica)
        esito = fase.carica_o_trascrivi(_args(), **vars(kw))

        self.assertEqual(esito.transcript, "ricucito")
        self.assertEqual(esito.words_raw, _parole())
        self.assertEqual(esito.zones_tentate, ["z1", "z2"])
        self.assertTrue(esito.da_cache)
        self.assertTrue(esito.da_cache_zone)
        self.assertEqual(esito.chiave_parole_effettiva, "tr_gap")
        carica.assert_called_once_with("tr_gap")
        kw.transcribe_audio.assert_not_called()
        kw.save_cache.assert_not_called()
        kw.avviso_materiale_poco_denso.assert_called_once_with(2, 10.0)

    def test_cache_normale_senza_zone(self) -> None:
        carica = mock.Mock(side_effect=lambda chiave: {"transcript": "da_cache"} if chiave == "tr" else None)
        kw = self._kwargs(load_cache=carica)
        esito = fase.carica_o_trascrivi(_args(), **vars(kw))

        self.assertEqual(esito.transcript, "da_cache")
        self.assertTrue(esito.da_cache)
        self.assertFalse(esito.da_cache_zone)
        self.assertEqual(esito.zones_tentate, [])
        self.assertEqual(esito.chiave_parole_effettiva, "tr")
        kw.transcribe_audio.assert_not_called()

    def test_cache_con_nome_equivalente(self) -> None:
        carica = mock.Mock(
            side_effect=lambda chiave: {"transcript": "vecchia"} if chiave == "tr_vecchia" else None
        )
        kw = self._kwargs(
            load_cache=carica,
            chiave_trascrizione_equivalente="tr_vecchia",
        )
        esito = fase.carica_o_trascrivi(_args(), **vars(kw))

        self.assertEqual(esito.transcript, "vecchia")
        self.assertEqual(esito.chiave_parole_effettiva, "tr_vecchia")
        self.assertTrue(esito.da_cache)
        self.assertFalse(esito.da_cache_zone)

    def test_no_cache_decodifica_e_non_salva(self) -> None:
        kw = self._kwargs()
        esito = fase.carica_o_trascrivi(_args(no_cache=True), **vars(kw))

        kw.load_cache.assert_not_called()
        kw.save_cache.assert_not_called()
        kw.transcribe_audio.assert_called_once()
        self.assertEqual(esito.transcript, "testo")
        self.assertEqual(esito.words_raw, _parole())
        self.assertFalse(esito.da_cache)
        self.assertFalse(esito.da_cache_zone)
        self.assertEqual(esito.chiave_parole_effettiva, "tr")

    def test_cache_mancante_decodifica_e_salva(self) -> None:
        args = _args()
        kw = self._kwargs()
        esito = fase.carica_o_trascrivi(args, **vars(kw))

        tr = kw.transcribe_audio
        tr.assert_called_once()
        self.assertEqual(tr.call_args.args[0], Path("a.m4a"))
        self.assertEqual(tr.call_args.kwargs["language"], "ita")
        self.assertEqual(tr.call_args.kwargs["whisper_beam"], 5)
        self.assertEqual(tr.call_args.kwargs["openvino_model_dir"], Path(""))
        kw.save_cache.assert_called_once_with(
            "tr",
            {
                "transcript": "testo",
                "words_raw": _parole(),
                "params": {"audio": "hash_audio"},
            },
        )
        self.assertEqual(esito.transcript, "testo")
        self.assertEqual(esito.chiave_parole_effettiva, "tr")
        kw.spiega_rifatta.assert_called_once_with("tr", "hash_audio")


class TestRecuperaParoleRaw(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.audio = self.base / "a.m4a"
        self.raw = self.base / "transcript_raw.txt"
        self.audio.write_bytes(b"audio")
        self.raw.write_text("ciao [1.0s]\n", encoding="utf-8")

    def _call(
        self,
        words_raw: list[Word] | None = None,
        *,
        no_cache: bool = False,
    ) -> tuple[list[Word] | None, mock.Mock, mock.Mock]:
        args = _args(no_cache=no_cache)
        percorso = mock.Mock(return_value=self.raw)
        parse = mock.Mock(return_value=_parole())
        esito = fase.recupera_parole_raw(
            args,
            self.audio,
            words_raw,
            raw_transcript_path=percorso,
            parse_transcript_raw=parse,
        )
        return esito, percorso, parse

    def test_raw_nuovo_viene_letto(self) -> None:
        os.utime(self.raw, (self.audio.stat().st_atime + 10, self.audio.stat().st_mtime + 10))
        esito, percorso, parse = self._call()
        percorso.assert_called_once_with(self.audio)
        parse.assert_called_once_with(self.raw)
        self.assertEqual(esito, _parole())

    def test_raw_vecchio_ignorato_con_avviso(self) -> None:
        os.utime(self.raw, (self.audio.stat().st_mtime - 100, self.audio.stat().st_mtime - 100))
        with self.assertLogs("slide2video", level="WARNING") as log:
            esito, _percorso, parse = self._call()
        parse.assert_not_called()
        self.assertIsNone(esito)
        self.assertTrue(any("trascr" in r.getMessage().lower() or "RAW" in r.getMessage() for r in log.records))

    def test_raw_assente_non_cambia_nulla(self) -> None:
        self.raw.unlink()
        esito, _percorso, parse = self._call()
        parse.assert_not_called()
        self.assertIsNone(esito)

    def test_no_cache_non_legge_il_raw(self) -> None:
        percorso = mock.Mock(return_value=self.raw)
        parse = mock.Mock(return_value=_parole())
        esito = fase.recupera_parole_raw(
            _args(no_cache=True),
            self.audio,
            None,
            raw_transcript_path=percorso,
            parse_transcript_raw=parse,
        )
        percorso.assert_not_called()
        parse.assert_not_called()
        self.assertIsNone(esito)

    def test_parole_gia_presenti_non_rileggono_il_raw(self) -> None:
        gia = _parole()
        esito, percorso, parse = self._call(gia)
        percorso.assert_not_called()
        parse.assert_not_called()
        self.assertEqual(esito, gia)


if __name__ == "__main__":
    unittest.main()
