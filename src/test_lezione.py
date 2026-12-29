#!/usr/bin/env python3
"""Test della cartella per lezione (--lezione)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# `diagnostica` va importato qui: il test della fotografia della cache lo
# cerca fra i moduli importati, e senza questo import il test passava solo se
# un altro modulo della suite lo aveva gia' caricato (dipendeva dall'ordine).
import config
import diagnostica  # noqa: F401
import main
import pipeline_cache
import transcription


class TestParseLezione(unittest.TestCase):
    def test_nome_e_percorsi_della_lezione(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(config, "BASE_DIR", base):
                args = config.parse_args(["--lezione", "lezione1"])
            lezione = base / "lezioni" / "lezione1"
            self.assertEqual(args.lezione, "lezione1")
            self.assertEqual(args.lezione_dir, lezione)
            self.assertEqual(args.output_video, lezione / "video_finale.mp4")
            self.assertEqual(args.slides_dir, lezione / "temp_slides")
            self.assertEqual(args.pdf_path, lezione / "presentazione.pdf")
            self.assertEqual(args.audio, None)

    def test_output_esplicito_non_viene_sostituito(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(config, "BASE_DIR", base):
                args = config.parse_args(["--lezione", "l1", "--output", "mio.mp4"])
            self.assertEqual(args.output_video, base / "mio.mp4")

    def test_nome_non_valido_rifiutato(self) -> None:
        for nome in (
            "../fuori", "a/b", "..", ".", "con spazio", "-inizio",
            "lezione.", "CON", "nul", "com1",
        ):
            with self.subTest(nome=nome):
                with self.assertRaises(SystemExit) as esito:
                    config.parse_args(["--lezione", nome])
                self.assertEqual(esito.exception.code, 2)

    def test_aiuto_nomina_lezione(self) -> None:
        self.assertIn("--lezione", config.build_parser().format_help())

    def test_solo_accessori_legge_la_cartella_della_lezione(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(config, "BASE_DIR", base):
                args = config.parse_args(["--lezione", "l1", "--solo-accessori"])
            self.assertTrue(args.solo_accessori)
            self.assertEqual(
                args.output_video, base / "lezioni" / "l1" / "video_finale.mp4"
            )

    def test_solo_riepilogo_legge_la_cartella_della_lezione(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(config, "BASE_DIR", base):
                args = config.parse_args(["--lezione", "l1", "--solo-riepilogo"])
            self.assertTrue(args.solo_riepilogo)
            self.assertEqual(
                args.output_video, base / "lezioni" / "l1" / "video_finale.mp4"
            )


class TestPreparazioneLezione(unittest.TestCase):
    def test_la_fotografia_della_cache_copre_tutti_i_moduli(self) -> None:
        foto = config.cache_dir_per_modulo()
        for nome in ("main", "pipeline_cache", "transcription", "updates", "video_riuso", "diagnostica"):
            self.assertIn(nome, foto)

    def test_ripristino_torna_ai_valori_di_prima(self) -> None:
        foto = config.cache_dir_per_modulo()
        speduta = Path("cartella-che-non-esiste").resolve()
        try:
            config.sposta_cache_dir(speduta)
            self.assertEqual(main.CACHE_DIR, speduta)
            self.assertEqual(config.cache_dir_per_modulo()["updates"], speduta)
        finally:
            config.ripristina_cache_dir(foto)
        self.assertEqual(config.cache_dir_per_modulo(), foto)

    def _salva_cache(self) -> dict[str, object]:
        # La lista dei moduli la sa `config`: sono SEI, non tre. Fermarsi a
        # main/pipeline_cache/transcription lasciava `updates`, `video_riuso` e
        # `diagnostica` puntati alla cache della lezione, e un test successivo
        # ricreava `tmp.../lezioni/storia/.cache` (il rumore noto della suite).
        return config.cache_dir_per_modulo()

    def _ripristina(self, prima: dict[str, object]) -> None:
        config.ripristina_cache_dir(prima)

    def test_copia_input_e_sposta_la_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            (base / "podcast.m4a").write_bytes(b"audio finto")
            prima_cache = self._salva_cache()
            cache_condivisa = config.CACHE_DIR
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    main._prepara_cartella_lezione(args)
                lezione = base / "lezioni" / "storia"
                self.assertEqual((lezione / "presentazione.pdf").read_bytes(), b"%PDF finto")
                self.assertEqual((lezione / "podcast.m4a").read_bytes(), b"audio finto")
                self.assertEqual(args.pdf_path, lezione / "presentazione.pdf")
                self.assertEqual(args.audio, str(lezione / "podcast.m4a"))
                self.assertTrue(lezione.is_dir())
                self.assertEqual(main.CACHE_DIR, lezione / ".cache")
                self.assertEqual(pipeline_cache.CACHE_DIR, lezione / ".cache")
                self.assertEqual(transcription.CACHE_DIR, lezione / ".cache")
                # I parziali di trascrizione seguono la cache della lezione:
                # leggendo `config.CACHE_DIR` restavano in quella condivisa, e
                # la ripresa di una lezione interrotta non trovava il file.
                self.assertEqual(
                    transcription.percorso_parziale(lezione / "podcast.m4a").parent,
                    lezione / ".cache" / "parziali",
                )
                # I modelli restano nella cache condivisa del progetto.
                self.assertEqual(config.CACHE_DIR, cache_condivisa)
                self.assertIn("[Lezione]", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_input_gia_nella_lezione_non_si_sovrascrive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"radice")
            lezione = base / "lezioni" / "storia"
            lezione.mkdir(parents=True)
            (lezione / "presentazione.pdf").write_bytes(b"locale")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual((lezione / "presentazione.pdf").read_bytes(), b"locale")
                self.assertEqual(args.pdf_path, lezione / "presentazione.pdf")
            finally:
                self._ripristina(prima_cache)

    def test_copia_diversa_dalla_sorgente_avvisa(self) -> None:
        # La lezione tiene la sua copia: se quella del progetto cambia, usare
        # la vecchia e' voluto, ma il silenzio faceva credere il contrario.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"nuovo e diverso")
            lezione = base / "lezioni" / "storia"
            lezione.mkdir(parents=True)
            copia = lezione / "presentazione.pdf"
            copia.write_bytes(b"vecchio")
            os.utime(copia, (1, 1))
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="WARNING") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual(copia.read_bytes(), b"vecchio")
                self.assertIn("diverso dalla copia", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_aggiorna_input_sostituisce_la_copia(self) -> None:
        # --aggiorna-input: la copia vecchia della lezione viene sostituita
        # dal file del progetto, senza cancellarla a mano.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"nuovo e diverso")
            lezione = base / "lezioni" / "storia"
            lezione.mkdir(parents=True)
            copia = lezione / "presentazione.pdf"
            copia.write_bytes(b"vecchio")
            os.utime(copia, (1, 1))
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia", "--aggiorna-input"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual(copia.read_bytes(), b"nuovo e diverso")
                self.assertIn("Aggiornato presentazione.pdf", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_riusa_trascrizione_e_ocr_dello_stesso_input(self) -> None:
        # Audio e PDF della lezione sono copie identiche: le chiavi di cache
        # usano l'hash del contenuto, quindi le voci del progetto valgono anche
        # qui. Senza riuso ogni lezione rifaceva Whisper (l'80% del tempo).
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pdf = base / "presentazione.pdf"
            pdf.write_bytes(b"%PDF finto")
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio identico")
            condivisa = base / "cache-progetto"
            condivisa.mkdir()
            hash_audio = main._file_hash(audio)[:12]
            hash_pdf = main._file_hash(pdf)[:12]
            nome_trascrizione = f"transcript_{hash_audio}_ita_small_auto.json"
            nome_ocr = f"slides_{hash_pdf}_300_ita.json"
            (condivisa / nome_trascrizione).write_text("{}", encoding="utf-8")
            (condivisa / nome_ocr).write_text("{}", encoding="utf-8")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(config, "CACHE_DIR", condivisa),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    main._prepara_cartella_lezione(args)
                cache_lezione = base / "lezioni" / "storia" / ".cache"
                self.assertTrue((cache_lezione / nome_trascrizione).is_file())
                self.assertTrue((cache_lezione / nome_ocr).is_file())
                self.assertIn("Riuso 2 voci di cache", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_aggiorna_input_avvisa_delle_vecchie_trascrizioni(self) -> None:
        # L'audio nuovo non riusa le trascrizioni del vecchio: restano in cache
        # della lezione e vanno segnalate.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "podcast.m4a").write_bytes(b"audio nuovo")
            lezione = base / "lezioni" / "storia"
            cache = lezione / ".cache"
            cache.mkdir(parents=True)
            (lezione / "podcast.m4a").write_bytes(b"audio vecchio")
            os.utime(lezione / "podcast.m4a", (1, 1))
            (cache / "transcript_vecchioaudio_ita_small_auto.json").write_text(
                "{}", encoding="utf-8"
            )
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="WARNING") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia", "--aggiorna-input"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual((lezione / "podcast.m4a").read_bytes(), b"audio nuovo")
                self.assertIn("trascrizioni del vecchio audio", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_input_espliciti_copiati_nella_lezione(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "alt.pdf").write_bytes(b"pdf")
            (base / "voce.wav").write_bytes(b"wav")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(
                        ["--lezione", "prova", "--pdf", "alt.pdf", "--audio", "voce.wav"]
                    )
                    main._prepara_cartella_lezione(args)
                lezione = base / "lezioni" / "prova"
                self.assertEqual(args.pdf_path, lezione / "alt.pdf")
                self.assertEqual(args.audio, str(lezione / "voce.wav"))
                self.assertTrue((lezione / "alt.pdf").exists())
                self.assertTrue((lezione / "voce.wav").exists())
            finally:
                self._ripristina(prima_cache)

    def test_senza_lezione_non_cambia_nulla(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prima_cache = self._salva_cache()
            try:
                with mock.patch.object(config, "BASE_DIR", base):
                    args = config.parse_args([])
                self.assertIsNone(args.lezione_dir)
                self.assertEqual(args.output_video, base / "video_finale.mp4")
                main._prepara_cartella_lezione(args)
                self.assertEqual(main.CACHE_DIR, prima_cache["main"])
            finally:
                self._ripristina(prima_cache)


if __name__ == "__main__":
    unittest.main()
