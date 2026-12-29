#!/usr/bin/env python3
"""Test della cartella per lezione (--lezione)."""

from __future__ import annotations

import hashlib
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

    def test_aggiorna_input_rimuove_le_vecchie_trascrizioni(self) -> None:
        # L'audio nuovo non riusa le trascrizioni del vecchio: vanno cancellate
        # dalla cache della lezione, non solo segnalate.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "podcast.m4a").write_bytes(b"audio nuovo")
            lezione = base / "lezioni" / "storia"
            cache = lezione / ".cache"
            cache.mkdir(parents=True)
            (lezione / "podcast.m4a").write_bytes(b"audio vecchio")
            os.utime(lezione / "podcast.m4a", (1, 1))
            vecchia = cache / "transcript_vecchioaudio_ita_small_auto.json"
            vecchia.write_text("{}", encoding="utf-8")
            nuovo = main._file_hash(base / "podcast.m4a")[:12]
            attuale = cache / f"transcript_{nuovo}_ita_small_auto.json"
            attuale.write_text("{}", encoding="utf-8")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia", "--aggiorna-input"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual((lezione / "podcast.m4a").read_bytes(), b"audio nuovo")
                self.assertFalse(vecchia.exists())
                self.assertTrue(attuale.exists())
                self.assertIn("Rimosse 1 voci del vecchio audio", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_aggiorna_input_rimuove_anche_le_misure_ab_vecchie(self) -> None:
        # Come le trascrizioni, anche le misure A/B del vecchio audio non
        # servono piu' e vanno rimosse con --aggiorna-input.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "podcast.m4a").write_bytes(b"audio nuovo")
            lezione = base / "lezioni" / "storia"
            cache = lezione / ".cache"
            cache.mkdir(parents=True)
            (lezione / "podcast.m4a").write_bytes(b"audio vecchio")
            os.utime(lezione / "podcast.m4a", (1, 1))
            nuovo = main._file_hash(base / "podcast.m4a")[:12]
            vecchia = cache / "beamab_slides_abc_300_ita_v2_vecchioaudio_e5.json"
            vecchia.write_text("{}", encoding="utf-8")
            attuale = cache / f"beamab_slides_abc_300_ita_v2_{nuovo}_e5.json"
            attuale.write_text("{}", encoding="utf-8")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia", "--aggiorna-input"])
                    main._prepara_cartella_lezione(args)
                self.assertFalse(vecchia.exists())
                self.assertTrue(attuale.exists())
                self.assertIn("Rimosse 1 voci del vecchio audio", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_copia_input_atomica_non_tocca_la_copia_vecchia(self) -> None:
        # Una copia di input interrotta a meta' non deve lasciare un file
        # troncato nella lezione: resta la copia precedente.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"nuovo e diverso")
            lezione = base / "lezioni" / "storia"
            lezione.mkdir(parents=True)
            copia = lezione / "presentazione.pdf"
            copia.write_bytes(b"vecchio")
            os.utime(copia, (1, 1))

            def _copia_a_meta(sorgente: object, destinazione: object) -> None:
                Path(str(destinazione)).write_bytes(b"tronc")
                raise OSError("disco pieno")

            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch("shutil.copy2", side_effect=_copia_a_meta),
                    self.assertLogs("slide2video", level="WARNING") as logs,
                ):
                    args = config.parse_args(["--lezione", "storia", "--aggiorna-input"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual(copia.read_bytes(), b"vecchio")
                self.assertIn("non aggiornato", "\n".join(logs.output))
                residui = [p for p in lezione.iterdir() if p.name.endswith(".tmp")]
                self.assertEqual(residui, [])
            finally:
                self._ripristina(prima_cache)

    def test_copia_input_fallita_esce_con_errore(self) -> None:
        # Prima copia nella lezione: un errore non lascia un file a meta' e
        # ferma la run con codice 1, come prima (ma senza file troncati).
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")

            def _copia_a_meta(sorgente: object, destinazione: object) -> None:
                Path(str(destinazione)).write_bytes(b"tronc")
                raise OSError("disco pieno")

            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch("shutil.copy2", side_effect=_copia_a_meta),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    with self.assertRaises(SystemExit) as esito:
                        main._prepara_cartella_lezione(args)
                self.assertEqual(esito.exception.code, 1)
                lezione = base / "lezioni" / "storia"
                self.assertFalse((lezione / "presentazione.pdf").exists())
                residui = [p for p in lezione.iterdir() if p.name.endswith(".tmp")]
                self.assertEqual(residui, [])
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

    def test_riusa_ocr_anche_con_pptx_convertito(self) -> None:
        # La chiave OCR usa l'hash del PDF convertito, non del .pptx: senza
        # copiare anche il PDF convertito (con la sua marca MD5) il riuso OCR
        # non scattava mai con una presentazione .pptx.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pptx = base / "presentazione.pptx"
            pptx.write_bytes(b"pptx finto")
            condivisa = base / "cache-progetto"
            ppt_dir = condivisa / "ppt_pdf"
            ppt_dir.mkdir(parents=True)
            convertito = ppt_dir / "presentazione.pdf"
            convertito.write_bytes(b"%PDF convertito")
            (ppt_dir / "presentazione.src_md5").write_text(
                hashlib.md5(pptx.read_bytes()).hexdigest(), encoding="ascii"
            )
            hash_pdf = main._file_hash(convertito)[:12]
            nome_ocr = f"slides_{hash_pdf}_300_ita_v2.json"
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
                self.assertTrue((cache_lezione / "ppt_pdf" / "presentazione.pdf").is_file())
                self.assertTrue((cache_lezione / "ppt_pdf" / "presentazione.src_md5").is_file())
                self.assertTrue((cache_lezione / nome_ocr).is_file())
                self.assertIn("Riuso", "\n".join(logs.output))
            finally:
                self._ripristina(prima_cache)

    def test_riusa_beamab_solo_della_presentazione_corrente(self) -> None:
        # La chiave A/B contiene le slide: copiare `beamab_*_<hash audio>*.json`
        # portava nella lezione anche misure di un'altra presentazione.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pdf = base / "presentazione.pdf"
            pdf.write_bytes(b"%PDF finto")
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio identico")
            condivisa = base / "cache-progetto"
            condivisa.mkdir()
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(config, "CACHE_DIR", condivisa),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(["--lezione", "storia"])
                    # Nome della chiave A/B corto: su Windows la cartella
                    # temporanea della CI e' lunga e il nome di default
                    # supererebbe il limite di 260 caratteri del percorso.
                    args.openvino_model_dir = ""
                    hash_audio = main._file_hash(audio)
                    chiave_slide = main._cache_key_slides(
                        main._file_hash(pdf), args.dpi, args.lang
                    )
                    altra_chiave = main._cache_key_slides(
                        hashlib.md5(b"%PDF altro").hexdigest(), args.dpi, args.lang
                    )
                    nome_buono = main._beam_ab_cache_key(chiave_slide, hash_audio, args) + ".json"
                    nome_altra = main._beam_ab_cache_key(altra_chiave, hash_audio, args) + ".json"
                    # Stessa presentazione e audio, ma un altro modello: e'
                    # sempre una misura valsa su questa coppia di input.
                    args_altro = config.parse_args(
                        ["--lezione", "storia", "--semantic-model", "altro-modello"]
                    )
                    args_altro.openvino_model_dir = ""
                    nome_stesso_deck = (
                        main._beam_ab_cache_key(chiave_slide, hash_audio, args_altro)
                        + ".json"
                    )
                    self.assertNotEqual(nome_stesso_deck, nome_buono)
                    (condivisa / nome_buono).write_text("{}", encoding="utf-8")
                    (condivisa / nome_altra).write_text("{}", encoding="utf-8")
                    (condivisa / nome_stesso_deck).write_text("{}", encoding="utf-8")
                    main._prepara_cartella_lezione(args)
                cache_lezione = base / "lezioni" / "storia" / ".cache"
                self.assertTrue((cache_lezione / nome_buono).is_file())
                self.assertTrue((cache_lezione / nome_stesso_deck).is_file())
                self.assertFalse((cache_lezione / nome_altra).exists())
            finally:
                self._ripristina(prima_cache)

    def test_clean_cache_pulisce_gli_orfani_delle_lezioni(self) -> None:
        # --clean-cache conosce gli input di ogni lezione: gli orfani vecchi
        # spariscono, le cache vive restano. Una lezione senza input non
        # perde nulla (non si sa quali siano le sue voci vive).
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / ".cache").mkdir()
            alfa = base / "lezioni" / "alfa"
            alfa_cache = alfa / ".cache"
            alfa_cache.mkdir(parents=True)
            (alfa / "presentazione.pdf").write_bytes(b"%PDF finto")
            (alfa / "podcast.m4a").write_bytes(b"audio finto")
            hash_audio = main._file_hash(alfa / "podcast.m4a")[:12]
            viva = alfa_cache / f"transcript_{hash_audio}_ita_small_auto.json"
            viva.write_text("{}", encoding="utf-8")
            orfana = alfa_cache / "slides_vecchio_300_ita_v2.json"
            orfana.write_text("{}", encoding="utf-8")
            beta_cache = base / "lezioni" / "beta" / ".cache"
            beta_cache.mkdir(parents=True)
            orfana_beta = beta_cache / "slides_vecchio_300_ita_v2.json"
            orfana_beta.write_text("{}", encoding="utf-8")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                    mock.patch.object(config, "CACHE_DIR", base / ".cache"),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    main.main(["--clean-cache"])
                self.assertFalse(orfana.exists())
                self.assertTrue(viva.exists())
                self.assertTrue(orfana_beta.exists())
                testo = "\n".join(logs.output)
                self.assertIn(
                    "Lezione beta: non trovo la presentazione e il podcast, "
                    "la sua cache di contenuto resta intatta.",
                    testo,
                )
                self.assertNotIn("Lezione beta: Pulizia piena", testo)
            finally:
                self._ripristina(prima_cache)

    def test_clean_cache_lezione_con_un_solo_input_dice_quale_manca(self) -> None:
        # Lezione con il solo podcast: il log nomina la presentazione mancante
        # e la cache di contenuto resta intatta.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / ".cache").mkdir()
            gamma = base / "lezioni" / "gamma"
            gamma_cache = gamma / ".cache"
            gamma_cache.mkdir(parents=True)
            (gamma / "podcast.m4a").write_bytes(b"audio finto")
            contenuto = gamma_cache / "slides_vecchio_300_ita_v2.json"
            contenuto.write_text("{}", encoding="utf-8")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                    mock.patch.object(config, "CACHE_DIR", base / ".cache"),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    main.main(["--clean-cache"])
                self.assertTrue(contenuto.is_file())
                self.assertIn(
                    "Lezione gamma: non trovo la presentazione, "
                    "la sua cache di contenuto resta intatta.",
                    "\n".join(logs.output),
                )
            finally:
                self._ripristina(prima_cache)

    def test_clean_cache_lezione_con_pptx_conserva_l_ocr_convertito(self) -> None:
        # Con .pptx la chiave OCR usa l'hash del PDF convertito: la pulizia
        # degli orfani della lezione deve convertire come la run vera, o
        # cancellerebbe la cache OCR viva della lezione.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / ".cache").mkdir()
            lezione = base / "lezioni" / "alfa"
            cache_lezione = lezione / ".cache"
            cache_lezione.mkdir(parents=True)
            (lezione / "presentazione.pptx").write_bytes(b"pptx finto")
            (lezione / "podcast.m4a").write_bytes(b"audio finto")
            convertito = base / "convertito.pdf"
            convertito.write_bytes(b"%PDF convertito")
            args = config.parse_args(["--clean-cache"])
            chiave_viva = main._cache_key_slides(
                main._file_hash(convertito), args.dpi, args.lang
            )
            viva = cache_lezione / f"{chiave_viva}.json"
            viva.write_text("{}", encoding="utf-8")
            orfana = cache_lezione / "slides_vecchio_300_ita_v2.json"
            orfana.write_text("{}", encoding="utf-8")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                    mock.patch.object(config, "CACHE_DIR", base / ".cache"),
                    mock.patch.object(
                        main, "convert_presentation_to_pdf", return_value=convertito
                    ) as converti,
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    main.main(["--clean-cache"])
                self.assertFalse(orfana.exists())
                self.assertTrue(viva.exists())
                self.assertEqual(
                    converti.call_args.args[1], cache_lezione / "ppt_pdf"
                )
            finally:
                self._ripristina(prima_cache)

    def test_motivo_lezione_dice_quale_input_manca(self) -> None:
        # _chiavi_e_motivo_lezione passa il motivo esatto di
        # trova_input_cartella: solo presentazione o solo podcast.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lezione = base / "lezioni" / "alfa"
            lezione.mkdir(parents=True)
            (lezione / "podcast.m4a").write_bytes(b"audio finto")
            args = config.parse_args(["--clean-cache"])
            chiavi, motivo = main._chiavi_e_motivo_lezione(
                lezione, lezione / ".cache", args
            )
            self.assertEqual(chiavi, set())
            self.assertEqual(motivo, "la presentazione")
            (lezione / "podcast.m4a").unlink()
            (lezione / "presentazione.pdf").write_bytes(b"%PDF finto")
            chiavi, motivo = main._chiavi_e_motivo_lezione(
                lezione, lezione / ".cache", args
            )
            self.assertEqual(chiavi, set())
            self.assertEqual(motivo, "il podcast")

    def test_motivo_lezione_su_errore_di_ricerca(self) -> None:
        # Un errore di lettura della cartella non deve far fallire la pulizia:
        # chiavi vuote e motivo generico, cosi' la cache resta intatta.
        with tempfile.TemporaryDirectory() as tmp:
            lezione = Path(tmp) / "lezioni" / "alfa"
            lezione.mkdir(parents=True)
            args = config.parse_args(["--clean-cache"])
            with mock.patch.object(
                main, "_trova_input_cartella", side_effect=OSError("disco")
            ):
                chiavi, motivo = main._chiavi_e_motivo_lezione(
                    lezione, lezione / ".cache", args
                )
            self.assertEqual(chiavi, set())
            self.assertEqual(motivo, "i file di input della lezione")

    def test_motivo_lezione_input_sparito_dopo_la_ricerca(self) -> None:
        # Se un input sparisce fra la ricerca e il controllo, il motivo e'
        # generico ma la cache di contenuto resta intatta lo stesso.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lezione = base / "lezioni" / "alfa"
            lezione.mkdir(parents=True)
            audio = lezione / "podcast.m4a"
            audio.write_bytes(b"audio finto")
            sparito = lezione / "presentazione.pdf"
            args = config.parse_args(["--clean-cache"])
            with mock.patch.object(
                main, "_trova_input_cartella", return_value=(sparito, audio, "")
            ):
                chiavi, motivo = main._chiavi_e_motivo_lezione(
                    lezione, lezione / ".cache", args
                )
            self.assertEqual(chiavi, set())
            self.assertEqual(motivo, "i file di input della lezione")

    def test_ripiego_senza_presentazione_nel_progetto(self) -> None:
        # Progetto senza presentazione: nessun ripiego e nessun log di debug.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lezione = base / "lezioni" / "alfa"
            lezione.mkdir(parents=True)
            with (
                mock.patch.object(main, "BASE_DIR", base),
                mock.patch.object(main.log, "debug") as debug,
            ):
                trovato = main._presentazione_di_ripiego(lezione)
            self.assertIsNone(trovato)
            debug.assert_not_called()

    def test_ripiego_sul_progetto_non_scrive_debug_sulla_radice(self) -> None:
        # Se la cartella corrente e' gia' la radice del progetto, il ripiego
        # non c'e': nessun log di debug.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            with (
                mock.patch.object(main, "BASE_DIR", base),
                mock.patch.object(main.log, "debug") as debug,
            ):
                trovato = main._presentazione_di_ripiego(base)
            self.assertEqual(trovato, base / "presentazione.pdf")
            debug.assert_not_called()

    def test_ripiego_sul_progetto_della_presentazione_a_debug(self) -> None:
        # --clean-cache annota a debug quando una lezione non ha la sua
        # presentazione e usa quella del progetto.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lezione = base / "lezioni" / "alfa"
            lezione.mkdir(parents=True)
            (base / "presentazione.pdf").write_bytes(b"%PDF finto")
            with (
                mock.patch.object(main, "BASE_DIR", base),
                self.assertLogs("slide2video", level="DEBUG") as logs,
            ):
                trovato = main._presentazione_di_ripiego(lezione)
            self.assertEqual(trovato, base / "presentazione.pdf")
            self.assertIn(
                "Presentazione non trovata in", "\n".join(logs.output)
            )
            self.assertIn(
                "uso quella del progetto (presentazione.pdf)",
                "\n".join(logs.output),
            )

    def test_ricerca_input_della_lezione_rispetta_i_mock_di_main(self) -> None:
        # _chiavi_e_motivo_lezione passa da _trova_input_cartella, che usa i
        # nomi di main.py: un mock su main.find_audio_file non viene ignorato.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lezione = base / "lezioni" / "alfa"
            (lezione / ".cache").mkdir(parents=True)
            (lezione / "presentazione.pdf").write_bytes(b"%PDF finto")
            (lezione / "podcast.m4a").write_bytes(b"audio finto")
            args = config.parse_args(["--clean-cache"])
            with mock.patch.object(main, "find_audio_file", return_value=None):
                chiavi, motivo = main._chiavi_e_motivo_lezione(
                    lezione, lezione / ".cache", args
                )
            self.assertEqual(chiavi, set())
            self.assertEqual(motivo, "il podcast")
            soglia, _ = main._chiavi_e_motivo_lezione(
                lezione, lezione / ".cache", args
            )
            self.assertIn(
                main._cache_key_slides(
                    main._file_hash(lezione / "presentazione.pdf"),
                    args.dpi,
                    args.lang,
                ),
                soglia,
            )

    def test_chiavi_cache_con_pptx_fallback_degradato(self) -> None:
        # La prima conversione chiede il degradato senza grafica: serve solo
        # l'hash del PDF per riconoscere la cache OCR viva, quindi si usa il
        # PDF degradato gia' in cache senza far fallire la pulizia.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pptx = base / "presentazione.pptx"
            pptx.write_bytes(b"pptx finto")
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio finto")
            convertito = base / "cache" / "ppt_pdf" / "presentazione.pdf"
            convertito.parent.mkdir(parents=True)
            convertito.write_bytes(b"%PDF degradato")
            args = config.parse_args(["--clean-cache"])
            chiamate: list[bool] = []

            def _converti(
                percorso: object, cartella: object, fallback_senza_grafica: bool = False
            ) -> Path:
                chiamate.append(fallback_senza_grafica)
                if not fallback_senza_grafica:
                    raise RuntimeError("serve la conversione SENZA grafica")
                return convertito

            with mock.patch.object(
                main, "convert_presentation_to_pdf", side_effect=_converti
            ):
                chiavi = main._chiavi_cache_attive(
                    pptx, audio, args, base / "cache"
                )
            self.assertEqual(chiamate, [False, True])
            self.assertIn(
                main._cache_key_slides(
                    main._file_hash(convertito), args.dpi, args.lang
                ),
                chiavi,
            )

    def test_copia_cache_atomica_non_lascia_file_troncati(self) -> None:
        # Una copia interrotta a meta' non deve lasciare un JSON troncato ne'
        # un temporaneo nella cache della lezione.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            audio = base / "podcast.m4a"
            audio.write_bytes(b"audio")
            condivisa = base / "cache-progetto"
            condivisa.mkdir()
            hash_audio = main._file_hash(audio)[:12]
            nome = f"transcript_{hash_audio}_ita_small_auto.json"
            (condivisa / nome).write_text("{}", encoding="utf-8")
            cartella = base / "lezioni" / "storia"
            cartella.mkdir(parents=True)

            def _copia_a_meta(sorgente: object, destinazione: object) -> None:
                Path(str(destinazione)).write_bytes(b"{tronc")
                raise OSError("disco pieno")

            with (
                mock.patch.object(config, "CACHE_DIR", condivisa),
                mock.patch("shutil.copy2", side_effect=_copia_a_meta),
            ):
                copiati = main._riusa_cache_del_progetto(cartella, audio, None)
            cache_lezione = cartella / ".cache"
            self.assertEqual(copiati, 0)
            self.assertFalse((cache_lezione / nome).exists())
            residui = [p for p in cache_lezione.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(residui, [])

    def test_clean_cache_lezione_include_models_rimuove_i_modelli_condivisi(self) -> None:
        # --lezione NOME --clean-cache --include-models: i modelli stanno nella
        # cache condivisa (passata con --semantic-cache-dir/--openvino-model-dir),
        # non in quella della lezione. Le cache di contenuto delle lezioni
        # restano, i modelli no, e la lezione corrente non viene pulita due volte.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            condivisa = base / ".cache"
            condivisa.mkdir()
            alfa = base / "lezioni" / "alfa"
            alfa_cache = alfa / ".cache"
            alfa_cache.mkdir(parents=True)
            (alfa / "presentazione.pdf").write_bytes(b"%PDF finto")
            (alfa / "podcast.m4a").write_bytes(b"audio finto")
            hash_audio = main._file_hash(alfa / "podcast.m4a")[:12]
            nome_trascrizione = f"transcript_{hash_audio}_ita_small_auto.json"
            (alfa_cache / nome_trascrizione).write_text("{}", encoding="utf-8")
            beta_cache = base / "lezioni" / "beta" / ".cache"
            beta_cache.mkdir(parents=True)
            (beta_cache / "transcript_bbb_ita_small_auto.json").write_text(
                "{}", encoding="utf-8"
            )
            emb = base / "modelli" / "embedding_model"
            emb.mkdir(parents=True)
            (emb / "pesi.bin").write_bytes(b"x" * 100)
            ov = base / "modelli" / "whisper_openvino_small"
            ov.mkdir(parents=True)
            (ov / "pesi.bin").write_bytes(b"y" * 100)
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(main, "CACHE_DIR", condivisa),
                    mock.patch.object(config, "CACHE_DIR", condivisa),
                    self.assertLogs("slide2video", level="INFO") as logs,
                ):
                    main.main(
                        [
                            "--lezione", "alfa",
                            "--clean-cache", "--include-models", "--yes",
                            "--semantic-cache-dir", str(emb),
                            "--openvino-model-dir", str(ov),
                        ]
                    )
                self.assertFalse(emb.exists())
                self.assertFalse(ov.exists())
                self.assertTrue((alfa_cache / nome_trascrizione).exists())
                self.assertTrue((beta_cache / "transcript_bbb_ita_small_auto.json").exists())
                testo = "\n".join(logs.output)
                self.assertIn("Cache pulita", testo)
                self.assertNotIn("Lezione alfa:", testo)
            finally:
                self._ripristina(prima_cache)

    def test_pdf_esplicito_non_viene_sostituito_dal_progetto(self) -> None:
        # --pdf sceglie un altro file con lo stesso nome: --aggiorna-input non
        # deve scambiarlo con l'omonimo della radice del progetto.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "altro").mkdir()
            (base / "altro" / "presentazione.pdf").write_bytes(b"esplicito")
            (base / "presentazione.pdf").write_bytes(b"progetto")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(
                        ["--lezione", "storia", "--pdf", "altro/presentazione.pdf", "--aggiorna-input"]
                    )
                    main._prepara_cartella_lezione(args)
                copia = base / "lezioni" / "storia" / "presentazione.pdf"
                self.assertEqual(copia.read_bytes(), b"esplicito")
            finally:
                self._ripristina(prima_cache)

    def test_pdf_esplicito_mancante_non_usa_quello_del_progetto(self) -> None:
        # Un --pdf inesistente deve restare un errore, non diventare di nascosto
        # la presentazione presente nella radice.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "presentazione.pdf").write_bytes(b"progetto")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(["--lezione", "storia", "--pdf", "manca.pdf"])
                    main._prepara_cartella_lezione(args)
                self.assertEqual(args.pdf_path, base / "manca.pdf")
                self.assertFalse((base / "lezioni" / "storia" / "presentazione.pdf").exists())
            finally:
                self._ripristina(prima_cache)

    def test_audio_esplicito_non_viene_sostituito_dal_progetto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "altro").mkdir()
            (base / "altro" / "podcast.m4a").write_bytes(b"audio esplicito")
            (base / "podcast.m4a").write_bytes(b"audio progetto")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    args = config.parse_args(
                        ["--lezione", "storia", "--audio", "altro/podcast.m4a", "--aggiorna-input"]
                    )
                    main._prepara_cartella_lezione(args)
                copia = base / "lezioni" / "storia" / "podcast.m4a"
                self.assertEqual(copia.read_bytes(), b"audio esplicito")
            finally:
                self._ripristina(prima_cache)

    def test_cache_du_con_lezione_non_crea_la_cartella(self) -> None:
        # --cache-du e' di sola ispezione: con --lezione non deve creare
        # lezioni/NOME ne' copiare gli input.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / ".cache").mkdir()
            (base / "presentazione.pdf").write_bytes(b"progetto")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                    self.assertLogs("slide2video", level="INFO"),
                ):
                    main.main(["--lezione", "storia", "--cache-du"])
                self.assertFalse((base / "lezioni" / "storia").exists())
            finally:
                self._ripristina(prima_cache)

    def test_indice_lezioni_con_lezione_non_crea_la_cartella(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "lezioni").mkdir()
            (base / "presentazione.pdf").write_bytes(b"progetto")
            prima_cache = self._salva_cache()
            try:
                with (
                    mock.patch.object(config, "BASE_DIR", base),
                    mock.patch.object(main, "BASE_DIR", base),
                    mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                    self.assertLogs("slide2video", level="INFO"),
                    self.assertRaises(SystemExit) as esito,
                ):
                    main.main(["--lezione", "storia", "--indice-lezioni"])
                self.assertEqual(esito.exception.code, 0)
                self.assertFalse((base / "lezioni" / "storia").exists())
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
