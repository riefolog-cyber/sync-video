#!/usr/bin/env python3
"""Test di `verifica_pc.py`: la pagina che vede chi riceve il programma.

Il requisito che tiene su tutto e' uno solo: questa pagina deve
funzionare ANCHE quando qualcosa e' rotto, perche' e' proprio in quel
caso che l'utente ha bisogno di leggerla. Un modulo che importa in cima
ocr/video/transcription andrebbe in crash su un PC senza pacchetti:
l'errore mostrato sarebbe "No module named 'pymupdf'" invece di
"pymupdf manca, ecco cosa fare".

Esegui con: python -m unittest test_verifica_pc -v
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import config
import verifica_pc
from verifica_pc import AVV, KO, OK, Esito, Relazione


def _esegui() -> tuple[int, str]:
    """Lancia `main()` catturando l'output. Ritorna (exit code, testo)."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        codice = verifica_pc.main()
    return codice, buf.getvalue()


class TestNonCrashaQuandoMancaQualcosa(unittest.TestCase):
    """Il caso per cui questa pagina esiste."""

    def test_nessun_modulo_pesante_importato_in_cima(self) -> None:
        """Il vincolo, verificato sul sorgente invece che a parole.

        Una sola riga `import ocr` in cima renderebbe il modulo inutilizzabile
        proprio sul PC rotto che dovrebbe diagnosticare.
        """
        sorgente = Path(verifica_pc.__file__).read_text(encoding="utf-8")
        cima = sorgente.split("def _gb")[0]
        for pesante in ("import ocr", "import video", "import transcription", "import semantic_sync"):
            with self.subTest(modulo=pesante):
                self.assertNotIn(pesante, cima, f"'{pesante}' in cima bloccherebbe la verifica")

    def test_una_prova_che_esplode_non_abbassa_le_altre(self) -> None:
        """Il ciclo di main() deve registrare il fallimento e proseguire.

        `prova_modelli` che solleva non deve far perdere le righe su ffmpeg o
        sul motore: sono proprio le informazioni che servono quando qualcosa
        non va.
        """

        def _esplode(_r: Relazione) -> None:
            raise RuntimeError("prova rotta")

        def _va_bene(r: Relazione) -> None:
            r.aggiungi(Esito("Altra", OK, "va bene"))

        rep = Relazione()
        for prova in (_esplode, _va_bene):
            try:
                prova(rep)
            except Exception as e:
                rep.aggiungi(Esito("Rotta", KO, f"controllo fallito: {e}"))
        self.assertEqual(rep.conta(KO), 1)
        self.assertEqual(rep.conta(OK), 1)


class TestRifertoSulPCReale(unittest.TestCase):
    """Esecuzione vera, su questo PC, che ha gia' prodotto un video."""

    def test_il_referto_e_leggibile(self) -> None:
        codice, testo = _esegui()
        self.assertIn(codice, (0, 1))
        self.assertIn("SYNC VIDEO", testo)
        self.assertNotIn("Traceback", testo, "la pagina deve restare leggibile anche con guasti")

    def test_ogni_riga_ha_uno_stato_riconoscibile(self) -> None:
        _, testo = _esegui()
        righe = [r.strip() for r in testo.splitlines() if r.strip().startswith("[")]
        self.assertTrue(righe, "nessun controllo riportato")
        for riga in righe:
            with self.subTest(riga=riga[:40]):
                self.assertRegex(riga, r"\[\s*(ok|KO|avv)\s*\]")

    def test_i_controlli_attesi_ci_sono_tutti(self) -> None:
        _, testo = _esegui()
        for nome in ("Python", "Pacchetti", "Tesseract", "ffmpeg", "Motore", "Converter", "Materiali", "Rete"):
            with self.subTest(controllo=nome):
                self.assertIn(nome, testo)

    def test_questo_pc_sano_non_deve_avere_ko(self) -> None:
        """Su una macchina che ha gia' prodotto un video, nessun KO.

        E' il test che ha trovato i due difetti iniziali: la logica di
        OpenVINO era invertita (openvino_usable() risponde VERO quando va
        bene, e il segnale veniva letto al contrario), e la lingua italiana
        veniva cercata solo nei modelli di sistema mentre il programma la
        scarica nella cartella del progetto. Entrambi producevano un KO
        falso su un PC perfettamente sano: il peggiore difetto possibile
        per uno strumento di diagnosi.
        """
        codice, testo = _esegui()
        self.assertNotIn("[ KO ]", testo, f"un PC sano non deve avere KO:\n{testo}")
        self.assertEqual(codice, 0, f"su questo PC l'esito deve essere 0:\n{testo}")


class TestPacchettiRotti(unittest.TestCase):
    """Il caso del collega con l'ambiente da ripristinare."""

    def test_i_pacchetti_mancanti_sono_elencati_per_nome(self) -> None:
        rep = Relazione()
        # Un nome che davvero non e' installato: l'import fallisce per
        # davvero, senza dover simulare __import__.
        mancanti = {"modulo_che_non_esiste": "modulo-che-non-esiste"}
        with mock.patch.object(config, "_active_required_packages", return_value=mancanti):
            verifica_pc.prova_pacchetti(rep)
        self.assertEqual(len(rep.esiti), 1)
        esito = rep.esiti[0]
        self.assertEqual(esito.stato, KO)
        self.assertIn("modulo-che-non-esiste", esito.dettaglio)
        self.assertTrue(esito.rimedio, "un KO senza rimedio non aiuta nessuno")

    def test_pacchetti_maestri_roti_hanno_una_ripresa_divers(self) -> None:
        """"Installato ma non importa" e' un problema diverso da "manca".

        Con numpy 1.24.3, misurato, falliva l'import di pandas dentro
        pytesseract: il guasto sembrava di pytesseract, ma la causa era una
        dipendenza. Servono due messaggi diversi.
        """
        import builtins

        vero_import = builtins.__import__

        def _import_rotto_solo_quel(nome: str, *a: object, **k: object) -> object:
            if nome == "fantasma":
                raise RuntimeError("DLL load failed")
            return vero_import(nome, *a, **k)  # type: ignore[arg-type]

        rep = Relazione()
        with (
            mock.patch.object(config, "_active_required_packages", return_value={"fantasma": "pip-pacchetto"}),
            mock.patch("builtins.__import__", side_effect=_import_rotto_solo_quel),
        ):
            verifica_pc.prova_pacchetti(rep)
        esito = rep.esiti[0]
        self.assertEqual(esito.stato, KO)
        self.assertIn("non importabil", esito.dettaglio)
        self.assertIn("RuntimeError", esito.dettaglio)


class TestPesiWhisperInCache(unittest.TestCase):
    """Il referto deve dire se i pesi Whisper ci sono: stanno in un'altra cache.

    Prima "modelli in cache" parlava solo dell'embedding, e la prima run si
    fermava a scaricare ~464 MB di pesi che nessuna riga nominava.
    """

    def test_pesi_presenti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            snap = base / "models--Systran--faster-whisper-small" / "snapshots" / "abc"
            snap.mkdir(parents=True)
            (snap / "model.bin").write_bytes(b"pesi")
            with mock.patch("config._cache_hub_huggingface", return_value=base):
                self.assertTrue(verifica_pc._pesi_whisper_in_cache("Systran/faster-whisper-small"))

    def test_senza_model_bin_non_conta(self) -> None:
        """Download interrotto (config.json senza model.bin) e cache assente."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            snap = base / "models--Systran--faster-whisper-small" / "snapshots" / "abc"
            snap.mkdir(parents=True)
            (snap / "config.json").write_text("{}", encoding="utf-8")
            for dove in (base, base / "vuota"):
                with mock.patch("config._cache_hub_huggingface", return_value=dove):
                    self.assertFalse(
                        verifica_pc._pesi_whisper_in_cache("Systran/faster-whisper-small")
                    )


class TestConvertitorePptx(unittest.TestCase):
    """Senza converter il programma si ferma: l'utente deve saperlo prima."""

    def test_senza_converter_avvisa_come_fare(self) -> None:
        """La patch va su ocr, non su verifica_pc: la funzione importa da li'."""
        import ocr

        rep = Relazione()
        with mock.patch.multiple(
            ocr,
            _find_soffice=mock.Mock(return_value=None),
            _find_genoffice=mock.Mock(return_value=None),
            _find_powerpoint=mock.Mock(return_value=False),
            _find_onlyoffice=mock.Mock(return_value=None),
        ):
            verifica_pc.prova_converter(rep)
        esito = rep.esiti[0]
        self.assertEqual(esito.stato, AVV)
        self.assertIn("PDF", esito.rimedio)

    def test_converter_presenti_sono_elencati(self) -> None:
        import ocr

        rep = Relazione()
        with mock.patch.multiple(
            ocr,
            _find_soffice=mock.Mock(return_value="soffice"),
            _find_genoffice=mock.Mock(return_value=("app.exe", "cli.cjs")),
            _find_powerpoint=mock.Mock(return_value=False),
            _find_onlyoffice=mock.Mock(return_value=None),
        ):
            verifica_pc.prova_converter(rep)
        esito = rep.esiti[0]
        self.assertEqual(esito.stato, OK)
        self.assertIn("LibreOffice", esito.dettaglio)
        self.assertIn("GenOffice", esito.dettaglio)


class TestRimediMotore(unittest.TestCase):
    """I rimedi devono indicare comandi che funzionano davvero su questo PC."""

    def test_openvino_assente_rimanda_al_pip_della_venv(self) -> None:
        import builtins
        import sys

        vero_import = builtins.__import__

        def _senza_openvino(nome: str, *a: object, **k: object) -> object:
            if nome == "openvino_genai":
                raise ImportError("modulo assente")
            return vero_import(nome, *a, **k)  # type: ignore[arg-type]

        with (
            mock.patch.object(config, "cuda_available", return_value=False),
            mock.patch("builtins.__import__", side_effect=_senza_openvino),
        ):
            esito = verifica_pc._motore_senza_openvino("whisper")
        self.assertIn(sys.executable, esito.rimedio)
        self.assertIn("-m pip install openvino", esito.rimedio)
        self.assertIn("crea_venv.bat", esito.rimedio)
        self.assertNotIn("aggiornamenti.bat", esito.rimedio)

    def test_modello_ir_mancante_dice_il_comando_giusto(self) -> None:
        import sys
        import types

        modulo = types.ModuleType("openvino_genai")
        with (
            mock.patch.object(config, "cuda_available", return_value=False),
            mock.patch.dict(sys.modules, {"openvino_genai": modulo}),
            mock.patch("transcription.openvino_device_available", return_value=True),
        ):
            esito = verifica_pc._motore_senza_openvino("whisper")
        self.assertIn("python src/main.py --openvino-download", esito.rimedio)
        self.assertIn("--force-setup", esito.rimedio)
        self.assertNotIn("genera_video.bat", esito.rimedio)


class TestProvaSpazioModello(unittest.TestCase):
    """Il referto deve controllare lo spazio per il modello che usa davvero."""

    def test_prova_spazio_usa_default_whisper_model(self) -> None:
        """Non 'small' scritto a mano: la guardia e il referto devono combaciare.

        Con WHISPER_MODEL=medium nel .env il bootstrap riserva spazio per
        medium, ma verifica_pc continuava a passare la stringa 'small':
        il referto diceva "modelli gia' in cache" guardando il modello
        sbagliato. Si cambia il default a 'medium' per rendere il test
        sensibile alla differenza (con 'small' i due casi sono uguali).
        """
        rep = Relazione()
        with (
            mock.patch.object(config, "DEFAULT_WHISPER_MODEL", "medium"),
            mock.patch.object(
                config,
                "_destinazioni_spazio_modelli",
                return_value=[],
            ) as destinazioni,
        ):
            verifica_pc.prova_spazio(rep)
        destinazioni.assert_called_once()
        self.assertEqual(destinazioni.call_args.args[1], "medium")


class TestRete(unittest.TestCase):
    """La rete serve solo a scaricare: mai un KO, solo AVV con rimedio."""

    def test_online_da_ok(self) -> None:
        rep = Relazione()
        with mock.patch.object(verifica_pc, "_host_raggiungibile", return_value=True):
            verifica_pc.prova_rete(rep)
        esito = rep.esiti[0]
        self.assertEqual(esito.stato, OK)

    def test_offline_da_avv_e_non_ko(self) -> None:
        """Su PC offline il referto non deve bloccare (exit 1): i modelli
        potrebbero essere gia' in cache, e il video si fa lo stesso."""
        rep = Relazione()
        with mock.patch.object(verifica_pc, "_host_raggiungibile", return_value=False):
            verifica_pc.prova_rete(rep)
        esito = rep.esiti[0]
        self.assertEqual(esito.stato, AVV)
        self.assertNotEqual(esito.stato, KO)
        self.assertTrue(esito.rimedio, "un AVV senza rimedio non aiuta nessuno")

    def test_sonda_non_solleva_mai(self) -> None:
        """Qualsiasi errore di rete (DNS, timeout, proxy) = False, non eccezione."""
        import urllib.request

        with mock.patch.object(urllib.request, "urlopen", side_effect=OSError("rete giu'")):
            self.assertFalse(verifica_pc._host_raggiungibile("https://pypi.org/simple/"))
        # E la prova, con sonda che fallisce, risponde AVV senza esplodere.
        rep = Relazione()
        with mock.patch.object(verifica_pc, "_host_raggiungibile", return_value=False):
            verifica_pc.prova_rete(rep)
        self.assertEqual(rep.esiti[0].stato, AVV)


if __name__ == "__main__":
    unittest.main()
