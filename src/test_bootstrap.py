#!/usr/bin/env python3
"""
Test unitari per `config._ensure_pip_packages` (bootstrap delle dipendenze).
Non tocca pip né la rete: mocka i metadata delle versioni e l'installazione.

Copre il guasto reale del 16/09/2026: numpy 1.24.3 nell'ambiente rendeva
pandas non importabile, e l'errore compariva come un guasto di pytesseract.

Esegui con: python -m unittest test_bootstrap -v
"""

import builtins
import contextlib
import importlib.metadata
import importlib.util
import io
import os
import re
import sys
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

import config


class TestReqName(unittest.TestCase):
    def test_nome_senza_versione(self):
        self.assertEqual(config._req_name("pymupdf"), "pymupdf")

    def test_nome_con_versione_minima(self):
        self.assertEqual(config._req_name("numpy>=1.26.0,<2.3"), "numpy")

    def test_nome_con_trattino(self):
        self.assertEqual(config._req_name("faster-whisper>=1.2.1"), "faster-whisper")


def _normalizza_pacchetto(nome: str) -> str:
    """Nome di distribuzione normalizzato come fa PyPI (`faster-whisper`)."""
    return re.sub(r"[-_.]+", "-", nome).lower()


class TestChiaviSonoNomiDiImport(unittest.TestCase):
    """La chiave di `_REQUIRED_PACKAGES` e' il nome di IMPORT, non quello di pip.

    `_ensure_pip_packages` chiude con ``__import__(chiave)``: una chiave
    sbagliata (`python_pptx` invece di `pptx`) non fa fallire l'installazione,
    fa uscire il programma con "Pacchetti installati ma non importabili" e una
    diagnosi che accusa numpy. Qui la chiave viene confrontata con quello che
    la metadata dichiara come nome di import del pacchetto: l'errore esce in
    CI invece che sul PC dell'utente.
    """

    def test_ogni_chiave_e_il_nome_di_import_del_pacchetto(self) -> None:
        # `packages_distributions()` legge la top_level della metadata
        # installata (la stessa che scrive pip): nome di import -> pacchetti.
        mappa = importlib.metadata.packages_distributions()
        for chiave, spec in config._active_required_packages().items():
            nome_pip = _normalizza_pacchetto(config._req_name(spec))
            try:
                importlib.metadata.version(nome_pip)
            except importlib.metadata.PackageNotFoundError:
                # Non installato qui (pacchetto opzionale o altra
                # piattaforma): non c'e' niente da confrontare, e non tocca a
                # questo test dire che manca.
                continue
            with self.subTest(chiave=chiave):
                fornitori = {_normalizza_pacchetto(nome) for nome in mappa.get(chiave, [])}
                if not fornitori and importlib.util.find_spec(chiave) is not None:
                    # Modulo presente ma senza voce di top_level (installazioni
                    # anomale): niente verdetto, non un falso rosso.
                    continue
                self.assertIn(
                    nome_pip,
                    fornitori,
                    f"la chiave '{chiave}' non e' il modulo fornito da '{spec}' "
                    f"(la metadata dice: {sorted(fornitori) or 'nessuno'})",
                )


class TestSpecOk(unittest.TestCase):
    def test_versione_sufficiente(self):
        self.assertTrue(config._spec_ok("numpy>=1.26.0,<2.3", "1.26.4"))

    def test_versione_troppo_vecchia(self):
        self.assertFalse(config._spec_ok("numpy>=1.26.0,<2.3", "1.24.3"))

    def test_nessuna_versione_richiesta(self):
        self.assertTrue(config._spec_ok("pymupdf", "0.0.1"))

    def test_spec_non_parseabile_non_blocca_avvio(self):
        self.assertTrue(config._spec_ok("numpy>=>1", "1.0.0"))


class TestVersioneInstallata(unittest.TestCase):
    """La mappa veloce dalle cartelle .dist-info deve dire lo stesso di importlib."""

    def setUp(self) -> None:
        config._versioni_installate.cache_clear()

    def test_coincide_con_importlib_per_i_pacchetti_installati(self) -> None:
        for nome in ("numpy", "pillow", "pymupdf", "pydub"):
            try:
                atteso = importlib.metadata.version(nome)
            except importlib.metadata.PackageNotFoundError:
                continue
            with self.subTest(pacchetto=nome):
                self.assertEqual(config._installed_version(nome), atteso)

    def test_nome_scritto_diverso_trova_la_stessa_versione(self) -> None:
        self.assertEqual(
            config._installed_version("Pillow"), config._installed_version("pillow")
        )
        self.assertEqual(
            config._installed_version("python_pptx"),
            config._installed_version("python-pptx"),
        )

    def test_pacchetto_assente_resta_none(self) -> None:
        self.assertIsNone(config._installed_version("pacchetto-inesistente-xyz"))

    def test_ripiega_su_importlib_se_la_mappa_non_lo_ha(self) -> None:
        with (
            mock.patch.object(config, "_versioni_installate", return_value={}),
            mock.patch("importlib.metadata.version", return_value="9.9.9") as versione,
        ):
            self.assertEqual(config._installed_version("qualcosa"), "9.9.9")
        versione.assert_called_once_with("qualcosa")

    def test_ripiego_assente_non_esplode(self) -> None:
        with (
            mock.patch.object(config, "_versioni_installate", return_value={}),
            mock.patch(
                "importlib.metadata.version",
                side_effect=importlib.metadata.PackageNotFoundError("x"),
            ),
        ):
            self.assertIsNone(config._installed_version("qualcosa"))


class TestMissingOrOld(unittest.TestCase):
    def _con_versione(self, versione):
        return mock.patch("config._installed_version", return_value=versione)

    def test_assente(self):
        with self._con_versione(None):
            self.assertEqual(config._missing_or_old("numpy>=1.26.0,<2.3"), "assente")

    def test_vecchio(self):
        with self._con_versione("1.24.3"):
            self.assertEqual(config._missing_or_old("numpy>=1.26.0,<2.3"), "versione 1.24.3")

    def test_a_posto(self):
        with self._con_versione("1.26.4"):
            self.assertIsNone(config._missing_or_old("numpy>=1.26.0,<2.3"))


class TestFinestraAv(unittest.TestCase):
    """PyAV deve stare nella finestra che faster-whisper usa davvero.

    Sotto (av vecchio senza metadata_errors) e sopra (av 19 che l'ha rimosso)
    la trascrizione muore a runtime con TypeError, mentre l'import riesce: il
    bootstrap deve accorgersene prima, non dopo 10 minuti di run.
    """

    REQ = config._REQUIRED_PACKAGES["av"]

    def test_chiave_presente(self) -> None:
        self.assertIn("av", config._REQUIRED_PACKAGES)

    def test_vecchio_av_va_aggiornato(self) -> None:
        with mock.patch("config._installed_version", return_value="11.0.0"):
            self.assertEqual(config._missing_or_old(self.REQ), "versione 11.0.0")

    def test_av_recente_compatibile_va_bene(self) -> None:
        with mock.patch("config._installed_version", return_value="18.1.0"):
            self.assertIsNone(config._missing_or_old(self.REQ))

    def test_av19_va_sostituito(self) -> None:
        with mock.patch("config._installed_version", return_value="19.0.0"):
            self.assertEqual(config._missing_or_old(self.REQ), "versione 19.0.0")

    def test_su_arm_nativo_non_richiesto(self) -> None:
        with mock.patch.object(config, "IS_ARM", True):
            self.assertNotIn("av", config._active_required_packages())


class TestImportErrorDetail(unittest.TestCase):
    def test_include_la_causa_radice(self):
        causa = ImportError("Please upgrade numpy to >= 1.26.0 to use this pandas version")
        errore = ImportError("C extension: None not built")
        errore.__cause__ = causa
        dettaglio = config._import_error_detail(errore)
        self.assertIn("C extension", dettaglio)
        self.assertIn("causa", dettaglio)
        self.assertIn("1.26.0", dettaglio)

    def test_senza_causa(self):
        self.assertEqual(
            config._import_error_detail(ImportError("solo esterno")),
            "ImportError: solo esterno",
        )


class TestEnsurePipPackages(unittest.TestCase):
    """Comportamento di `_ensure_pip_packages` con pip e metadata mockati."""

    @staticmethod
    def _versioni(numpy_vecchio=False, assente=None):
        """Versione "tutto a posto" per ogni pacchetto.

        NON basta restituire 99.0.0: dal momento in cui un requisito ha
        un TETTO (pillow<11, per fastembed 0.5.1), 99.0.0 e' una versione
        fuori range e il pacchetto risulta da reinstallare. Qui si sceglie
        una versione che rispetta sia il pavimento sia l'eventuale tetto
        dichiarato, cosi' l'helper resta valido se i vincoli cambiano.
        """
        soglie: dict[str, int] = {}
        pinnati: dict[str, str] = {}
        for spec in config._REQUIRED_PACKAGES.values():
            # La chiave del dizionario e' il nome d'import ("PIL"), ma
            # _installed_version riceve il nome pip ("pillow").
            nome_pip = re.split(r"[<>=!~]", spec, maxsplit=1)[0].strip()
            esatto = re.search(r"==\s*([0-9][0-9A-Za-z.+-]*)", spec)
            if esatto:
                pinnati[nome_pip] = esatto.group(1)
            for tetto in re.findall(r"<\s*(\d+)", spec):
                soglie[nome_pip] = int(tetto)

        def side_effect(pip_name):
            if pip_name == "numpy" and numpy_vecchio:
                return "1.24.3"
            if pip_name == "numpy":
                # Il tetto e' <2.3: il regex `<\s*(\d+)` qui sotto leggeva
                # solo "2" e restituiva 1.0.0, sotto il pavimento 1.26.
                return "2.2.0"
            if pip_name == assente:
                return None
            # Un pin esatto (fastembed==0.5.1) non e' soddisfatto da 99.0.0:
            # restituire la versione pinnata evita reinstallazioni finte nei
            # test che verificano SOLTANTO un altro pacchetto.
            if pip_name in pinnati:
                return pinnati[pip_name]
            tetto = soglie.get(pip_name)
            if tetto is not None:
                # Appena sotto il tetto e sopra ogni pavimento dichiarato
                return f"{tetto - 1}.0.0"
            # Sopra ogni soglia minima dichiarata in _REQUIRED_PACKAGES
            return "99.0.0"

        return side_effect

    def test_aggiorna_numpy_vecchio(self):
        with (
            mock.patch("config._installed_version", side_effect=self._versioni(numpy_vecchio=True)),
            mock.patch("config._try_pip_install", return_value=True) as pip,
            mock.patch("config.log"),
        ):
            config._ensure_pip_packages()
        pip.assert_called_once_with("numpy>=1.26.0,<2.3", upgrade=True)

    def test_installa_pacchetto_assente(self):
        with (
            mock.patch("config._installed_version", side_effect=self._versioni(assente="pymupdf")),
            mock.patch("config._try_pip_install", return_value=True) as pip,
            mock.patch("config.log"),
        ):
            config._ensure_pip_packages()
        pip.assert_called_once_with("pymupdf>=1.23.0", upgrade=True)

    def test_niente_da_fare_se_tutto_a_posto(self):
        with (
            mock.patch("config._installed_version", side_effect=self._versioni()),
            mock.patch("config._try_pip_install") as pip,
            mock.patch("config.log"),
        ):
            config._ensure_pip_packages()
        pip.assert_not_called()

    def test_installazione_fallita_esce_con_errore(self):
        with (
            mock.patch("config._installed_version", side_effect=self._versioni(numpy_vecchio=True)),
            mock.patch("config._try_pip_install", return_value=False),
            mock.patch("config.log"),
            self.assertRaises(SystemExit),
        ):
            config._ensure_pip_packages()

    def test_import_rotto_esce_con_diagnosi_e_causa(self):
        import_reale = builtins.__import__

        def import_guardato(name, *args, **kwargs):
            if name == "pytesseract":
                causa = ImportError("Please upgrade numpy to >= 1.26.0 to use this pandas version")
                errore = ImportError("C extension: None not built")
                errore.__cause__ = causa
                raise errore
            return import_reale(name, *args, **kwargs)

        with (
            mock.patch("config._installed_version", side_effect=self._versioni()),
            mock.patch("config._try_pip_install") as pip,
            mock.patch("builtins.__import__", side_effect=import_guardato),
            # Il messaggio si produce quando la verifica gira: dopo
            # un'installazione (vedi `test_dopo_un_aggiornamento_la_verifica_gira`)
            # o quando la si chiede esplicitamente, come qui.
            mock.patch.dict(os.environ, {"SYNC_VIDEO_VERIFICA_IMPORT": "1"}),
            mock.patch("config.log") as log,
            self.assertRaises(SystemExit),
        ):
            config._ensure_pip_packages()
        pip.assert_not_called()
        messaggi = " ".join(str(argomento) for chiamata in log.error.call_args_list for argomento in chiamata.args)
        self.assertIn("1.26.0", messaggi)
        self.assertIn("pip check", messaggi)
        self.assertIn("pytesseract", messaggi)

    def test_import_bloccato_dall_ambiente_non_esce(self):
        """MoviePy con la DLL di PyAV bloccata: pacchetto presente, ambiente no."""
        import_reale = builtins.__import__

        def import_guardato(name, *args, **kwargs):
            if name == "moviepy":
                raise ImportError("DLL load failed while importing av")
            return import_reale(name, *args, **kwargs)

        with (
            mock.patch("config._installed_version", side_effect=self._versioni()),
            mock.patch("config._try_pip_install") as pip,
            mock.patch("builtins.__import__", side_effect=import_guardato),
            mock.patch.dict(os.environ, {"SYNC_VIDEO_VERIFICA_IMPORT": "1"}),
            mock.patch("config.log"),
        ):
            config._ensure_pip_packages()  # non deve uscire
        pip.assert_not_called()

    def test_ambiente_sano_non_importa_i_pacchetti(self):
        """Il caso normale: niente da installare, nessun import di verifica.

        Misurato il 08/12: quella verifica costava 1,39 s a OGNI avvio
        (fastembed 0,86 s, poi moviepy, av, onnxruntime) per ripetere un
        controllo che il pin delle versioni ha gia' fatto.
        """
        import_reale = builtins.__import__

        def import_guardato(name, *args, **kwargs):
            if name in config._REQUIRED_PACKAGES:
                raise AssertionError(f"verifica degli import non attesa: {name} importato")
            return import_reale(name, *args, **kwargs)

        with (
            mock.patch("config._installed_version", side_effect=self._versioni()),
            mock.patch("config._try_pip_install"),
            mock.patch("builtins.__import__", side_effect=import_guardato),
            mock.patch.dict(os.environ, {"SYNC_VIDEO_VERIFICA_IMPORT": ""}),
            mock.patch("config.log"),
        ):
            config._ensure_pip_packages()  # non deve importare niente

    def test_dopo_un_aggiornamento_la_verifica_gira(self):
        """Se questa run ha toccato l'ambiente, la verifica si fa.

        E' la rete di sicurezza per il caso del 16/09: dopo un `pip install -U`
        un pacchetto puo' restare rotto, e il messaggio giusto e' quello lungo.
        """
        import types

        visti: list[str] = []
        import_reale = builtins.__import__

        def import_guardato(name, *args, **kwargs):
            if name in config._REQUIRED_PACKAGES:
                visti.append(name)
                return types.ModuleType(name)  # niente import vero: il test resta veloce
            return import_reale(name, *args, **kwargs)

        with (
            mock.patch("config._installed_version", side_effect=self._versioni(numpy_vecchio=True)),
            mock.patch("config._try_pip_install", return_value=True),
            mock.patch("builtins.__import__", side_effect=import_guardato),
            mock.patch.dict(os.environ, {"SYNC_VIDEO_VERIFICA_IMPORT": ""}),
            mock.patch("config.log"),
        ):
            config._ensure_pip_packages()
        self.assertEqual(visti, list(config._active_required_packages()))

    def test_dopo_pip_install_la_mappa_delle_versioni_si_svuota(self):
        """Nello stesso processo _installed_version deve vedere la versione nuova.

        La mappa veloce legge le cartelle .dist-info una volta sola: dopo un
        `pip install` dentro _ensure_pip_packages, senza cache_clear()
        restituirebbe per sempre la versione di prima dell'installazione.
        """
        import tempfile
        import types
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vecchia = base / "fakepkg-1.0.dist-info"
            vecchia.mkdir()
            config._versioni_installate.cache_clear()
            self.addCleanup(config._versioni_installate.cache_clear)

            def pip_finto(pip_req, upgrade=False):
                # pip aggiorna sostituendo la cartella .dist-info.
                vecchia.rmdir()
                (base / "fakepkg-2.0.dist-info").mkdir()
                return True

            with (
                mock.patch.object(sys, "path", [str(base)]),
                mock.patch(
                    "config._active_required_packages",
                    return_value={"fakepkg": "fakepkg>=2.0"},
                ),
                mock.patch.dict(sys.modules, {"fakepkg": types.ModuleType("fakepkg")}),
                mock.patch("config._try_pip_install", side_effect=pip_finto) as pip,
                mock.patch("config.log"),
            ):
                # PRIMA: la lettura veloce mette in cache la versione vecchia.
                self.assertEqual(config._installed_version("fakepkg"), "1.0")
                config._ensure_pip_packages()
                pip.assert_called_once_with("fakepkg>=2.0", upgrade=True)
                # DOPO: la cache e' stata svuotata e si rilegge 2.0.
                self.assertEqual(config._installed_version("fakepkg"), "2.0")

    def test_la_verifica_si_puo_chiedere_con_la_variabile(self):
        for valore in ("1", "true", "SI", "yes", "on", " 1 "):
            with mock.patch.dict(os.environ, {"SYNC_VIDEO_VERIFICA_IMPORT": valore}):
                self.assertTrue(config._verifica_import_richiesta(), valore)
        for valore in ("", "0", "no", "boh"):
            with mock.patch.dict(os.environ, {"SYNC_VIDEO_VERIFICA_IMPORT": valore}):
                self.assertFalse(config._verifica_import_richiesta(), valore)


class TestLoadEnvFile(unittest.TestCase):
    """Parser del .env: commenti, virgolette, `export`, BOM.

    Il caso che motivò il test è la virgoletta di apertura SENZA chiusura:
    il valore tornava con l'apostrofo dentro (`"ciao`) e un `_env_int`/
    `_env_float` lo rifiutava con "non numerica", cioè un avviso che
    puntava al numero invece che al .env malformato.
    """

    def _carica(self, testo: str) -> dict[str, str]:
        import os
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text(testo, encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                for k in list(os.environ):
                    if k.startswith("S2VTEST_"):
                        del os.environ[k]
                config._load_env_file(p)
                return {k: v for k, v in os.environ.items() if k.startswith("S2VTEST_")}

    def test_unclosed_quote_does_not_swallow_comment(self):
        env = self._carica('S2VTEST_A="ciao # nota\n')
        self.assertEqual(env["S2VTEST_A"], "ciao")

    def test_unclosed_quote_is_numeric_when_it_should_be(self):
        # Il caso reale: SEMANTIC_WINDOW="4 # finestre" -> non deve diventare
        # '"4', che _env_float rifiutava come "non numerica".
        env = self._carica('S2VTEST_B="4 # quattro secondi\n')
        self.assertEqual(env["S2VTEST_B"], "4")

    def test_closed_quote_with_trailing_comment(self):
        env = self._carica('S2VTEST_C="[a-z]+" # pattern\n')
        self.assertEqual(env["S2VTEST_C"], "[a-z]+")

    def test_single_quotes(self):
        env = self._carica("S2VTEST_D='ciao mondo'\n")
        self.assertEqual(env["S2VTEST_D"], "ciao mondo")

    def test_hash_inside_closed_quotes_is_kept(self):
        env = self._carica('S2VTEST_E="a#b"\n')
        self.assertEqual(env["S2VTEST_E"], "a#b")

    def test_unquoted_value_stops_at_hash(self):
        env = self._carica("S2VTEST_F=ab # nota\n")
        self.assertEqual(env["S2VTEST_F"], "ab")

    def test_export_prefix_and_comments(self):
        env = self._carica("# commento\nexport S2VTEST_G=7\n\n")
        self.assertEqual(env["S2VTEST_G"], "7")

    def test_line_without_equals_is_ignored(self):
        env = self._carica("S2VTEST_H\n")
        self.assertEqual(env, {})

    def test_existing_env_is_not_overwritten(self):
        import os
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("S2VTEST_I=da_env_file\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"S2VTEST_I": "gia_impostata"}):
                config._load_env_file(p)
                self.assertEqual(os.environ["S2VTEST_I"], "gia_impostata")

    def test_file_non_utf8_non_blocca_l_import(self) -> None:
        """Un .env non leggibile non deve uccidere l'import di config.

        senza il try/except sulla read_text, un file con byte non UTF-8
        faceva morire anche --version, --help e verifica_pc, cioe' proprio
        i comandi che servono per diagnosticare il .env rotto.
        """
        import os
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_bytes(b"S2VTEST_NON_UTF8=\xff\nS2VTEST_OK=si\n")
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("config.log") as log,
            ):
                config._load_env_file(p)  # non deve sollevare
                self.assertNotIn("S2VTEST_NON_UTF8", os.environ)
                self.assertNotIn("S2VTEST_OK", os.environ)
            self.assertTrue(log.warning.called, "manca l'avviso che nomina il file")
            self.assertEqual(log.warning.call_args.args[1], p)

    def test_chiave_invalida_viene_ignorata(self) -> None:
        """Le chiavi non valide non devono far sollevare ValueError da os.environ."""
        import os
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            # Prima cifra e trattino: os.environ li rifiuta entrambi.
            p.write_text("1S2VTEST_BAD=nope\nS2VTEST-BAD=nope2\nS2VTEST_OK=si\n", encoding="utf-8")
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("config.log") as log,
            ):
                config._load_env_file(p)
                self.assertEqual(os.environ.get("S2VTEST_OK"), "si")
                self.assertNotIn("1S2VTEST_BAD", os.environ)
                self.assertNotIn("S2VTEST-BAD", os.environ)
            self.assertEqual(log.warning.call_count, 2)
            self.assertIn("1S2VTEST_BAD", str(log.warning.call_args_list[0]))
            self.assertEqual(log.warning.call_args_list[0].args[1], p)


class TestEnvPath(unittest.TestCase):
    """Il .env si legge dalla radice del progetto, non da accanto a config.py."""

    def test_env_letto_dalla_radice(self) -> None:
        from hardware import project_root

        self.assertEqual(config._env_path(), project_root() / ".env")
        # La radice e' riconoscibile da src/config.py: se config.py si
        # spostasse in src/, il vecchio Path(__file__).parent/.env puntava
        # a una cartella senza il file, senza dirlo a nessuno.
        self.assertTrue((config._env_path().parent / "strumenti" / "requirements.txt").is_file())


class TestAnnunciaPrimoAvvio(unittest.TestCase):
    """Il primo avvio scarica qualche GB: dirlo PRIMA, non durante.

    Il silenzio di un download da gigabyte è indistinguibile da un blocco, e la
    cosa più probabile a quel punto è chiudere il programma. Il caso da
    coprire è anche l'opposto: quando i modelli ci sono già l'annuncio non deve
    ripetersi, altrimenti è rumore che impedisce di leggere il resto.
    """

    def test_cache_vuota_annuncia(self):
        import tempfile
        from pathlib import Path

        from config import _modelli_mancanti

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # fastembed crea la cartella PRIMA di scaricare: una cartella che
            # esiste ma è vuota non significa "già scaricato".
            (root / "embedding_model").mkdir()
            mancanti = _modelli_mancanti(root / "embedding_model", "small")
            self.assertTrue(mancanti)
            self.assertIn("embedding", mancanti[0][0])

    def test_cache_piena_non_annuncia_nulla(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from config import _modelli_mancanti

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "embedding_model"
            cache.mkdir()
            (cache / "modello.onnx").write_bytes(b"x" * 32)
            # Anche whisper "in cache": con i due presenti non deve stampare.
            with mock.patch("config._cache_whisper_faster") as hf:
                hf.return_value = cache
                self.assertEqual(_modelli_mancanti(cache, "small"), [])

    def test_una_cartella_di_zero_byte_non_conta(self):
        # Un file da 0 byte è il segnale di un download interrotto: contarlo
        # come "scaricato" riporterebbe il problema al primo vero avvio utile.
        import tempfile
        from pathlib import Path

        from config import _modelli_mancanti

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "m"
            cache.mkdir()
            (cache / "vuoto.bin").write_bytes(b"")
            self.assertTrue(_modelli_mancanti(cache, "small"))

    def test_il_modello_whisper_annunciato_e_quello_usato(self):
        # faster-whisper scarica dalla cache HUB, non in .cache/: annunciare la
        # directory sbagliata promette un download che non parte e nasconde
        # quello che parte davvero.
        import tempfile
        from pathlib import Path
        from unittest import mock

        from config import _modelli_mancanti

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "embedding_model"
            cache.mkdir()
            (cache / "m.onnx").write_bytes(b"x")
            with mock.patch("config._cache_whisper_faster") as hf:
                hf.return_value = Path(td) / "non_esiste"
                mancanti = _modelli_mancanti(cache, "small")
            nomi = " ".join(n for n, _ in mancanti)
            self.assertIn("whisper small", nomi)
            self.assertNotIn("openvino", nomi.lower())

    def test_la_cache_whisper_e_indicata_con_il_nome_del_modello(self):
        # faster-whisper indicizza i modelli come Systran/faster-whisper-<taglia>,
        # quindi con WHISPER_MODEL=base va cercato -base e non -small.
        with mock.patch("config._cache_hub_huggingface") as hub:
            hub.return_value = Path("/hub")
            d = config._cache_whisper_faster("base")
        self.assertEqual(d, Path("/hub/models--Systran--faster-whisper-base"))

    def test_la_cache_whisper_su_HF_HUB_CACHE_non_su_HF_HOME(self):
        # HF_HUB_CACHE ha precedenza su HF_HOME nella libreria: guardando solo
        # HF_HOME/hub, un utente con HF_HUB_CACHE riceverebbe l'annuncio del
        # primo avvio a ogni run perche' la cache vera e' altrove.
        with mock.patch("huggingface_hub.constants.HF_HUB_CACHE", str(Path("/custom/hub"))):
            self.assertEqual(config._cache_hub_huggingface(), Path("/custom/hub"))

    def test_cache_hub_se_huggingface_hub_non_c_e_in_importabile(self):
        # La libreria onora HF_HOME aggiungendo /hub: senza di lei la riserva
        # deve ricostruire la stessa catena.
        vuoto_hub = mock.patch("huggingface_hub.constants.HF_HUB_CACHE", "")
        with mock.patch.dict(os.environ, {"HF_HOME": str(Path("/home/hf"))}, clear=False), vuoto_hub:
            self.assertEqual(config._cache_hub_huggingface(), Path("/home/hf/hub"))

    def test_cache_hub_da_HF_HUB_cache_senza_la_libreria(self):
        # HF_HUB_CACHE e' la cache GIA' (non un parent come HF_HOME): aggiungere
        # /hub darebbe un percorso inesistente e l'annuncio ripeterebbe ogni run.
        with mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(Path("/direct/hub"))},
                             clear=False), mock.patch("huggingface_hub.constants.HF_HUB_CACHE", ""):
            self.assertEqual(config._cache_hub_huggingface(), Path("/direct/hub"))

    def test_modello_whisper_non_standard_non_produce_annuncio(self):
        # Un repo custom o un percorso locale non ha una cartella prevedibile:
        # controllare una cartella che non verra' mai scritta significa
        # annunciare il download a ogni run, per sempre.
        self.assertIsNone(config._cache_whisper_faster("deepdml/faster-whisper-large-v3"))
        self.assertIsNone(config._cache_whisper_faster(r"C:\modelli\mio"))
        self.assertIsNone(config._cache_whisper_faster(""))

    def test_modello_whisper_custom_non_rompe_l_annuncio_embedding(self):
        with mock.patch("config._gia_scaricato", return_value=False):
            nomi = [n for n, _ in config._modelli_mancanti(Path("/tmp/e"),
                                                          "deepdml/qualcosa")]
        self.assertEqual(len(nomi), 1)
        self.assertIn("embedding", nomi[0])

    def test_dimensione_embedding_solo_per_il_modello_misurato(self):
        # Con --semantic-model diverso la cache occupa un altro spazio: la
        # dimensione del default sarebbe una cifra falsa.
        with mock.patch("config._gia_scaricato", return_value=False):
            default = dict(config._modelli_mancanti(
                Path("/tmp/e"), "small", "intfloat/multilingual-e5-large"))
            altro = dict(config._modelli_mancanti(
                Path("/tmp/e"), "small", "BAAI/bge-m3"))
        self.assertEqual(default["modello embedding (intfloat/multilingual-e5-large)"],
                         "~6.4 GB")
        # Il nome riportato e' quello configurato, non quello del default.
        self.assertEqual(altro["modello embedding (BAAI/bge-m3)"], "")

    def test_il_nome_del_modello_embedding_segue_la_configurazione(self):
        with mock.patch("config._gia_scaricato", return_value=False):
            nomi = [n for n, _ in config._modelli_mancanti(
                Path("/tmp/e"), "small", "BAAI/bge-m3")]
        self.assertIn("BAAI/bge-m3", nomi[0])

    def test_dimensione_whisper_misurata_e_caso_peggiore(self):
        # medium/large hanno una misura; una taglia standard senza misura
        # (turbo) prende il caso peggiore invece di saltare il controllo.
        from pathlib import Path

        with mock.patch("config._gia_scaricato", return_value=False):
            grandi = dict(config._modelli_mancanti(Path("/tmp/embedding"), "large"))
            medi = dict(config._modelli_mancanti(Path("/tmp/embedding"), "medium"))
            piccoli = dict(config._modelli_mancanti(Path("/tmp/embedding"), "small"))
            ignoti = dict(config._modelli_mancanti(Path("/tmp/embedding"), "turbo"))
        self.assertEqual(grandi["modello di trascrizione (whisper large)"], "~3.1 GB")
        self.assertEqual(medi["modello di trascrizione (whisper medium)"], "~1.5 GB")
        self.assertEqual(piccoli["modello di trascrizione (whisper small)"], "~490 MB")
        self.assertEqual(
            ignoti["modello di trascrizione (whisper turbo)"], config._DIMENSIONE_WHISPER_PEGGIOR_CASO
        )

    def test_il_messaggio_dice_che_non_e_un_blocco(self):
        import io
        import logging

        import config

        buf = io.StringIO()
        precedente = config.log.handlers[:]
        config.log.handlers = [logging.StreamHandler(buf)]
        try:
            config._annuncia_primo_avvio([("modello embedding", "~6.4 GB")])
        finally:
            config.log.handlers = precedente
        testo = buf.getvalue()
        self.assertIn("PRIMO AVVIO", testo)
        self.assertIn("NON", testo)
        self.assertIn("6.4 GB", testo)

    def test_il_messaggio_non_inventa_una_dimensione(self):
        import io
        import logging

        import config

        buf = io.StringIO()
        precedente = config.log.handlers[:]
        config.log.handlers = [logging.StreamHandler(buf)]
        try:
            config._annuncia_primo_avvio([("modello whisper large", "")])
        finally:
            config.log.handlers = precedente
        testo = buf.getvalue()
        self.assertIn("modello whisper large", testo)
        self.assertNotIn("()", testo)

    def test_nessun_modello_mancante_non_stampa(self):
        import io
        import logging

        import config

        buf = io.StringIO()
        precedente = config.log.handlers[:]
        config.log.handlers = [logging.StreamHandler(buf)]
        try:
            config._annuncia_primo_avvio([])
        finally:
            config.log.handlers = precedente
        self.assertEqual(buf.getvalue(), "")


class TestTettoPillow(unittest.TestCase):
    """Il tetto <11 deve valere dove il pacchetto viene INSTALLATO.

    finche' fastembed resta pinnato a 0.5.1, il resolver imporrebbe
    pillow<11 comunque: il pericolo e' che qualcuno, tempo dopo, allenti
    il pin di fastembed e si trovi un ambiente che si installa ma non
    parte. Il tetto dichiarato in config._REQUIRED_PACKAGES e' l'unico che
    il bootstrap usa davvero: requirements.txt da solo non basta.
    """

    def test_il_bootstrap_installa_pillow_con_tetto(self) -> None:
        from config import _REQUIRED_PACKAGES

        spec = _REQUIRED_PACKAGES["PIL"]
        self.assertIn("<11", spec, f"il tetto di pillow manca in _REQUIRED_PACKAGES: {spec}")
        self.assertIn(">=10", spec, f"il pavimento di pillow manca: {spec}")

    def test_il_tetto_e_dichiarato_anche_in_requirements(self) -> None:
        from hardware import project_root

        testo = (project_root() / "strumenti" / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("pillow>=10.0.0,<11", testo)

class TestPipTail(unittest.TestCase):
    """L'errore pip mostra la causa: prima restava solo un ❌ muto."""

    def _esegui(self, effetto: object) -> tuple[bool, str]:
        import io
        from contextlib import redirect_stdout

        if isinstance(effetto, BaseException):
            rattoppo: object = {"side_effect": effetto}
        else:
            rattoppo = {"return_value": mock.Mock(returncode=0)}
        with (
            mock.patch("subprocess.run", **rattoppo),  # type: ignore[arg-type]
            io.StringIO() as buf,
            redirect_stdout(buf),
        ):
            esito = config._try_pip_install("pacchetto-finto")
            uscita = buf.getvalue()
        return esito, uscita

    def test_successo_non_stampa_coda(self) -> None:
        esito, uscita = self._esegui(None)
        self.assertTrue(esito)
        self.assertNotIn("|", uscita)

    def test_fallimento_mostra_le_ultime_righe(self) -> None:
        import subprocess

        corpo = "\n".join(f"riga {i} di log" for i in range(30)).encode()
        errore = subprocess.CalledProcessError(1, ["pip"], output=corpo)
        esito, uscita = self._esegui(errore)
        self.assertFalse(esito)
        self.assertIn("riga 29 di log", uscita)
        self.assertNotIn("riga 0 di log", uscita, "solo la coda, non tutto il log")

    def test_fallimento_senza_output_resta_sobrio(self) -> None:
        import subprocess

        esito, uscita = self._esegui(subprocess.CalledProcessError(1, ["pip"], output=None))
        self.assertFalse(esito)
        self.assertNotIn("|", uscita)

    def test_timeout_mostra_il_parziale(self) -> None:
        import subprocess

        parziale = subprocess.TimeoutExpired(["pip"], 300, output=b"Download in corso...\nfermo qui")
        esito, uscita = self._esegui(parziale)
        self.assertFalse(esito)
        self.assertIn("fermo qui", uscita)


class TestVersioneProgramma(unittest.TestCase):
    """Ordine: VERSIONE.txt (ZIP) > git describe (clone) > sconosciuta."""

    def test_file_zip_vince_su_tutto(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "VERSIONE.txt").write_text("build-20261015-abc1234\n", encoding="utf-8")
            with (
                mock.patch.object(config, "BASE_DIR", Path(tmp)),
                mock.patch("config.subprocess.run", side_effect=AssertionError("non deve servire")),
            ):
                self.assertEqual(config.versione_programma(), "build-20261015-abc1234")

    def test_clone_usa_git(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            finto = mock.Mock(stdout="abc1234-dirty\n")
            with (
                mock.patch.object(config, "BASE_DIR", Path(tmp)),
                mock.patch("config.subprocess.run", return_value=finto) as run,
            ):
                self.assertEqual(config.versione_programma(), "abc1234-dirty")
            run.assert_called_once()

    def test_senza_fonti_sconosciuta(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(config, "BASE_DIR", Path(tmp)),
                mock.patch("config.subprocess.run") as run,
            ):
                self.assertEqual(config.versione_programma(), "sconosciuta")
            run.assert_not_called()


class TestSystemInstallTail(unittest.TestCase):
    """Anche l'auto-install di sistema mostra la causa, non solo un ❌."""

    def _argomenti(self) -> tuple[str, str, str]:
        """Pacchetti finti per la piattaforma CHE ESEGUE il test.

        La lista comandi dipende da sys.platform: con stringhe vuote su Linux
        non parte niente e i test di coda fallirebbero solo lì (successo qui).
        Il nome del programma non e' un argomento: `_try_system_install` non lo
        legge (lo nomina solo chi chiama), quindi non sta piu' nella tupla.
        """
        import sys

        if sys.platform == "win32":
            return ("Finto.Id", "", "")
        if sys.platform == "darwin":
            return ("", "", "finto-brew")
        return ("", "finto-apt", "")

    def _esegui(self) -> tuple[bool, str]:
        import io
        from contextlib import redirect_stdout

        with io.StringIO() as buf, redirect_stdout(buf):
            esito = config._try_system_install(*self._argomenti())
            uscita = buf.getvalue()
        return esito, uscita

    def test_successo_non_stampa_coda(self) -> None:
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)):
            esito, uscita = self._esegui()
        self.assertTrue(esito)
        self.assertNotIn("|", uscita)

    def test_fallimento_mostra_la_coda_di_winget(self) -> None:
        import subprocess

        corpo = b"linea 1\n0x80070422: servizio disabilitato dal criterio aziendale"
        with mock.patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["winget"], output=corpo),
        ):
            esito, uscita = self._esegui()
        self.assertFalse(esito)
        self.assertIn("criterio aziendale", uscita)

    def test_manager_assente_non_esplode(self) -> None:
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("winget")):
            esito, uscita = self._esegui()
        self.assertFalse(esito)
        self.assertNotIn("|", uscita)

    def test_su_linux_usa_apt(self) -> None:
        """La forma che falliva solo in CI: con comandi vuoti non parte niente
        e la coda resta vuota. Qui si simula Linux per inchiodarla ovunque."""
        import subprocess
        import sys

        corpo = b"linea apt di log"
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch(
                "subprocess.run",
                side_effect=subprocess.CalledProcessError(1, ["apt-get"], output=corpo),
            ),
        ):
            esito, uscita = self._esegui()
        self.assertFalse(esito)
        self.assertIn("linea apt di log", uscita)


class TestWingetFlags(unittest.TestCase):
    """I flag di winget devono combaciare con quelli di genera_video.bat."""

    def test_flag_allineati_al_bat(self) -> None:
        import subprocess
        import sys

        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)) as run,
            mock.patch("builtins.print"),
        ):
            config._try_system_install("Finto.Id", "", "")

        self.assertEqual(
            run.call_args.args[0],
            [
                "winget",
                "install",
                "--id",
                "Finto.Id",
                "-e",
                "--scope",
                "user",
                "--silent",
                "--accept-package-agreements",
                "--accept-source-agreements",
                "--disable-interactivity",
            ],
        )
        # La cattura resta: serve per mostrare la coda di diagnosi in caso
        # di errore, anche se ormai nessuna conferma puo' restare nascosta.
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.STDOUT)


class TestFlagNumericiCLI(unittest.TestCase):
    """I flag numerici vanno rifiutati subito, non dopo il bootstrap."""

    NON_VALIDI: ClassVar[dict[str, tuple[str, ...]]] = {
        "--ocr-workers": ("0", "-2", "abc"),
        "--dpi": ("0", "-2"),
        "--whisper-beam": ("0", "-2"),
        "--whisper-batch": ("-1",),  # 0 = sequenziale, resta valido
        "--transitions": ("-0.5", "-1"),
        "--semantic-window": ("0", "-2"),
        "--semantic-min-duration": ("-0.5",),
        "--semantic-min-z": ("-0.5",),
        "--semantic-temperature": ("-0.5",),
    }

    def test_valori_non_validi_rifiutati_con_exit_2(self) -> None:
        for flag, valori in self.NON_VALIDI.items():
            for valore in valori:
                with (
                    self.subTest(flag=flag, valore=valore),
                    contextlib.redirect_stderr(io.StringIO()) as err,
                    self.assertRaises(SystemExit) as ctx,
                ):
                    config.parse_args([flag, valore])
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn(flag, err.getvalue())

    def test_zeri_ammessi_ove_documentato(self) -> None:
        for flag, valore, atteso in (
            ("--whisper-batch", "0", 0),
            ("--transitions", "0", 0.0),
            ("--ocr-workers", "1", 1),
            ("--semantic-window", "0.5", 0.5),
        ):
            with self.subTest(flag=flag, valore=valore):
                args = config.parse_args([flag, valore])
                self.assertEqual(getattr(args, flag[2:].replace("-", "_")), atteso)


class TestInsiemiFormati(unittest.TestCase):
    """Un solo posto per gli insiemi di estensioni (config.py)."""

    def test_ricerca_libera_usa_config(self) -> None:
        import pipeline_inputs

        sorgente = Path(pipeline_inputs.__file__).read_text(encoding="utf-8")
        self.assertIn("AUDIO_SEARCH_SUFFIXES", sorgente)
        self.assertIn("PRESENTATION_ACCEPTED_SUFFIXES", sorgente)
        self.assertNotIn('".m4a"', sorgente)
        self.assertNotIn('".pptx"', sorgente)

    def test_conversione_sottoinsieme_ricerca(self) -> None:
        import ocr

        self.assertTrue(
            set(ocr.PRESENTATION_SUFFIXES) < set(config.PRESENTATION_ACCEPTED_SUFFIXES),
            "i formati da convertire devono restare dentro quelli accettati",
        )


class TestParitaPacchetti(unittest.TestCase):
    """Le tre liste pacchetti non devono divergere in silenzio.

    requirements.txt, bootstrap (_REQUIRED_PACKAGES) e aggiornamenti
    (_PACKAGES) descrivono gli STESSI pacchetti da tre punti di vista
    (pip -r, primo avvio, update-check): il caso av (dichiarato solo da
    faster-whisper, mai aggiornato da nessuno) nasce proprio qui.
    """

    # Voci di requirements.txt che NON stanno nel bootstrap, con motivo.
    # Chi aggiunge una voce qui deve scrivere il perche', non solo il nome.
    NON_BOOTSTRAP: ClassVar[dict[str, str]] = {
        "mypy": "dev, mai a runtime",
        "ruff": "dev, mai a runtime",
        "openvino": "provisioning di machine_setup, non bootstrap",
        "openvino-genai": "provisioning di machine_setup, non bootstrap",
    }

    @staticmethod
    def _requirements() -> set[str]:
        from packaging.requirements import Requirement

        radice = Path(config.__file__).resolve().parent.parent
        nomi: set[str] = set()
        for riga_grezza in (radice / "strumenti" / "requirements.txt").read_text(encoding="utf-8").splitlines():
            riga = riga_grezza.split("#", 1)[0].strip()
            if riga:
                nomi.add(Requirement(riga).name.lower())
        return nomi

    @staticmethod
    def _bootstrap() -> set[str]:
        nomi: set[str] = set()
        for req in config._REQUIRED_PACKAGES.values():
            nomi.add(re.split(r"[<>=!~\s]+", req, maxsplit=1)[0].lower())
        return nomi

    def test_bootstrap_copre_requirements(self) -> None:
        import sys

        ammessi = set(self.NON_BOOTSTRAP)
        if sys.version_info < (3, 13):
            # audioop-lts entra nel bootstrap solo dal 3.13 (sotto e' nella
            # libreria standard e pip lo rifiuterebbe): qui non deve risultare.
            ammessi.add("audioop-lts")
        mancanti = self._requirements() - self._bootstrap() - ammessi
        self.assertEqual(
            mancanti,
            set(),
            f"pacchetti usati ma mai installati al primo avvio: {sorted(mancanti)}",
        )

    def test_bootstrap_solo_da_requirements(self) -> None:
        """Chi aggiunge al bootstrap lo dichiara anche in requirements.txt
        (altrimenti crea_venv con pip -r non lo installa)."""
        fuori = self._bootstrap() - self._requirements()
        self.assertEqual(fuori, set(), f"bootstrap senza riga in requirements.txt: {sorted(fuori)}")

    def test_updates_copre_requirements(self) -> None:
        import updates

        # audioop-lts resta fuori di proposito: e' condizionale al 3.13+ e lo
        # gestisce solo il bootstrap (a chi aggiorna non serve cercarlo).
        self.assertEqual(
            set(updates._PACKAGES),
            self._requirements() - {"audioop-lts"},
        )


class TestRepoWhisperNonSystran(unittest.TestCase):
    """`turbo` non sta su Systran: il repo va risolto come fa faster-whisper.

    Il prefetch costruiva sempre `Systran/faster-whisper-<taglia>`: per `turbo`
    quel repo non esiste, e il risultato era un avviso di download fallito,
    il controllo dello spazio saltato e un prefetch inutile.
    """

    def test_taglia_standard_resta_systran(self):
        self.assertEqual(config.whisper_repo("base"), "Systran/faster-whisper-base")

    def test_turbo_ha_il_suo_repo(self):
        # Il valore esatto e' di faster-whisper (mappa upstream): qui interessa
        # che non sia il repo Systran inesistente.
        repo = config.whisper_repo("turbo")
        self.assertIsNotNone(repo)
        self.assertNotEqual(repo, "Systran/faster-whisper-turbo")
        self.assertIn("turbo", repo)

    def test_la_cache_del_turbo_usa_il_repo_giusto(self):
        with mock.patch("config._cache_hub_huggingface") as hub:
            hub.return_value = Path("/hub")
            d = config._cache_whisper_faster("turbo")
        # La cartella che il controllo dello spazio guarda dev'essere quella che
        # faster-whisper scrive davvero, non quella del repo Systran.
        self.assertIn("mobiuslabsgmbh", str(d))
        self.assertNotIn("Systran", str(d))

    def test_repo_esplicito_e_percorso_locale_restano_None(self):
        self.assertIsNone(config.whisper_repo("deepdml/faster-whisper-large-v3"))
        self.assertIsNone(config.whisper_repo(r"C:\modelli\mio"))
        self.assertIsNone(config.whisper_repo(""))


class TestOpenvinoModelComplete(unittest.TestCase):
    """Criterio unico di completezza dell'IR, condiviso da tutti i controlli."""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "ir"

    def _scrivi(self, *, config_json: bool = True, xml: bool = True, binario: bool = True) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if config_json:
            (self.dir / "config.json").write_text("{}", encoding="utf-8")
        if xml:
            (self.dir / "openvino_encoder_model.xml").write_bytes(b"<net/>")
        if binario:
            (self.dir / "openvino_encoder_model.bin").write_bytes(b"pesi")

    def test_modello_completo(self) -> None:
        self._scrivi()
        self.assertTrue(config.openvino_model_complete(self.dir))

    def test_cartella_vuota_non_e_completa(self) -> None:
        self.dir.mkdir()
        self.assertFalse(config.openvino_model_complete(self.dir))

    def test_senza_pesi_non_e_completa(self) -> None:
        self._scrivi(binario=False)
        self.assertFalse(config.openvino_model_complete(self.dir))

    def test_senza_config_non_e_completa(self) -> None:
        self._scrivi(config_json=False)
        self.assertFalse(config.openvino_model_complete(self.dir))

    def test_file_incompleto_non_e_completa(self) -> None:
        self._scrivi()
        (self.dir / "openvino_encoder_model.bin.incomplete").write_bytes(b"meta")
        self.assertFalse(config.openvino_model_complete(self.dir))

    def test_percorso_inesistente_o_none(self) -> None:
        self.assertFalse(config.openvino_model_complete(self.dir))
        self.assertFalse(config.openvino_model_complete(None))


class TestVerificaFfmpeg(unittest.TestCase):
    """Il binario si ricontrolla SEMPRE, anche se il package manager dice ok."""

    def test_gia_presente_non_installa(self) -> None:
        with (
            mock.patch("config._ffmpeg_disponibile", return_value=True),
            mock.patch("config._try_system_install") as installa,
        ):
            config._verifica_ffmpeg()
        installa.assert_not_called()

    def test_package_manager_mente_viene_detto(self) -> None:
        with (
            mock.patch("config._ffmpeg_disponibile", side_effect=[False, False]),
            mock.patch("config._try_system_install", return_value=True),
            mock.patch("config._aggiorna_path_da_registro") as aggiorna,
            mock.patch("config.log") as log,
            self.assertRaises(SystemExit) as uscita,
        ):
            config._verifica_ffmpeg()
        self.assertEqual(uscita.exception.code, 1)
        aggiorna.assert_called_once_with()
        messaggio = " ".join(str(a) for c in log.error.call_args_list for a in c.args)
        self.assertIn("package manager", messaggio)
        self.assertIn("ffmpeg -version", messaggio)

    def test_installazione_fallita_ma_binario_ora_c_è(self) -> None:
        # PATH aggiornato dal registro: il binario c'e' anche se il package
        # manager ha risposto male. Il controllo sul binario vince.
        with (
            mock.patch("config._ffmpeg_disponibile", side_effect=[False, True]),
            mock.patch("config._try_system_install", return_value=False),
            mock.patch("config._aggiorna_path_da_registro") as aggiorna,
        ):
            config._verifica_ffmpeg()
        aggiorna.assert_called_once_with()

    def test_aggiorna_path_da_registro_su_windows(self) -> None:
        """Rilegge il PATH utente: winget lo cambia ma il processo no."""
        finto = mock.MagicMock()
        finto.HKEY_CURRENT_USER = "HKCU"
        finto.HKEY_LOCAL_MACHINE = "HKLM"
        finto.QueryValueEx.side_effect = [
            (r"C:\Programmi\ffmpeg\bin", None),
            (r"C:\Windows\System32", None),
        ]
        with (
            mock.patch.dict(sys.modules, {"winreg": finto}),
            mock.patch.object(config.sys, "platform", "win32"),
            mock.patch.dict(os.environ, {"PATH": r"C:\vecchio"}),
        ):
            config._aggiorna_path_da_registro()
            percorso = os.environ["PATH"]
        self.assertIn(r"C:\Programmi\ffmpeg\bin", percorso)
        self.assertIn(r"C:\vecchio", percorso)

    def test_su_linux_non_tocca_nulla(self) -> None:
        with (
            mock.patch.object(config.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"PATH": "/vecchio"}),
        ):
            config._aggiorna_path_da_registro()
            self.assertEqual(os.environ["PATH"], "/vecchio")


class TestCudaRemedy(unittest.TestCase):
    """Il rimedio deve puntare all'interprete che esegue il programma."""

    def test_usa_l_interprete_attivo_e_il_bat(self) -> None:
        self.assertIn(sys.executable, config.CUDA_LIBS_REMEDY)
        self.assertIn("-m pip install --upgrade", config.CUDA_LIBS_REMEDY)
        self.assertIn("installa_cuda.bat", config.CUDA_LIBS_REMEDY)
        self.assertNotIn("py -m pip", config.CUDA_LIBS_REMEDY)
