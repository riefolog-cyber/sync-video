#!/usr/bin/env python3
"""
Test unitari per `ocr.convert_presentation_to_pdf` (riuso PDF per contenuto).
Non tocca LibreOffice: mocka la conversione per verificare la logica di
riuso basata su MD5 del sorgente.

Esegui con: python -m unittest test_ocr -v
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf as fitz

from ocr import (
    _lingue_disponibili,
    _ocr_single_slide,
    convert_presentation_to_pdf,
    extract_slides_text_ocr,
)


def _pdf_minimo() -> bytes:
    """PDF valido di una pagina: i converter finti devono produrlo davvero.

    La validazione in produzione apre il PDF con PyMuPDF, quindi un semplice
    `b"pdf nuovo"` verrebbe scartato come troncato (ed e' proprio il difetto
    che la validazione deve intercettare).
    """
    doc = fitz.open()
    try:
        doc.new_page()
        return doc.tobytes()
    finally:
        doc.close()


class TestOcrTuttoVuoto(unittest.TestCase):
    """Tesseract assente deve fermare la run, non produrre slide vuote.

    `pytesseract.TesseractNotFoundError` eredita da `OSError`, ma
    `_ocr_single_slide` la riconosce e la rilancia subito (inutile riprovare).
    Il chiamante la cattura una volta, lascia le slide vuote e arriva alla
    guardia: senza, la run andava a buon fine e usciva un video con tutte le
    slide vuote: sembra a posto, non lo e', e per chi clona il progetto non
    c'e' niente che lo dica.
    """

    VUOTO = "[Nessun testo rilevato. Immagine visiva.]"

    def test_tutte_vuote_e_tesseract_mancante(self):
        from ocr import _ocr_tutto_vuoto

        self.assertTrue(_ocr_tutto_vuoto([self.VUOTO] * 6))
        self.assertTrue(_ocr_tutto_vuoto([""] * 6))
        self.assertTrue(_ocr_tutto_vuoto(["", self.VUOTO, "  "]))

    def test_una_sola_slide_legittimamente_vuota_non_basta(self):
        # Una slide-immagine e' normale: il segnaposto e' la risposta giusta e
        # NON deve fermare la run.
        from ocr import _ocr_tutto_vuoto

        self.assertFalse(
            _ocr_tutto_vuoto(["Il monopolio delle piattaforme", self.VUOTO, "Economie di rete"])
        )

    def test_deck_con_testo_non_e_vuoto(self):
        from ocr import _ocr_tutto_vuoto

        self.assertFalse(_ocr_tutto_vuoto(["primo", "secondo"]))

    def test_nessuna_slide_non_e_un_deck_vuoto(self):
        # Zero slide e' un PDF sbagliato, non un Tesseract mancante: la guardia
        # non deve inventare una diagnosi.
        from ocr import _ocr_tutto_vuoto

        self.assertFalse(_ocr_tutto_vuoto([]))

    def test_il_messaggio_dice_come_sistemarlo(self):
        from ocr import _MESSAGGIO_OCR_VUOTO

        testo = _MESSAGGIO_OCR_VUOTO.format(n=12)
        self.assertIn("Tesseract", testo)
        self.assertIn("winget", testo)
        self.assertIn("tesseract --list-langs", testo)
        self.assertIn("12", testo)

    def test_il_segnaposto_e_unica_costante(self):
        # Se il segnaposto cambiasse, la guardia smetterebbe di riconoscerlo e
        # tornerebbe il fallimento silenzioso.
        import ocr

        self.assertEqual(ocr._TESTO_NESSUN_TESTO, self.VUOTO)

    def test_tesseract_mancante_dalle_future_diventa_messaggio_azionabile(self):
        """La TesseractNotFoundError delle future non deve piu' salire come traceback.

        Prima `future.result()` era senza cattura: l'eccezione attraversava
        `as_completed` e la guardia `_MESSAGGIO_OCR_VUOTO` non veniva mai
        raggiunta (codice morto). Ora la si cattura una volta e si arriva al
        messaggio che spiega come installare Tesseract.
        """

        class TesseractNotFoundErrorFinto(OSError):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            radice = Path(tmp)
            out = radice / "slide"
            out.mkdir()
            doc = fitz.open()
            try:
                doc.new_page(width=1280, height=720)
                doc.new_page(width=1280, height=720)
                pdf = radice / "presentazione.pdf"
                doc.save(str(pdf))
            finally:
                doc.close()

            with (
                mock.patch(
                    "ocr._ocr_single_slide",
                    side_effect=TesseractNotFoundErrorFinto("tesseract non trovato"),
                ) as ocr_finto,
                mock.patch("ocr._tesseract", side_effect=RuntimeError("binario assente")),
                self.assertRaises(RuntimeError) as ctx,
            ):
                extract_slides_text_ocr(pdf, out, lang="ita", dpi=72, workers=1)
            self.assertEqual(ocr_finto.call_count, 2)
        testo = str(ctx.exception)
        self.assertIn("Tesseract", testo)
        self.assertIn("winget", testo)
        self.assertIn("tesseract --list-langs", testo)

    def test_tesseract_mancante_con_pagina_nativa_non_si_zitta(self):
        """Il caso misto: una pagina ha testo nativo, l'altra serve l'OCR.

        La vecchia guardia (`all slide vuote`) non scattava e la run partiva
        con la seconda pagina vuota, senza avviso.
        """

        class TesseractNotFoundErrorFinto(OSError):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            radice = Path(tmp)
            out = radice / "slide"
            out.mkdir()
            doc = fitz.open()
            try:
                p0 = doc.new_page(width=1280, height=720)
                p0.insert_text((50, 80), "Il monopolio delle piattaforme economiche digitali")
                doc.new_page(width=1280, height=720)  # solo immagine
                pdf = radice / "misto.pdf"
                doc.save(str(pdf))
            finally:
                doc.close()

            with (
                mock.patch(
                    "ocr._ocr_single_slide",
                    side_effect=TesseractNotFoundErrorFinto("tesseract non trovato"),
                ),
                mock.patch("ocr._tesseract", side_effect=RuntimeError("binario assente")),
                self.assertRaises(RuntimeError) as ctx,
            ):
                extract_slides_text_ocr(pdf, out, lang="ita", dpi=72, workers=1)
        self.assertIn("Tesseract", str(ctx.exception))


class TestConvertPresentationToPdf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name) / "ppt_pdf"
        self.out_dir.mkdir()
        self.ppt = Path(self.tmp.name) / "presentazione.pptx"
        self.ppt.write_bytes(b"contenuto sorgente")
        self.pdf = self.out_dir / "presentazione.pdf"

    def tearDown(self):
        self.tmp.cleanup()

    def test_reuse_when_source_unchanged(self):
        # Il riuso ora rivalida il PDF: un file finto verrebbe scartato come
        # corrotto e riconvertito, falsando il test del solo marker MD5.
        self.pdf.write_bytes(_pdf_minimo())
        marker = self.out_dir / "presentazione.src_md5"
        from ocr import _file_md5

        marker.write_text(_file_md5(self.ppt), encoding="ascii")
        with mock.patch("ocr._find_soffice", return_value="soffice"), mock.patch(
            "ocr._esegui_converter"
        ) as run:
            result = convert_presentation_to_pdf(self.ppt, self.out_dir)
            run.assert_not_called()
        self.assertEqual(result, self.pdf)

    def _mock_converter(self, content=None, returncode=0):
        if content is None:
            content = _pdf_minimo()
        """Converter finto che SCRIVE davvero il PDF, come fa soffice/x2t.

        Necessario da quando il bootstrap rimuove il PDF stantio prima di
        convertire: senza questo, i test passavano solo perché la vecchia
        copia del file soddisfaceva il controllo di esistenza — cioe'
        esattamente il cache poisoning che la rimozione evita.
        """

        def _run(*a, **k):
            self.pdf.write_bytes(content)
            return mock.Mock(returncode=returncode, stderr="", stdout="")

        return mock.patch("ocr._esegui_converter", side_effect=_run)

    def test_reconvert_when_source_changed(self):
        self.pdf.write_bytes(b"pdf stantio")
        marker = self.out_dir / "presentazione.src_md5"
        marker.write_text("hash_obsoleto", encoding="ascii")
        atteso = _pdf_minimo()
        with mock.patch("ocr._find_soffice", return_value="soffice"), self._mock_converter(content=atteso):
            result = convert_presentation_to_pdf(self.ppt, self.out_dir)
        self.assertEqual(result, self.pdf)
        # dopo la riconversione, il marker è aggiornato all'hash corrente
        from ocr import _file_md5

        self.assertEqual(marker.read_text(encoding="ascii").strip(), _file_md5(self.ppt))
        # e il PDF è quello NUOVO, non quello lasciato dalla run precedente
        self.assertEqual(self.pdf.read_bytes(), atteso)

    def test_no_marker_forces_reconvert(self):
        self.pdf.write_bytes(b"pdf senza marker")
        with mock.patch("ocr._find_soffice", return_value="soffice"), self._mock_converter():
            result = convert_presentation_to_pdf(self.ppt, self.out_dir)
        self.assertEqual(result, self.pdf)
        self.assertTrue((self.out_dir / "presentazione.src_md5").exists())

    def test_pdf_corrotto_in_cache_non_viene_riusato(self):
        """Marker fresco ma PDF danneggiato dopo la conversione: si riconverte.

        Il ramo di riuso controllava solo l'MD5 del sorgente e restituiva il
        PDF senza aprirlo: un file troncato veniva riusato per sempre, e la
        cache OCR ne ereditava l'hash.
        """
        self.pdf.write_bytes(b"pdf troncato da una copia interrotta")
        marker = self.out_dir / "presentazione.src_md5"
        from ocr import _file_md5

        marker.write_text(_file_md5(self.ppt), encoding="ascii")
        atteso = _pdf_minimo()
        with (
            mock.patch("ocr._find_soffice", return_value="soffice"),
            self._mock_converter(content=atteso) as run,
        ):
            result = convert_presentation_to_pdf(self.ppt, self.out_dir)
        self.assertEqual(result, self.pdf)
        run.assert_called_once()
        self.assertEqual(self.pdf.read_bytes(), atteso)
        self.assertEqual(marker.read_text(encoding="ascii").strip(), _file_md5(self.ppt))

    def test_failed_conversion_does_not_reuse_stale_pdf(self):
        """Il converter fallisce e il PDF di prima NON deve essere riusato.

        Prima della rimozione preventiva, la condizione di successo
        (`pdf_path.exists()`) era soddisfatta dal file della run precedente:
        il PDF stantio veniva dichiarato "convertito" e il marker aggiornato
        all'hash del sorgente nuovo, quindi ogni run successiva riusava quel
        file per sempre (slide vecchie nel video, cache OCR riusata perche'
        l'hash del PDF non cambiava). Ora il fallback fallisce e si esce con
        errore, invece di produrre un video con le slide precedenti.
        """
        self.pdf.write_bytes(b"pdf stantio")
        marker = self.out_dir / "presentazione.src_md5"
        marker.write_text("hash_obsoleto", encoding="ascii")

        def _failing_run(*a, **k):
            # Fallisce e non scrive nulla: il file stantio c'è ancora.
            return mock.Mock(returncode=1, stderr="convertitore rotto", stdout="")

        with (
            mock.patch("ocr._find_soffice", return_value="soffice"),
            mock.patch("ocr._find_genoffice", return_value=None),
            mock.patch("ocr._find_powerpoint", return_value=False),
            mock.patch("ocr._find_onlyoffice", return_value=None),
            mock.patch("ocr._esegui_converter", side_effect=_failing_run),
            mock.patch("ocr._pptx_fallback_to_pdf", return_value=False),
            # Prima questa riga era `...,self.assertRaises(RuntimeError)` dentro
            # la tupla: creava il context manager e non lo entrava mai, quindi
            # non asseriva niente. Il test passava perche' l'eccezione non
            # veniva proprio sollevata, non perche' fosse attesa.
            self.assertRaises(RuntimeError),
        ):
            convert_presentation_to_pdf(self.ppt, self.out_dir)
        # La prova che la cache non si avvelena: il PDF stantio è stato
        # rimosso, quindi non esiste più nessun file che la run successiva
        # potrebbe riusare come se fosse fresco.
        self.assertFalse(self.pdf.exists(), "il PDF stantio non deve sopravvivere a una conversione fallita")
        marker = self.out_dir / "presentazione.src_md5"
        self.assertFalse(marker.exists(), "il marker non deve essere stato scritto")


class TestEseguiConverter(unittest.TestCase):
    """Il converter appeso deve essere ucciso IN TUTTO IL SUO ALBERO.

    `subprocess.run(timeout=...)` chiuderebbe solo il figlio diretto: i
    nipoti (PowerPoint COM, Electron, x2t) resterebbero a tenere CPU, file e
    GUI aperta, e la conversione successiva partirebbe con un PowerPoint
    fantasma gia' avviato. La promessa qui e' tripla: si uccide l'albero, si
    aspetta un ultimo `communicate` coi flussi chiusi, e l'errore si RILANCIA
    (il chiamante prova un altro converter). Nessuna delle tre era coperta:
    tutti i test patchavano `_esegui_converter` invece di eseguirlo.
    """

    def _finto_popen(self):
        proc = mock.MagicMock()
        finto = mock.MagicMock()
        finto.return_value.__enter__.return_value = proc
        return proc, finto

    def test_timeout_uccide_l_albero_e_rilancia(self) -> None:
        import subprocess

        from ocr import _esegui_converter

        proc, finto = self._finto_popen()
        proc.communicate.side_effect = [
            subprocess.TimeoutExpired(["soffice"], 5),
            ("", ""),
        ]
        with (
            mock.patch("ocr.subprocess.Popen", finto),
            mock.patch("ocr._uccidi_albero_conversione") as uccidi,
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            _esegui_converter(["soffice", "--convert-to", "pdf"], timeout=5)
        uccidi.assert_called_once_with(proc)
        self.assertEqual(proc.communicate.call_count, 2)
        self.assertEqual(proc.communicate.call_args_list[1], mock.call(timeout=10))

    def test_secondo_timeout_non_impedisce_di_riprovare(self) -> None:
        import subprocess

        from ocr import _esegui_converter

        proc, finto = self._finto_popen()
        scaduto = subprocess.TimeoutExpired(["soffice"], 5)
        # Un nipote che tiene aperti i pipe fa scadere anche il secondo
        # `communicate`: il timeout non deve diventare un'attesa senza fine.
        proc.communicate.side_effect = [scaduto, scaduto]
        with (
            mock.patch("ocr.subprocess.Popen", finto),
            mock.patch("ocr._uccidi_albero_conversione") as uccidi,
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            _esegui_converter(["soffice"], timeout=5)
        uccidi.assert_called_once()
        self.assertEqual(proc.communicate.call_count, 2)

    def test_esito_conserva_stdout_e_codice(self) -> None:
        from ocr import _esegui_converter

        proc, finto = self._finto_popen()
        proc.communicate.return_value = ("convertito", "")
        proc.returncode = 0
        with mock.patch("ocr.subprocess.Popen", finto):
            esito = _esegui_converter(["soffice"], timeout=5)
        self.assertEqual(esito.args, ["soffice"])
        self.assertEqual(esito.returncode, 0)
        self.assertEqual(esito.stdout, "convertito")
        self.assertEqual(esito.stderr, "")

class TestLazyPytesseract(unittest.TestCase):
    """pytesseract (e dietro di lui pandas/numpy) non deve essere importato all'avvio.

    Il 16/09/2026 un numpy troppo vecchio rendeva pandas non importabile: con
    l'import di pytesseract in cima a ocr.py il guasto trascinava giù l'intero
    programma, anche le fasi che non usano affatto l'OCR. Il probe gira in un
    processo nuovo perché sys.modules non si puo' "disimportare".
    """

    _PROBE = """
import builtins
import sys

_bloccati = {"pandas", "pytesseract"}
_import_reale = builtins.__import__


def _import_guardato(name, *args, **kwargs):
    if name.split(".")[0] in _bloccati:
        raise ImportError("bloccato dal test: " + name)
    return _import_reale(name, *args, **kwargs)


builtins.__import__ = _import_guardato
import ocr

print("ESITO", "pandas" in sys.modules, "pytesseract" in sys.modules)
"""

    def test_import_di_ocr_non_tocca_pandas_ne_pytesseract(self):
        esito = subprocess.run(
            [sys.executable, "-c", self._PROBE],
            capture_output=True,
            text=True,
            cwd=str(Path(__file__).resolve().parent),
            timeout=120,
            check=False,
        )
        self.assertEqual(esito.returncode, 0, esito.stderr)
        self.assertIn("ESITO False False", esito.stdout)

    def test_ocr_usa_il_modulo_importato_al_momento_dell_uso(self):
        finto = mock.Mock()
        finto.image_to_string.return_value = "  testo della slide  "
        with mock.patch("ocr._tesseract", return_value=finto) as pigro:
            testo = _ocr_single_slide(Path("slide.png"), "ita")
        pigro.assert_called_once()
        finto.image_to_string.assert_called_once_with("slide.png", lang="ita")
        self.assertEqual(testo, "testo della slide")


class TestLingueTesseract(unittest.TestCase):
    """Il preflight delle lingue: una domanda a Tesseract, non una per pagina.

    Senza dati della lingua (`ita.traineddata` NON e' nel repo) ogni pagina
    falliva tre volte con backoff e poi riproverebbe senza lingua: con 40
    slide sono decine di secondi persi, e il referto finale diceva
    "presentazione solo immagini?", che non e' la causa.
    """

    def test_lingue_disponibili_col_binario(self):
        finto = mock.Mock()
        finto.get_languages.return_value = ["osd", "eng", "ita"]
        with mock.patch("ocr._tesseract", return_value=finto):
            self.assertEqual(_lingue_disponibili(), {"osd", "eng", "ita"})

    def test_lingue_disponibili_con_binario_rotto(self):
        with mock.patch("ocr._tesseract", side_effect=RuntimeError("Tesseract assente")):
            self.assertEqual(_lingue_disponibili(), set())

    def test_ocr_senza_lingua_non_il_tesseract(self):
        # lang=None = "senza lingua": Tesseract usa il proprio default e
        # pytesseract NON deve ricevere un '-l' vuoto (che Tesseract rifiuta).
        finto = mock.Mock()
        finto.image_to_string.return_value = " testo senza lingua "
        with mock.patch("ocr._tesseract", return_value=finto):
            testo = _ocr_single_slide(Path("slide.png"), None)
        finto.image_to_string.assert_called_once_with("slide.png", lang=None)
        self.assertEqual(testo, "testo senza lingua")


class TestOcrRetry(unittest.TestCase):
    """Un errore passeggero di Tesseract non deve far perdere la slide.

    `_ocr_single_slide` ha tre garanzie e nessuna era coperta: il binario
    assente NON si ritenta (sprecherebbe 3xN tentativi su ogni slide), un
    errore passeggero si ritenta con attesa crescente, e dopo l'ultimo
    tentativo si riprova SENZA lingua (dati della lingua mancanti o corrotti
    sono un guasto per lingua, non per immagine). Se tutto fallisce la slide
    resta "nessun testo", non si ferma il documento.
    """

    @staticmethod
    def _finto():
        import types

        class TesseractError(Exception):
            pass

        class TesseractNotFoundError(TesseractError):
            pass

        # Le due classi devono essere VERE classi di eccezione: il codice
        # decide con `isinstance(e, pt.TesseractNotFoundError)`.
        return types.SimpleNamespace(
            TesseractError=TesseractError,
            TesseractNotFoundError=TesseractNotFoundError,
            image_to_string=mock.Mock(),
        )

    def test_binario_assente_non_viene_ritentato(self) -> None:
        finto = self._finto()

        def esplode(*_a, **_k):
            raise finto.TesseractNotFoundError("assente")

        finto.image_to_string.side_effect = esplode
        with (
            mock.patch("ocr._tesseract", return_value=finto),
            mock.patch("ocr.time.sleep") as dormi,
            self.assertRaises(finto.TesseractNotFoundError),
        ):
            _ocr_single_slide(Path("slide.png"), "ita")
        self.assertEqual(finto.image_to_string.call_count, 1, "un solo tentativo")
        dormi.assert_not_called()

    def test_errore_passeggero_ritenta_con_attesa(self) -> None:
        finto = self._finto()
        finto.image_to_string.side_effect = [
            finto.TesseractError("occupato"),
            "  testo vero  ",
        ]
        with (
            mock.patch("ocr._tesseract", return_value=finto),
            mock.patch("ocr.time.sleep") as dormi,
        ):
            testo = _ocr_single_slide(Path("slide.png"), "ita")
        self.assertEqual(testo, "testo vero")
        self.assertEqual(finto.image_to_string.call_count, 2)
        dormi.assert_called_once_with(1.0)

    def test_ultimo_tentativo_senza_lingua(self) -> None:
        finto = self._finto()
        lingua_rotta = finto.TesseractError("dati della lingua rotti")
        finto.image_to_string.side_effect = [lingua_rotta, lingua_rotta, "senza lingua"]
        with (
            mock.patch("ocr._tesseract", return_value=finto),
            mock.patch("ocr.time.sleep"),
        ):
            testo = _ocr_single_slide(Path("slide.png"), "ita", max_retries=2)
        self.assertEqual(testo, "senza lingua")
        # L'ultima chiamata e' quella di ripiego: nessun `lang=`.
        self.assertEqual(finto.image_to_string.call_args_list[-1], mock.call("slide.png"))

    def test_tutto_fallito_diventa_nessun_testo(self) -> None:
        import ocr

        finto = self._finto()
        finto.image_to_string.side_effect = finto.TesseractError("sempre rotto")
        with (
            mock.patch("ocr._tesseract", return_value=finto),
            mock.patch("ocr.time.sleep"),
        ):
            testo = _ocr_single_slide(Path("slide.png"), "ita", max_retries=2)
        self.assertEqual(testo, ocr._TESTO_NESSUN_TESTO)

class TestNessunaGraficaNonPassaSilenziosamente(unittest.TestCase):
    """Senza converter il programma si ferma invece di degradare.

    Il difetto che copre: il fallback Python ricostruiva le slide mettendo
    solo testo e la prima immagine. Il video usciva uguale, l'OCR ne ricavava
    molto meno, la sincronizzazione peggiorava: e nulla lo diceva, se non una
    riga di avviso che scorreva fra altre duecento. Un green che nasconde un
    risultato peggiore.

    Il progetto per questo non mette python-pptx fra le dipendenze, e qui la
    scelta arriva fino in fondo: il fallback non parte da solo.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name) / "ppt_pdf"
        self.out_dir.mkdir()
        self.ppt = Path(self.tmp.name) / "presentazione.pptx"
        self.ppt.write_bytes(b"sorgente")

    def tearDown(self):
        self.tmp.cleanup()

    def _nessun_converter(self):
        return mock.patch.multiple(
            "ocr",
            _find_soffice=mock.Mock(return_value=None),
            _find_genoffice=mock.Mock(return_value=None),
            _find_onlyoffice=mock.Mock(return_value=None),
            _find_powerpoint=mock.Mock(return_value=False),
        )

    def test_senza_converter_si_ferma(self):
        with (
            self._nessun_converter(),
            mock.patch("ocr._pptx_fallback_to_pdf") as fallback,
            self.assertRaises(RuntimeError),
        ):
            convert_presentation_to_pdf(self.ppt, self.out_dir)
        fallback.assert_not_called()

    def test_il_fallback_prodotivo_non_scappa(self):
        """Il punto: il fallback restituisce un Path, quindi non darebbe errore.

        Senza questo caso il test passerebbe anche col fallback attivo: tornerebbe
        un Path e nessuno guarderebbe dentro.
        """
        with (
            self._nessun_converter(),
            mock.patch("ocr._pptx_fallback_to_pdf", return_value=True),
            self.assertRaises(RuntimeError),
        ):
            convert_presentation_to_pdf(self.ppt, self.out_dir)

    def test_converter_rotto_ferma_anche_se_uno_c_e(self):
        """Il problema non e' solo l'assenza di converter: e' anche il fallimento."""
        with (
            mock.patch("ocr._find_soffice", return_value="soffice"),
            mock.patch("ocr._find_genoffice", return_value=None),
            mock.patch("ocr._find_powerpoint", return_value=False),
            mock.patch("ocr._find_onlyoffice", return_value=None),
            mock.patch("ocr._esegui_converter", return_value=mock.Mock(returncode=1, stderr="rotto", stdout="")),
            mock.patch("ocr._pptx_fallback_to_pdf", return_value=True),
            self.assertRaises(RuntimeError),
        ):
            convert_presentation_to_pdf(self.ppt, self.out_dir)

    def test_il_flag_apre_il_fallback(self):
        """Chi sa che il proprio file e' solo testo deve poter procedere."""

        def _fallback_che_scrive(ppt_path, pdf_path):
            pdf_path.write_bytes(b"pdf ricostruito")
            return True

        with self._nessun_converter(), mock.patch(
            "ocr._pptx_fallback_to_pdf", side_effect=_fallback_che_scrive
        ):
            risultato = convert_presentation_to_pdf(self.ppt, self.out_dir, fallback_senza_grafica=True)
        self.assertEqual(risultato, self.out_dir / "presentazione.pdf")
        self.assertTrue((self.out_dir / "presentazione.pdf").exists())

    def test_il_messaggio_dice_cosa_fare(self):
        """Un blocco senza via d'uscita e' un vicolo cieco."""
        with (
            self._nessun_converter(),
            mock.patch("ocr._pptx_fallback_to_pdf", return_value=True),
            self.assertRaises(RuntimeError) as ctx,
        ):
            convert_presentation_to_pdf(self.ppt, self.out_dir)
        testo = str(ctx.exception)
        self.assertIn("LibreOffice", testo)
        self.assertIn("--fallback-senza-grafica", testo)
        self.assertIn("PDF", testo)


class TestTestoNativoDelPdf(unittest.TestCase):
    """Il testo che il PDF contiene gia' non va ricostruito con l'OCR.

    Tesseract ricostruisce i caratteri da un'immagine: il testo digitale e'
    migliore per costruzione, e sui PDF prodotti da LibreOffice/PowerPoint
    esiste. Sul deck esportato come immagini (NotebookLM) le pagine sono vuote
    e si torna all'OCR, che e' il comportamento di sempre.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.radice = Path(self.tmp.name)
        self.out = self.radice / "slide"
        self.out.mkdir()

    def _pdf(self, testi: list[str]) -> Path:
        """PDF vero: una pagina per testo, vuota quella con stringa vuota."""
        import pymupdf as fitz

        doc = fitz.open()
        for testo in testi:
            page = doc.new_page(width=1280, height=720)
            if testo:
                page.insert_text((72, 120), testo, fontsize=24)
        path = self.radice / "presentazione.pdf"
        doc.save(str(path))
        doc.close()
        return path

    def test_pagine_con_testo_digitale_non_passano_da_tesseract(self):
        pdf = self._pdf(
            [
                "Il monopolio delle piattaforme e le economie di rete",
                "Seconda pagina: regole e sanzioni",
            ]
        )
        # Sia il lavoro (OCR) sia il preflight delle lingue devono restare
        # spenti: su un deck tutto digitale Tesseract non c'entra.
        with (
            mock.patch("ocr._ocr_single_slide", side_effect=AssertionError("OCR non doveva partire")),
            mock.patch("ocr._tesseract", side_effect=AssertionError("Tesseract non doveva partire")) as tess,
        ):
            _files, testi = extract_slides_text_ocr(pdf, self.out, lang="ita", dpi=72, workers=1)
        tess.assert_not_called()
        self.assertEqual(len(testi), 2)
        self.assertIn("monopolio delle piattaforme", testi[0])
        self.assertIn("regole e sanzioni", testi[1])

    def test_pagina_senza_testo_va_ancora_da_ocr(self):
        pdf = self._pdf(["Pagina con testo digitale sufficiente per il deck", ""])
        with mock.patch("ocr._ocr_single_slide", return_value="testo letto dall'immagine") as ocr:
            _files, testi = extract_slides_text_ocr(pdf, self.out, lang="ita", dpi=72, workers=1)
        self.assertIn("testo digitale sufficiente", testi[0])
        self.assertEqual(testi[1], "testo letto dall'immagine")
        self.assertEqual(ocr.call_count, 1)

    def test_deck_di_solo_immagini_usa_l_ocr_come_prima(self):
        # Il caso del materiale reale: PDF senza testo, nessuna pagina nativa.
        pdf = self._pdf(["", ""])
        with mock.patch("ocr._ocr_single_slide", return_value="dal OCR") as ocr:
            _files, testi = extract_slides_text_ocr(pdf, self.out, lang="ita", dpi=72, workers=1)
        self.assertEqual(testi, ["dal OCR", "dal OCR"])
        self.assertEqual(ocr.call_count, 2)


class TestRicercaAudio(unittest.TestCase):
    """Ricerca dell'audio: una cartella con suffisso audio non e' un audio.

    `pipeline_inputs` non ha un file di test dedicato fra i test mirati, quindi
    il caso sta qui insieme agli altri test sui materiali in ingresso.
    """

    def test_cartella_con_suffisso_audio_non_e_scelta(self):
        import os

        from config import AUDIO_SEARCH_SUFFIXES
        from pipeline_inputs import find_audio_file

        estensione = next(iter(AUDIO_SEARCH_SUFFIXES))
        with tempfile.TemporaryDirectory() as tmp:
            radice = Path(tmp)
            audio = radice / f"registrazione{estensione}"
            audio.write_bytes(b"audio finto")
            cartella = radice / f"vecchio{estensione}"
            cartella.mkdir()
            # La cartella e' piu' recente: senza `is_file()` sarebbe scelta al
            # posto del file e la pipeline aprirebbe una directory.
            os.utime(audio, (1_000_000, 1_000_000))
            os.utime(cartella, (2_000_000, 2_000_000))
            self.assertEqual(find_audio_file(radice), audio)

    def test_solo_la_cartella_non_restituisce_niente(self):
        from config import AUDIO_SEARCH_SUFFIXES
        from pipeline_inputs import find_audio_file

        estensione = next(iter(AUDIO_SEARCH_SUFFIXES))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / f"vecchio{estensione}").mkdir()
            self.assertIsNone(find_audio_file(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
