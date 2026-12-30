"""Caratterizzazione di `pipeline_preparazione.prepara_input`.

Fase di preparazione degli input: validazione, conversione PPT, hash, chiavi di
cache e pulizia all'avvio. Qui si fissa il comportamento e si controlla che le
funzioni iniettate da main (e sostituite dai test) siano davvero chiamate.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pipeline_preparazione as prep


def _args(**extra: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "pdf_path": Path("presentazione.pdf"),
        "pdf": "presentazione.pdf",
        "audio": None,
        "fallback_senza_grafica": False,
        "no_cache": False,
        "dpi": 300,
        "lang": "ita",
    }
    base.update(extra)
    return SimpleNamespace(**base)


class TestPreparaInput(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.pdf = self.base / "presentazione.pdf"
        self.pdf.write_bytes(b"pdf")
        self.audio = self.base / "voce.m4a"
        self.audio.write_bytes(b"audio")
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(prep, "_cache_key_slides", return_value="slides_key").start()
        mock.patch.object(
            prep,
            "_transcript_cache_key",
            side_effect=lambda audio_hash, args, beam=None: (
                "transcript_accurate" if beam else "transcript"
            ),
        ).start()
        mock.patch.object(prep, "_beam_ab_cache_key", return_value="beamab_key").start()
        mock.patch.object(prep, "_transcript_params", return_value={"audio": "x"}).start()
        self.embed = mock.patch.object(prep, "set_embed_cache_enabled").start()

    def _call(self, args: SimpleNamespace, **overrides: object) -> prep.PreparazioneInput | None:
        parametri: dict[str, object] = {
            "base_dir": self.base,
            "cache_dir": self.base / "cache",
            "find_presentation_file": mock.Mock(return_value=None),
            "find_audio_file": mock.Mock(return_value=self.audio),
            "convert_presentation_to_pdf": mock.Mock(return_value=self.pdf),
            "primo_avvio_senza_materiali": mock.Mock(),
            "file_hash": mock.Mock(side_effect=lambda p: "hash_" + p.suffix.lstrip(".")),
            "trascrizione_equivalente": mock.Mock(return_value=None),
            "clean_orphan_cache": mock.Mock(return_value=0),
        }
        parametri.update(overrides)
        return prep.prepara_input(args, **parametri)  # type: ignore[arg-type]

    def test_input_validi_producono_chiavi_e_pulizia(self) -> None:
        args = _args()
        args.pdf_path = self.pdf
        args.audio = str(self.audio)
        equival = mock.Mock(return_value="transcript_equiv")
        pulizia = mock.Mock(return_value=2)

        esito = self._call(args, trascrizione_equivalente=equival, clean_orphan_cache=pulizia)

        assert esito is not None
        self.assertEqual(esito.pdf_path, self.pdf)
        self.assertEqual(esito.audio_path, self.audio)
        self.assertEqual(esito.audio_hash, "hash_m4a")
        self.assertEqual(esito.cache_key_slides, "slides_key")
        self.assertEqual(esito.cache_key_transcript, "transcript")
        self.assertEqual(esito.cache_key_transcript_gap, "transcript_gap")
        self.assertEqual(esito.cache_key_transcript_accurate, "transcript_accurate")
        self.assertEqual(esito.cache_key_beam_ab, "beamab_key")
        self.assertEqual(esito.chiave_parole_effettiva, "transcript")
        self.assertEqual(esito.chiave_trascrizione_equivalente, "transcript_equiv")
        self.assertIn("transcript_equiv", esito.active_cache_keys)
        pulizia.assert_called_once_with(esito.active_cache_keys)
        self.embed.assert_called_once_with(True)

    def test_audio_relativo_alla_radice_del_progetto(self) -> None:
        args = _args(pdf_path=self.pdf, audio="voce.m4a")
        esito = self._call(args)
        assert esito is not None
        self.assertEqual(esito.audio_path, self.audio)

    def test_no_cache_salta_trascrizione_equivalente_e_disattiva_cache_embedding(self) -> None:
        args = _args(pdf_path=self.pdf, audio=str(self.audio), no_cache=True)
        equival = mock.Mock(return_value="transcript_equiv")
        esito = self._call(args, trascrizione_equivalente=equival)
        assert esito is not None
        equival.assert_not_called()
        self.assertIsNone(esito.chiave_trascrizione_equivalente)
        self.assertNotIn("transcript_equiv", esito.active_cache_keys)
        self.embed.assert_called_once_with(False)

    def test_pdf_esplicito_mancante_esce_con_errore(self) -> None:
        args = _args(pdf_path=self.base / "manca.pdf", pdf="manca.pdf")
        with (
            mock.patch.object(prep, "log") as log,
            self.assertRaises(SystemExit) as esito,
        ):
            self._call(args)
        self.assertEqual(esito.exception.code, 1)
        self.assertTrue(any("File presentazione non trovato" in str(c) for c in log.error.call_args_list))

    def test_nome_standard_mancante_usa_ricerca_libera(self) -> None:
        mancante = self.base / "assente" / "presentazione.pdf"
        args = _args(pdf_path=mancante, pdf="presentazione.pdf")
        trova = mock.Mock(return_value=self.pdf)
        with mock.patch.object(prep, "log") as log:
            esito = self._call(args, find_presentation_file=trova)
        assert esito is not None
        trova.assert_called_once_with(self.base)
        self.assertEqual(esito.pdf_path, self.pdf)
        log.warning.assert_called_once()

    def test_ppt_convertito_prima_dell_hash(self) -> None:
        ppt = self.base / "presentazione.pptx"
        ppt.write_bytes(b"ppt")
        args = _args(pdf_path=ppt, pdf="presentazione.pptx", fallback_senza_grafica=True)
        converti = mock.Mock(return_value=self.pdf)
        esito = self._call(args, convert_presentation_to_pdf=converti)
        assert esito is not None
        converti.assert_called_once_with(
            ppt, self.base / "cache" / "ppt_pdf", fallback_senza_grafica=True
        )
        self.assertEqual(esito.pdf_hash, "hash_pdf")

    def test_conversione_fallita_esce_con_errore(self) -> None:
        ppt = self.base / "presentazione.pptx"
        ppt.write_bytes(b"ppt")
        args = _args(pdf_path=ppt, pdf="presentazione.pptx")
        converti = mock.Mock(side_effect=RuntimeError("niente PowerPoint"))
        with (
            mock.patch.object(prep, "log") as log,
            self.assertRaises(SystemExit) as esito,
        ):
            self._call(args, convert_presentation_to_pdf=converti)
        self.assertEqual(esito.exception.code, 1)
        log.error.assert_called_once()
        self.assertEqual(log.error.call_args.args[0], "[ERRORE] %s")
        self.assertIn("niente PowerPoint", str(log.error.call_args.args[1]))

    def test_audio_esplicito_mancante_esce_con_errore(self) -> None:
        args = _args(pdf_path=self.pdf, audio=str(self.base / "manca.m4a"))
        with (
            mock.patch.object(prep, "log") as log,
            self.assertRaises(SystemExit) as esito,
        ):
            self._call(args)
        self.assertEqual(esito.exception.code, 1)
        self.assertTrue(any("Manca il file audio" in str(c) for c in log.error.call_args_list))

    def test_primo_avvio_senza_materiali_restituisce_none(self) -> None:
        args = _args(
            pdf_path=self.base / "assente" / "presentazione.pdf",
            pdf="presentazione.pdf",
        )
        primo_avvio = mock.Mock()
        esito = self._call(
            args,
            find_presentation_file=mock.Mock(return_value=None),
            find_audio_file=mock.Mock(return_value=None),
            primo_avvio_senza_materiali=primo_avvio,
        )
        self.assertIsNone(esito)
        primo_avvio.assert_called_once_with(
            args, manca_presentazione=True, manca_audio=True
        )


if __name__ == "__main__":
    unittest.main()
