#!/usr/bin/env python3
"""Verifica che i numeri delle doc (default delle tabelle, conteggi dei test)
corrispondano al codice.

Esegui con: python -m unittest test_docs -v

Perche' esiste: tre volte in un giorno un numero scritto in una tabella delle
doc e' rimasto indietro rispetto al codice.

  - docs/comandi.md: "i tre parametri di thread hanno lo stesso default,
    min(8, cpu_count())" quando il codice distingueva gia' whisper (senza
    tetto) da embed/video (min(12, core fisici)) e OCR (min(6, ...));
  - la stessa tabella: un flag documentato con un default diverso da quello
    del codice;
  - promemoria prima installazione.md: diceva che il programma "NON
    installa Python da solo",cioe' il contrario di quello che faceva.

Un default scritto a mano in un documento prima o poi mente. Qui non si
affida alla buona volonta': ogni volta che una tabella delle doc nomina un
flag, il valore documentato viene confrontato con argparse.

Anche i CONTEGGI invecchiano. Le doc scrivono quanti test esegue un comando:
un numero vero quando e' stato scritto, falso dopo il primo test aggiunto.
Percio' ogni riga `python -m unittest ...` delle doc viene caricata per
davvero e il numero dichiarato confrontato con quello misurato.

COSA NON CATTURA, e va detto chiaramente: i valori "semplici" delle tabelle.
Le frasi in prosa ("NON lo installa da solo", "sempre", "mai") non sono
verificabili da uno script: quelle le controlla chi scrive. E i valori
condizionali tipo "min(6, core fisici)" o "8 (4 sotto i 6 GB di RAM)" sono
saltati di proposito, perche' cambiano al variare della macchina e il loro
numero dipende dall'host: qui si confronta la FORMA, non il numero. Restano
fuori anche i conteggi che produce un altro strumento (le righe e i moduli di
mypy, le segnalazioni di ruff): per quelli il controllo e' il passo di CI che
esegue lo strumento, non questo file.
"""

from __future__ import annotations

import ast
import contextlib
import re
import unittest
from collections.abc import Generator
from pathlib import Path
from unittest import mock

import config
from hardware import project_root

# I .md che questo test verifica stanno in radice, i moduli in src/:
# `project_root()` trova la radice, `__file__.parent` darebbe src/ e i
# documenti risulterebbero inesistenti (il test passerebbe saltandoli).
RADICE = project_root()

# Documenti in cui un default può essere scritto a mano.
DOCUMENTI = [
    *sorted((RADICE / "docs").glob("*.md")),
    RADICE / "docs" / "README.md",
]

# Un valore "semplice": numero puro, o parola senza parentesi né virgole.
# Tutto il resto e' un'espressione o un valore condizionale: si salta.
_SEMPLICE = re.compile(r"^-?\d+(\.\d+)?$|^[A-Za-z][A-Za-z0-9_./+-]*$")

# Un comando di test in una doc: `python -m unittest ...`. Da qui si ricava
# quali test girano davvero, per non fidarsi del numero scritto a mano.
_COMANDO_TEST = re.compile(r"python(?:\.exe)?\s+-m\s+unittest\s+(?P<argomenti>[^\n#]+)")

# Un conteggio dichiarato: "424 test" o "147 unit test".
_NUMERO_TEST = re.compile(r"(?P<numero>\d+)\s+(?:unit\s+)?test\b")

# Un flag di riga di comando citato in una tabella. Le env var non cominciano
# con `--`, quindi non vengono estratte: non sono flag di argparse.
_FLAG_TABELLA = re.compile(r"--[A-Za-z][A-Za-z0-9-]*")


def _flags_argparse() -> set[str]:
    """Tutte le opzioni accettate dal parser, sinonimi `--no-*` compresi.

    `vars(parse_args([]))` non basta: `--no-auto-beam` ha dest `auto_beam` e
    `--no-snap-pauses` ha dest `snap_pauses`, quindi dai dest non si risalgono
    ai flag scritti. Qui si leggono le `option_strings` delle azioni del parser
    vero, che e' la fonte di verita' sia per i default sia per l'esistenza.
    """
    return {
        opzione
        for azione in config.build_parser()._actions
        for opzione in azione.option_strings
    }


def _righe_tabella(testo: str) -> Generator[tuple[int, list[str]], None, None]:
    """(riga, celle) per ogni riga di tabella markdown con almeno 2 celle."""
    for i, riga in enumerate(testo.splitlines(), 1):
        if not riga.lstrip().startswith("|"):
            continue
        celle = [c.strip() for c in riga.strip().strip("|").split("|")]
        if len(celle) >= 2:
            yield i, celle


def _conta_test(argomenti: str) -> int | None:
    """Quanti test esegue davvero il comando `python -m unittest <argomenti>`.

    Carica i moduli con lo stesso loader di unittest (nessun test viene
    eseguito). Un comando che NON si carica e' un errore: restituire None
    faceva saltare il controllo in silenzio proprio quando la documentazione
    citava un modulo rinominato.
    """
    def _verifica(suite: unittest.TestSuite) -> None:
        # `loadTestsFromName` NON solleva per un modulo inesistente: restituisce
        # un `_FailedTest` che `countTestCases()` conta come 1 test valido.
        # `_FailedTest` da `discover` e' ANNIDATO dentro un TestSuite di modulo:
        # un loop sul top-level non lo vedrebbe.
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                _verifica(test)
            elif type(test).__name__ == "_FailedTest":
                raise RuntimeError(f"modulo non caricabile: {test}")

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    if "discover" in argomenti:
        # Usa la cartella che il COMANDO dichiara (`-s src`), non la radice:
        # altrimenti questo controllo conterebbe i test che si vedono da un
        # posto diverso da quello documentato, e la doc passerebbe senza
        # essere vera.
        partenza = RADICE
        m_s = re.search(r"-s\s+(\S+)", argomenti)
        if m_s:
            partenza = Path(m_s.group(1).strip('"').strip("'"))
            if not partenza.is_absolute():
                partenza = RADICE / partenza
        m_p = re.search(r"-p\s+(\S+)", argomenti)
        pattern = m_p.group(1).strip('"').strip("'") if m_p else "test_*.py"
        try:
            suite.addTests(loader.discover(str(partenza), pattern=pattern, top_level_dir=str(partenza)))
        except Exception as e:
            raise RuntimeError(f"discover non carica i test: {e}") from e
        _verifica(suite)
        return suite.countTestCases()
    moduli = [a for a in argomenti.split() if a and not a.startswith("-")]
    if not moduli:
        raise RuntimeError("comando senza moduli da caricare")
    for nome in moduli:
        try:
            suite.addTests(loader.loadTestsFromName(nome))
        except Exception as e:
            raise RuntimeError(f"modulo {nome} non caricabile: {e}") from e
    _verifica(suite)
    return suite.countTestCases()


class TestDefaultDocumentati(unittest.TestCase):
    def _default_reali(self) -> dict[str, int | float | str | bool]:
        # Il .env della macchina e' gitignored e puo' cambiare i default presi
        # da os.environ: le tabelle documentano i default DEL CODICE, non le
        # preferenze locali di chi esegue i test. Confrontiamo quindi i
        # valori letterali dichiarati in config.py.
        default_da_env = {
            "DEFAULT_TRANSCRIBER": "auto",
            "DEFAULT_OPENVINO_DEVICE": "GPU",
            "DEFAULT_WHISPER_MODEL": "small",
            "DEFAULT_WHISPER_DEVICE": "cpu",
            "DEFAULT_WHISPER_COMPUTE_TYPE": "int8",
            "DEFAULT_OCR_LANG": "ita",
            # Tutti gli altri default derivati da .env che finiscono nella
            # tabella: senza neutralizzarli, un WHISPER_BEAM=5 nel .env (una
            # configurazione documentata e lecita) faceva fallire il test.
            "DEFAULT_WHISPER_BEAM": 1,
            "DEFAULT_AUTO_BEAM": True,
            "DEFAULT_MIN_SEGMENT_SECONDS": 8.0,
            "DEFAULT_MIN_ANCHOR_COVERAGE": 0.5,
            "DEFAULT_VIDEO_BUFFER_SEC": 3.0,
            "DEFAULT_TAIL_RECOVERY_RATIO": 1.5,
            "DEFAULT_RECOVERY_MAX_ZONE_SHARE": 0.5,
            # Anche questi leggono l'ambiente: un .env lecito li cambiava e
            # il test della documentazione falliva per la ragione sbagliata.
            "DEFAULT_SEMANTIC_WINDOW": 4.0,
            "DEFAULT_SEMANTIC_MIN_DURATION": 3.0,
            "DEFAULT_SEMANTIC_MIN_Z": 0.45,
            "DEFAULT_SEMANTIC_TEMPERATURE": 0.15,
            "DEFAULT_OCR_DPI": 300,
        }
        # I valori qui sopra non possono essere una copia che diverge: ogni
        # assegnamento letterale in config.py deve coincidere. Senza questo,
        # patchare il modulo con il valore atteso nasconderebbe un default
        # cambiato nel codice (es. ita -> eng) e il test resterebbe verde.
        albero = ast.parse(
            (Path(__file__).resolve().parent.parent / "src" / "config.py").read_text(
                encoding="utf-8"
            )
        )
        def nome_chiamata(nodo: ast.Call) -> str:
            funzione = nodo.func
            if isinstance(funzione, ast.Name):
                return funzione.id
            if isinstance(funzione, ast.Attribute):
                return funzione.attr
            return ""

        def fallback_env(nodo: ast.AST) -> object:
            """Estrae il default letterale DALL'INTERNO delle chiamate.

            In config.py i default non sono assegnamenti letterali ma
            `_env_float("X", 8.0)`, `os.environ.get("X", "1") == "1"` o
            wrapper come `max(0.0, _env_float(...))`: con `literal_eval` sul
            valore intero SOLLEVAVANO ValueError, veniva soppressa, e il test
            finiva per confrontare la documentazione con la PROPRIA copia
            hardcoded (auto-certificazione).
            """
            if isinstance(nodo, ast.Call):
                nome = nome_chiamata(nodo)
                if (nome.startswith("_env_") or nome == "get") and len(nodo.args) >= 2:
                    # `_env_device(nome, validi, default, normalizza)`: qui il
                    # default e' il TERZO argomento, non il secondo.
                    indice = 2 if nome == "_env_device" and len(nodo.args) >= 3 else 1
                    with contextlib.suppress(ValueError, TypeError):
                        return ast.literal_eval(nodo.args[indice])
                # Nei wrapper (`max`, `_normalizza_*`) si cerca la chiamata
                # interna, NON i costanti come il 0.0 di `max(0.0, ...)`.
                for arg in nodo.args:
                    if isinstance(arg, (ast.Call, ast.Compare)):
                        trovato = fallback_env(arg)
                        if trovato is not None:
                            return trovato
            if isinstance(nodo, ast.Compare) and len(nodo.ops) == 1:
                trovato = fallback_env(nodo.left)
                if trovato is not None and isinstance(nodo.ops[0], ast.Eq):
                    with contextlib.suppress(ValueError, TypeError):
                        return trovato == ast.literal_eval(nodo.comparators[0])
            return None

        letterali: dict[str, object] = {}
        for nodo in ast.walk(albero):
            if not isinstance(nodo, ast.Assign):
                continue
            for target in nodo.targets:
                if not isinstance(target, ast.Name) or target.id not in default_da_env:
                    continue
                with contextlib.suppress(ValueError, TypeError):
                    letterali[target.id] = ast.literal_eval(nodo.value)
                    continue
                letterali[target.id] = fallback_env(nodo.value)
        for nome, valore in default_da_env.items():
            if nome not in letterali:
                raise AssertionError(f"{nome}: nessun default estratto da config.py")
            if letterali[nome] != valore:
                raise AssertionError(
                    f"{nome}: config.py dichiara {letterali[nome]!r}, il test usa {valore!r}"
                )
        with contextlib.ExitStack() as stack:
            for nome, valore in default_da_env.items():
                stack.enter_context(mock.patch.object(config, nome, valore))
            args = config.parse_args([])
        default: dict[str, int | float | str | bool] = {}
        for nome, valore in vars(args).items():
            if isinstance(valore, (bool, int, float, str)):
                default["--" + nome.replace("_", "-")] = valore
        return default

    def test_ogni_flag_documentato_ha_un_default_vera(self) -> None:
        """Il cuore: nessuna tabella può documentare un default diverso."""
        reali = self._default_reali()
        problemi: list[str] = []
        controllati = 0

        for doc in DOCUMENTI:
            if not doc.exists():
                continue
            testo = doc.read_text(encoding="utf-8", errors="replace")
            for riga, celle in _righe_tabella(testo):
                flag = celle[0].strip("`").strip()
                if flag not in reali:
                    continue
                documentato = celle[1].strip().strip("`").strip()
                if not documentato or not _SEMPLICE.match(documentato):
                    continue  # espressione o condizionale: fuori portata qui
                controllati += 1
                atteso = reali[flag]
                if isinstance(atteso, bool) or (isinstance(documentato, str) and not documentato[0].isdigit()):
                    stessa = documentato == str(atteso)
                else:
                    try:
                        atteso_num: float = float(atteso) if isinstance(atteso, (int, float)) else 0.0
                        stessa = abs(float(documentato) - atteso_num) < 1e-9
                    except ValueError:
                        stessa = False
                if not stessa:
                    problemi.append(
                        f"{doc.name}:{riga}  {flag}  la doc dice '{documentato}', "
                        f"il codice fa '{atteso}'"
                    )

        if controllati == 0:
            self.fail("nessuna riga di tabella con un default semplice da confrontare")
        self.assertEqual(problemi, [], "\n".join(problemi))

    def test_i_documenti_esistono(self) -> None:
        # Se un file di doc sparisce, il confronto sopra lo ignorerebbe in
        # silenzio: un controllo che non guarda niente passa sempre.
        for doc in DOCUMENTI:
            with self.subTest(doc=doc.name):
                self.assertTrue(doc.exists(), f"{doc} non esiste piu'")

    def test_le_tabelle_usano_valori_sensati(self) -> None:
        """Sani: una cella che dice solo '~6.4 GB' o un trattino non e' un default."""
        reali = self._default_reali()
        for doc in DOCUMENTI:
            if not doc.exists():
                continue
            testo = doc.read_text(encoding="utf-8", errors="replace")
            for riga, celle in _righe_tabella(testo):
                flag = celle[0].strip("`").strip()
                if flag not in reali:
                    continue
                valore = celle[1].strip().strip("`").strip()
                with self.subTest(doc=doc.name, riga=riga, flag=flag):
                    self.assertNotIn(valore, ("~", "-", "n/d", "?"), f"{flag}: default non dichiarato")


class TestConteggiDocumentati(unittest.TestCase):
    """Il numero di test scritto in una doc deve essere quello vero.

    Il comando e' la fonte di verita' (come argparse per i default): qui si
    carica davvero la suite nominata e si confronta il conteggio dichiarato.
    """

    def test_i_conteggi_dichiarati_sono_quelli_veri(self) -> None:
        problemi: list[str] = []
        controllati = 0

        for doc in DOCUMENTI:
            if not doc.exists():
                continue
            righe = doc.read_text(encoding="utf-8", errors="replace").splitlines()
            for indice, riga in enumerate(righe):
                comando = _COMANDO_TEST.search(riga)
                if not comando:
                    continue
                try:
                    atteso = _conta_test(comando.group("argomenti").strip())
                except RuntimeError as e:
                    problemi.append(f"{doc.name}:{indice + 1}  {e}")
                    continue
                # Il numero sta dopo il comando o, come nelle doc, nella riga
                # di commento subito sopra.
                candidati = [riga]
                if indice > 0 and righe[indice - 1].lstrip().startswith("#"):
                    candidati.append(righe[indice - 1])
                documentato = None
                for candidato in candidati:
                    trovato = _NUMERO_TEST.search(candidato)
                    if trovato:
                        documentato = int(trovato.group("numero"))
                        break
                if documentato is None:
                    continue
                controllati += 1
                if documentato != atteso:
                    problemi.append(
                        f"{doc.name}:{indice + 1}  la doc dice '{documentato} test', il comando ne esegue {atteso}"
                    )

        if controllati == 0:
            self.fail("nessun conteggio di test dichiarato nelle doc")
        self.assertEqual(problemi, [], "\n".join(problemi))


class TestComandiRuffDocumentati(unittest.TestCase):
    """I comandi di lint copiati dalla doc devono girare davvero.

    La config di ruff sta in strumenti/: senza `--config` il comando parte con
    i default (righe da 88, nessun per-file-ignore) e diventa rosso su tutto
    il progetto. E' successo davvero spostando il file: la doc diceva ancora
    `python -m ruff check .`, e chi la copiava trovava centinaia di errori
    finti su codice verificato.
    """

    COMANDO = re.compile(r"ruff\s+check")
    CONFIG = "--config strumenti/ruff.toml"

    def test_ogni_comando_ruff_passa_la_config(self) -> None:
        problemi: list[str] = []
        controllati = 0
        for doc in DOCUMENTI:
            if not doc.exists():
                continue
            for numero, riga in enumerate(doc.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if not self.COMANDO.search(riga):
                    continue
                controllati += 1
                if self.CONFIG not in riga:
                    problemi.append(f"{doc.name}:{numero}  manca {self.CONFIG}: {riga.strip()}")
        if controllati == 0:
            self.fail("nessun comando di ruff nelle doc: il test non sta guardando niente")
        self.assertEqual(problemi, [], "\n".join(problemi))


class TestProseNonVerificabile(unittest.TestCase):
    """Qui si verifica la parte controllabile: le opzioni chiave nelle doc.

    Le frasi in prosa restano a controllo umano, ma l'elenco delle opzioni
    essenziali no: se `--pdf` o `--dry-run` spariscono dalle doc, chi legge
    non sa piu' usare il programma e nessun confronto di default se ne accorge
    (una riga di tabella mancante viene semplicemente saltata).
    """

    # Opzioni senza le quali il comando d'uso non e' completo. La fonte di
    # verita' resta argparse: prima di pretendere che siano documentate si
    # controlla che esistano davvero.
    FLAGS_CHIAVE = ("--pdf", "--audio", "--output", "--dry-run", "--no-cache", "--debug")

    def test_le_opzioni_chiave_sono_documentate(self) -> None:
        reali = {"--" + nome.replace("_", "-") for nome in vars(config.parse_args([]))}
        sparite = [flag for flag in self.FLAGS_CHIAVE if flag not in reali]
        self.assertEqual(sparite, [], "opzioni chiave sparite da argparse")

        testi = [
            doc.read_text(encoding="utf-8", errors="replace")
            for doc in DOCUMENTI
            if doc.exists()
        ]
        non_documentate = [
            flag for flag in self.FLAGS_CHIAVE if not any(flag in testo for testo in testi)
        ]
        self.assertEqual(non_documentate, [], "opzioni chiave non citate in nessuna doc")


class TestFlagDocumentatiEsistono(unittest.TestCase):
    """Il controllo sui default saltava i flag inesistenti: qui si fa il contrario.

    `TestDefaultDocumentati` scarta una riga di tabella se il flag non e' in
    argparse, quindi una opzione inventata (o rimossa e rimasta nelle doc)
    passava inosservata. Questo test inverte il controllo: ogni `--flag` che
    compare in una tabella deve esistere davvero nel parser.

    Le eccezioni sono esplicite e numerate: env var (non iniziano con `--`),
    flag dei `.bat`, opzioni di script terzi citate nelle doc e un flag rimosso
    di proposito, ancora documentato come storico.
    """

    NON_ARGPARSE = frozenset(
        {
            "--help",  # aggiunto da argparse
            "--semantic-min-sim",  # rimosso: la tabella lo cita come storico
            "--check-updates",  # genera_video.bat
            "--no-check-updates",  # genera_video.bat
            "--no-pause",  # genera_video.bat
            "--modelli",  # pulisci.bat
            "--lezioni",  # pulisci.bat
            "--forza",  # pulisci.bat (salta la conferma)
            "--ricrea",  # crea_venv.bat
            "--id",  # winget install (troubleshooting)
            "--upgrade",  # pip install (troubleshooting)
            "--fix",  # ruff check --fix (struttura)
            "--quality",  # archify (diagrammi)
            "--json",  # archify (diagrammi)
            "--platform",  # mypy (PIANO_OTTIMIZZAZIONI)
            "--aggiorna",  # prova_materiale_reale.py (verifica)
            "--scrivi",  # riga_baseline.py (verifica)
            "--confronta",  # riga_baseline.py (verifica)
        }
    )

    def test_ogni_flag_in_tabella_esiste_nel_parser(self) -> None:
        reali = _flags_argparse()
        problemi: list[str] = []
        controllati = 0

        for doc in DOCUMENTI:
            if not doc.exists():
                continue
            testo = doc.read_text(encoding="utf-8", errors="replace")
            for riga, celle in _righe_tabella(testo):
                for cella in celle:
                    for flag in _FLAG_TABELLA.findall(cella):
                        controllati += 1
                        if flag in reali or flag in self.NON_ARGPARSE:
                            continue
                        problemi.append(f"{doc.name}:{riga}  flag documentato ma inesistente: {flag}")

        if controllati == 0:
            self.fail("nessun flag di riga di comando trovato nelle tabelle")
        self.assertEqual(problemi, [], "\n".join(problemi))


class TestTuttiIFlagInComandi(unittest.TestCase):
    """Ogni opzione del parser deve comparire nella tabella di docs/comandi.md.

    `TestFlagDocumentatiEsistono` guarda nella direzione opposta (un flag
    documentato deve esistere nel parser): questo impedisce che una nuova
    opzione resti fuori dalla guida finche' nessuno la nota.
    """

    def test_ogni_flag_del_parser_e_in_comandi_md(self) -> None:
        comandi = RADICE / "docs" / "comandi.md"
        testo = comandi.read_text(encoding="utf-8", errors="replace")
        documentati = {
            flag
            for _riga, celle in _righe_tabella(testo)
            if celle
            for flag in _FLAG_TABELLA.findall(celle[0])
        }
        mancanti = sorted(_flags_argparse() - documentati - {"-h", "--help"})
        self.assertEqual(
            mancanti,
            [],
            "flag del parser non documentati in docs/comandi.md: " + ", ".join(mancanti),
        )


class TestEtichetteRiepilogoPromemoria(unittest.TestCase):
    """Le etichette che il promemoria dice di cercare devono essere stampate.

    Una checklist con etichette inventate e' peggio di nessuna checklist: chi
    legge cerca una riga che il programma non scrive e conclude che la run e'
    andata storto. Qui si leggono le voci della checklist del paragrafo 5 e si
    cerca ciascuna etichetta nel sorgente del riepilogo.
    """

    def test_etichette_citate_sono_quelle_del_riepilogo(self) -> None:
        promemoria = RADICE / "docs" / "promemoria-prima-installazione.md"
        testo = promemoria.read_text(encoding="utf-8")
        pezzi = testo.split("## 5. Come capire se è andato bene", 1)
        if len(pezzi) < 2:
            self.fail("il promemoria non ha piu' il paragrafo 5")
        corpo = pezzi[1].split("\n## ", 1)[0]

        # Solo le voci della checklist: nel resto del paragrafo i backtick
        # citano messaggi di errore di altre fasi, non etichette del riepilogo.
        etichette = [
            etichetta
            for riga in corpo.splitlines()
            if riga.lstrip().startswith("- ")
            for etichetta in re.findall(r"`([^`]+)`", riga)
        ]
        self.assertTrue(etichette, "nessuna etichetta citata nella checklist del promemoria")

        sorgente_modulo = (RADICE / "src" / "pipeline_riepilogo.py").read_text(encoding="utf-8")
        inizio = sorgente_modulo.index("def _log_plain_summary(")
        sorgente_riepilogo = sorgente_modulo[inizio:]

        mancanti = [etichetta for etichetta in etichette if etichetta not in sorgente_riepilogo]
        self.assertEqual(
            mancanti,
            [],
            "etichette citate nel promemoria ma non scritte dal riepilogo: " + ", ".join(mancanti),
        )


class TestCacheLezioniDocumentata(unittest.TestCase):
    """La doc non deve promettere lo svuotamento delle cache delle lezioni.

    `pulisci.bat` svuota la cache del progetto, ma in `lezioni/NOME/.cache`
    toglie solo verify_frames, *.tmp (anche ppt_pdf) e *.tmp.mp4: il resto
    (trascrizioni, JSON) resta. La frase vecchia diceva "fa lo stesso" e
    prometteva piu' di quello che il launcher fa davvero.
    """

    def test_non_promette_lo_svuotamento_delle_cache_lezioni(self) -> None:
        testo = (RADICE / "docs" / "struttura.md").read_text(encoding="utf-8")
        self.assertNotIn("fa lo stesso per le cache di ogni lezione", testo)
        self.assertIn("Nelle cache delle lezioni", testo)
        self.assertIn("verify_frames", testo)


class TestProdottiPulisciDocumentati(unittest.TestCase):
    """Ogni prodotto che pulisci.bat cancella deve risultare nelle doc.

    La lista chiusa del `for %%F in (...)` e' la verita': se un prodotto nuovo
    entra li' e sparisce da docs/struttura.md, chi legge non sa cosa perde.
    I nomi storici restano nel launcher per le cartelle aggiornate ma non sono
    piu' prodotti della run: per loro l'esenzione e' esplicita.
    """

    STORICI = frozenset({"riepilogo.md", "transcript_raw.txt", "temp_vosk_audio.wav"})

    def test_ogni_prodotto_cancellato_e_documentato(self) -> None:
        testo = (RADICE / "strumenti" / "pulisci.bat").read_text(encoding="utf-8")
        righe = [
            r for r in testo.splitlines() if r.lstrip().startswith("for %%F in (")
        ]
        self.assertEqual(len(righe), 1, "lista chiusa dei prodotti non trovata")
        prodotti = re.findall(r'"([^"]+)"', righe[0])
        self.assertTrue(prodotti, "nessun prodotto nella lista di pulisci.bat")
        struttura = (RADICE / "docs" / "struttura.md").read_text(encoding="utf-8")
        mancanti = [
            p for p in prodotti if p not in self.STORICI and p not in struttura
        ]
        self.assertEqual(
            mancanti,
            [],
            "prodotti cancellati ma assenti da docs/struttura.md: " + ", ".join(mancanti),
        )


if __name__ == "__main__":
    unittest.main()
