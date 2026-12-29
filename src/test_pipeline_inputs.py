#!/usr/bin/env python3
"""Regression della lettura del transcript_raw usato come fallback.

Esegui con: python -m unittest test_pipeline_inputs -v
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from pipeline_inputs import (
    _parse_transcript_raw,
    find_audio_file,
    find_presentation_file,
    trova_input_cartella,
)


class TestParseTranscriptRaw(unittest.TestCase):
    def test_token_con_spazi_non_viene_buttato(self) -> None:
        # Whisper puo' emettere "New York [1.0s]" come un solo token: la regex
        # con \S+ buttava via l'intera parola, e il fallback per il flow non
        # vedeva piu' l'annuncio.
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "transcript_raw.txt"
            raw.write_text(
                "ciao [0.5s]\nNew York [1.0s]\npassiamo [2.0s]\n",
                encoding="utf-8",
            )
            parole = _parse_transcript_raw(raw)
        self.assertIsNotNone(parole)
        self.assertEqual([p["word"] for p in parole or []], ["ciao", "New York", "passiamo"])
        self.assertEqual([p["start"] for p in parole or []], [0.5, 1.0, 2.0])


    def test_tempo_malformato_viene_saltato_le_altre_parole_restano(self) -> None:
        # La regex accetta solo cifre e punti: `[1.2.3s]` passa ma `float()`
        # solleva ValueError. Un transcript_raw troncato non deve far fallire
        # il fallback Whisper: si butta la riga cattiva e si leggono le altre.
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "transcript_raw.txt"
            raw.write_text(
                "ciao [0.5s]\nNew York [1.2.3s]\npassiamo [2.0s]\n",
                encoding="utf-8",
            )
            parole = _parse_transcript_raw(raw)
        self.assertIsNotNone(parole)
        self.assertEqual([p["word"] for p in parole or []], ["ciao", "passiamo"])
        self.assertEqual([p["start"] for p in parole or []], [0.5, 2.0])

    def test_file_illeggibile_restituisce_none(self) -> None:
        # Una cartella con il nome del transcript: exists() e' True ma la
        # lettura solleva IsADirectoryError. Il fallback deve arrendersi
        # senza traceback (corsa con antivirus/OneDrive o file scritto a meta').
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "transcript_raw.txt"
            raw.mkdir()
            self.assertIsNone(_parse_transcript_raw(raw))


class TestTrovaInputCartella(unittest.TestCase):
    """Il motivo leggibile quando un input manca (usato da --clean-cache)."""

    def test_mancano_entrambi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf, audio, motivo = trova_input_cartella(Path(tmp))
        self.assertIsNone(pdf)
        self.assertIsNone(audio)
        self.assertEqual(motivo, "la presentazione e il podcast")

    def test_cartella_inesistente(self) -> None:
        # Cartella sparita o non leggibile: nessun errore, come se mancassero
        # entrambi gli input.
        with tempfile.TemporaryDirectory() as tmp:
            mancante = Path(tmp) / "non-esiste"
            pdf, audio, motivo = trova_input_cartella(mancante)
        self.assertIsNone(pdf)
        self.assertIsNone(audio)
        self.assertEqual(motivo, "la presentazione e il podcast")

    def test_cartella_con_suffisso_audio_viene_ignorata(self) -> None:
        # Una cartella chiamata come un audio non e' un audio: senza is_file()
        # la pipeline proverebbe ad aprirla come file.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            (base / "podcast.m4a").mkdir()
            pdf, audio, motivo = trova_input_cartella(base)
        self.assertEqual(pdf, base / "presentazione.pdf")
        self.assertIsNone(audio)
        self.assertEqual(motivo, "il podcast")

    def test_manca_la_presentazione(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "podcast.m4a").write_bytes(b"audio finto")
            pdf, audio, motivo = trova_input_cartella(base)
        self.assertIsNone(pdf)
        self.assertEqual(audio, base / "podcast.m4a")
        self.assertEqual(motivo, "la presentazione")

    def test_manca_il_podcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            pdf, audio, motivo = trova_input_cartella(base)
        self.assertEqual(pdf, base / "presentazione.pdf")
        self.assertIsNone(audio)
        self.assertEqual(motivo, "il podcast")

    def test_entrambi_presenti_senza_motivo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            (base / "podcast.m4a").write_bytes(b"audio finto")
            pdf, audio, motivo = trova_input_cartella(base)
        self.assertEqual(pdf, base / "presentazione.pdf")
        self.assertEqual(audio, base / "podcast.m4a")
        self.assertEqual(motivo, "")

    def test_audio_piu_recente_vince(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vecchio = base / "vecchio.m4a"
            nuovo = base / "nuovo.m4a"
            vecchio.write_bytes(b"audio vecchio")
            nuovo.write_bytes(b"audio nuovo")
            os.utime(vecchio, (1000, 1000))
            os.utime(nuovo, (2000, 2000))
            self.assertEqual(find_audio_file(base), nuovo)

    def test_presentazione_esatta_vince_sull_altra_piu_recente(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            esatta = base / "presentazione.pdf"
            altra = base / "presentazione (1).pdf"
            esatta.write_bytes(b"%PDF esatto")
            altra.write_bytes(b"%PDF altro")
            os.utime(esatta, (1000, 1000))
            os.utime(altra, (2000, 2000))
            self.assertEqual(find_presentation_file(base), esatta)

    def test_callback_personalizzati_sostituiscono_i_ricercatori(self) -> None:
        # main.py passa i propri riferimenti a find_presentation_file e
        # find_audio_file, cosi' i mock sui suoi nomi valgono ancora.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            finto_pdf = base / "scelto.pdf"
            finto_audio = base / "scelto.m4a"
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            (base / "podcast.m4a").write_bytes(b"audio finto")
            ricevute: list[Path] = []

            def _pdf(directory: Path) -> Path:
                ricevute.append(directory)
                return finto_pdf

            def _audio(directory: Path) -> Path:
                ricevute.append(directory)
                return finto_audio

            pdf, audio, motivo = trova_input_cartella(
                base, presentazione=_pdf, audio=_audio
            )
        self.assertEqual(pdf, finto_pdf)
        self.assertEqual(audio, finto_audio)
        self.assertEqual(motivo, "")
        self.assertEqual(ricevute, [base, base])


if __name__ == "__main__":
    unittest.main()
