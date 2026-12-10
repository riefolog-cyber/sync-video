#!/usr/bin/env python3
"""Codice che sembra morto ma non lo e': qui viene protetto.

In questo progetto ci sono funzioni che `main.py` non chiama mai. Non e'
un errore di pulizia: sono le implementazioni di RIFERIMENTO, usate dai
test per dimostrare che le versioni veloci che le hanno sostituite danno
lo stesso risultato.

Il pericolo e' il contrario di quello che sembra: cancellarle lascia
tutti i test VERDI (l'implementazione nuova resta testata) e pero'
togli l'unico confronto che poteva accorgersi di una regressione
nell'ottimizzazione. Un codice morto che, se rimosso, rompe la rete di
sicurezza.

`test_codice_morto.py` elenca questi nomi; se uno sparisce o
perde la spiegazione, questo test fallisce.

Nello stesso spirito c'e' l'altro capo del problema (`TestImportCheMorira`):
non il codice che sembra morto ed e' vivo, ma il codice che sembra vivo ed
ha gia' una data di scadenza — gli import di API deprecate o rimosse. E c'e'
un terzo capo (`TestParametriCheNessunoLegge`): il parametro che il corpo non
legge mai, invisibile a ruff (non e' un import) e a mypy (il tipo e' giusto).

Esegui con: python -m unittest test_codice_morto -v
"""

from __future__ import annotations

import ast
import re
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

import semantic_sync
import timeline
import transcription
import video

SRC = Path(__file__).resolve().parent

# nome -> (modulo, perche' resta, nome del test che lo usa come riferimento)
ORACOLI: dict[str, tuple[object, str, str]] = {
    "image_similarity": (
        video,
        "riferimento per il confronto vettoriale accelerato (79s -> 1.4s)",
        "test_video.py",
    ),
    "extract_timeline_from_transcript": (
        timeline,
        "riferimento per l'estrazione timeline a finestra, superata dalle ancore dichiarate",
        "test_sync.py",
    ),
    "reset_embed_cache": (
        semantic_sync,
        "gancio per i test: svuota il memo embedding fra un caso e l'altro",
        "test_sync.py",
    ),
    "reset_audio_compat_cache": (
        video,
        "gancio per i test: svuota la cache dei WAV di ripiego fra un caso e l'altro",
        "test_video.py",
    ),
    "reset_zone_models": (
        transcription,
        "gancio per i test: dimentica i modelli delle zone, che altrimenti una zona eredita dall'altra",
        "test_transcription.py",
    ),
}

# frase che deve restare nel docstring: e' la spiegazione, e deve viaggiare
# con il codice invece di stare in un messaggio di commit che nessuno legge
MARCA = "NON CHIAMARE DA `main.py`"
MARCA_TEST = "usato dai test"

# Hook che PYTHON invoca da se': `__getattr__` (PEP 562) viene chiamato quando
# si accede a `video.AudioFileClip` o `semantic_sync.TextEmbedding`, non da un
# `nome(...)` scritto da qualcuno. Cercarli fra le funzioni "che nessuno nomina"
# segnalerebbe codice vivo come morto: e' l'unico caso in cui la premessa del
# controllo ("nessuno lo chiama") e' falsa per costruzione.
PROTOCOLLO_PYTHON = frozenset(
    {"__getattr__", "__setattr__", "__delattr__", "__dir__", "__init_subclass__"}
)


def _e_hook_di_protocollo(nome: str) -> bool:
    """True se il nome e' un hook che Python invoca da se' (non codice morto)."""
    return nome in PROTOCOLLO_PYTHON


# Moduli il cui import funziona ancora ma e' destinato a sparire, o gia'
# sparito: `fitz` e' l'alias storico di PyMuPDF (deprecato, rimozione
# annunciata), gli altri sono usciti dalla standard library (3.12) o sono
# deprecati in attesa (3.13+).
IMPORT_VIETATI = frozenset({"fitz", "distutils", "imp", "pkg_resources"})


def _import_vietati() -> tuple[list[tuple[str, str]], int]:
    """([(posizione, modulo)], file esaminati) per ogni import di API morte."""
    trovati: list[tuple[str, str]] = []
    esaminati = 0
    for path in sorted(SRC.glob("*.py")) + sorted((SRC / "scripts").glob("*.py")):
        esaminati += 1
        albero = _albero(path)
        for nodo in ast.walk(albero):
            nomi: list[str] = []
            riga = 0
            if isinstance(nodo, ast.Import):
                nomi = [alias.name for alias in nodo.names]
                riga = nodo.lineno
            elif isinstance(nodo, ast.ImportFrom) and nodo.module and nodo.level == 0:
                nomi = [nodo.module]
                riga = nodo.lineno
            for nome in nomi:
                if nome.split(".")[0] in IMPORT_VIETATI:
                    trovati.append((f"{path.name}:{riga}", nome))
    return trovati, esaminati


def _funzioni_marcate() -> set[str]:
    """Nomi delle funzioni il cui docstring porta una delle due marche."""
    trovati: set[str] = set()
    for path in sorted(SRC.glob("*.py")) + sorted((SRC / "scripts").glob("*.py")):
        if path.name.startswith("test_"):
            continue
        albero = _albero(path)
        for nodo in ast.walk(albero):
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            doc = ast.get_docstring(nodo) or ""
            if MARCA in doc or MARCA_TEST in doc:
                trovati.add(nodo.name)
    return trovati

def _chiamate_da_main() -> set[str]:
    """Nomi chiamati dal file d'ingresso, esclusi i suoi import."""
    albero = _albero(SRC / "main.py")
    chiamati: set[str] = set()
    for nodo in ast.walk(albero):
        if not isinstance(nodo, ast.Call):
            continue
        func = nodo.func
        chiamati.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return chiamati


def _citati_dai_test(nome: str) -> list[str]:
    """File di test che chiamano davvero il nome.

    Conta sia `nome(...)` sia `modulo.nome(...)`: gli oracoli si chiamano
    in tutti e due i modi e il primo controllo ne ignorava meta'.
    """
    trovati: list[str] = []
    for path in sorted(SRC.glob("test_*.py")):
        albero = _albero(path)
        for nodo in ast.walk(albero):
            if not isinstance(nodo, ast.Call):
                continue
            func = nodo.func
            chiamato = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if chiamato == nome:
                trovati.append(path.name)
                break
    return trovati


def _sorgenti() -> list[Path]:
    return sorted(SRC.glob("*.py")) + sorted((SRC / "scripts").glob("*.py"))


_ALBERI: dict[Path, ast.Module] = {}


def _albero(path: Path) -> ast.Module:
    """AST del file, analizzato una volta sola se e' un sorgente del progetto.

    Ogni rilevatore rileggeva gli stessi ~200 file (funzioni, classi, metodi,
    globali, import vietati): il modulo di test passava da 5 s a 10 s solo per
    questo. I file NON del progetto (quelli finti dei test, che vengono
    riscritti) si rileggono ogni volta: un AST memorizzato restituirebbe il
    contenuto vecchio e un test passerebbe per il motivo sbagliato.
    """
    risolto = path.resolve()
    del_progetto = risolto == SRC.resolve() or SRC.resolve() in risolto.parents
    if del_progetto and risolto in _ALBERI:
        return _ALBERI[risolto]
    albero = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    if del_progetto:
        _ALBERI[risolto] = albero
    return albero


_CACHE_CITATI: set[str] | None = None
_CACHE_LETTI: set[str] | None = None


def _nomi_citati(extra: Sequence[Path] = ()) -> set[str]:
    """Ogni nome che compare nei sorgenti, come identificatore o come stringa.

    Le stringhe contano: `mock.patch("main.funzione")` e le liste di nomi dei
    test nominano una funzione senza toccarne l'AST. I commenti no (non sono
    Costanti): una funzione citata solo in un commento resta orfana, ed e' il
    caso da vedere.

    ``extra``: sorgenti in piu' da guardare (i test se ne servono per provare
    che i rilevatori funzionino davvero, su un file finto). Con ``extra`` vuoto
    il risultato si ricorda: i sorgenti non cambiano durante una run di test e
    ogni rilevatore li richiede.
    """
    global _CACHE_CITATI
    if not extra and _CACHE_CITATI is not None:
        return _CACHE_CITATI
    citati: set[str] = set()
    for path in list(_sorgenti()) + list(extra):
        albero = _albero(path)
        for nodo in ast.walk(albero):
            if isinstance(nodo, ast.Name):
                citati.add(nodo.id)
            elif isinstance(nodo, ast.Attribute):
                citati.add(nodo.attr)
            elif isinstance(nodo, ast.ImportFrom):
                for alias in nodo.names:
                    # `from m import f as _f`: importarla e' gia' un uso di f,
                    # anche se poi la si chiama col nome locale.
                    citati.add(alias.name.split(".")[-1])
                    citati.add(alias.asname or alias.name.split(".")[-1])
            elif isinstance(nodo, ast.Import):
                for alias in nodo.names:
                    citati.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
                citati.update(parola for parola in re.split(r"\W+", nodo.value) if parola)
    if not extra:
        _CACHE_CITATI = citati
    return citati


def _funzioni_orfane() -> list[tuple[str, int, str]]:
    """Funzioni di produzione che nessun sorgente nomina.

    Gli hook di protocollo (`__getattr__`, ...) restano fuori: li invoca Python.
    """
    citati = _nomi_citati()
    orfane: list[tuple[str, int, str]] = []
    for path in _sorgenti():
        if path.name.startswith("test_"):
            continue
        albero = _albero(path)
        for nodo in albero.body:
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if nodo.name in citati or _e_hook_di_protocollo(nodo.name):
                continue
            orfane.append((path.name, nodo.lineno, nodo.name))
    return orfane


# Globali ammessi a restare scritti-e-mai-letti: nome -> perche'. Vuoto oggi;
# un'eccezione va motivata qui, non in un commento sparso nel modulo.
GLOBALI_ESENTI: dict[str, str] = {}


def _percorsi_da_esaminare(percorsi: Sequence[Path] | None) -> list[Path]:
    """I file da controllare: quelli di produzione, o quelli passati dai test."""
    if percorsi is not None:
        return list(percorsi)
    return [p for p in _sorgenti() if not p.name.startswith("test_")]


def _letture(extra: Sequence[Path] = ()) -> set[str]:
    """Nomi LETTI davvero: `X`, `modulo.X` e `X += 1`.

    Un `global X` non e' una lettura. E' il buco che nascondeva
    `semantic_sync._TEXT_EMBEDDING`: scritto una volta, mai usato, invisibile a
    ruff (una globale assegnata non e' un import inutilizzato) e a mypy.
    """
    global _CACHE_LETTI
    if not extra and _CACHE_LETTI is not None:
        return _CACHE_LETTI
    letti: set[str] = set()
    for path in list(_sorgenti()) + list(extra):
        albero = _albero(path)
        for nodo in ast.walk(albero):
            if isinstance(nodo, ast.Name) and isinstance(nodo.ctx, ast.Load):
                letti.add(nodo.id)
            elif isinstance(nodo, ast.Attribute) and isinstance(nodo.ctx, ast.Load):
                letti.add(nodo.attr)
            elif isinstance(nodo, ast.AugAssign) and isinstance(nodo.target, ast.Name):
                letti.add(nodo.target.id)
    if not extra:
        _CACHE_LETTI = letti
    return letti


def _nome_assegnato(nodo: ast.stmt) -> str | None:
    """Il nome legato da `X = ...` / `X: T = ...`, o None."""
    if isinstance(nodo, ast.AnnAssign) and isinstance(nodo.target, ast.Name):
        return nodo.target.id
    if isinstance(nodo, ast.Assign) and len(nodo.targets) == 1:
        target = nodo.targets[0]
        if isinstance(target, ast.Name):
            return target.id
    return None


def _globali_morti(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Globali di modulo assegnati e mai letti (esclusi i dunder)."""
    da_esaminare = _percorsi_da_esaminare(percorsi)
    letti = _letture(list(percorsi) if percorsi is not None else ())
    morti: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        albero = _albero(path)
        for nodo in albero.body:
            nome = _nome_assegnato(nodo)
            if nome is None or nome.startswith("__"):
                continue
            if nome in letti or nome in GLOBALI_ESENTI:
                continue
            morti.append((path.name, nodo.lineno, nome))
    return morti


def _classi_morte(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Classi di produzione che nessun sorgente nomina (marca esclusa)."""
    da_esaminare = _percorsi_da_esaminare(percorsi)
    citati = _nomi_citati(list(percorsi) if percorsi is not None else ())
    morte: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        albero = _albero(path)
        for nodo in albero.body:
            if not isinstance(nodo, ast.ClassDef) or nodo.name in citati:
                continue
            doc = ast.get_docstring(nodo) or ""
            if MARCA in doc or MARCA_TEST in doc:
                continue
            morte.append((path.name, nodo.lineno, nodo.name))
    return morte


def _metodi_morti(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Metodi che nessuno nomina, esclusi dunder (protocollo) e `test_*`.

    Un metodo si nomina anche da una stringa (`patch.object(x, "metodo")`) o
    come attributo (`x.metodo()`): `_nomi_citati` guarda tutte e due.
    """
    da_esaminare = _percorsi_da_esaminare(percorsi)
    citati = _nomi_citati(list(percorsi) if percorsi is not None else ())
    morti: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        albero = _albero(path)
        for classe in albero.body:
            if not isinstance(classe, ast.ClassDef):
                continue
            for nodo in classe.body:
                if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                if nodo.name.startswith("__") or nodo.name.startswith("test_"):
                    continue
                if nodo.name in citati:
                    continue
                morti.append((path.name, nodo.lineno, f"{classe.name}.{nodo.name}"))
    return morti


def _corpo_stub(corpo: Sequence[ast.stmt]) -> bool:
    """True se il corpo e' solo docstring / ``...`` / `pass` / `raise NotImplementedError`.

    E' la forma di un ``Protocol`` o di un metodo astratto: la firma esiste per
    essere implementata altrove, quindi i suoi parametri non li legge nessuno
    PER COSTRUZIONE. Cercarli fra i "parametri mai letti" sarebbe un falso
    positivo garantito (`embedder.Embedder.embed` e' esattamente questo).
    """
    for stmt in corpo:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Raise):
            sollevata = stmt.exc
            nome = sollevata.func if isinstance(sollevata, ast.Call) else sollevata
            if isinstance(nome, ast.Name) and nome.id == "NotImplementedError":
                continue
        return False
    return True


# Parametri ammessi a restare scritti-e-mai-letti: nome -> perche'. Vuoto oggi.
# I cinque storici (`_name`, `_rec`, `_radice`, `_accelerato`, `_total_duration`)
# sono stati TOLTI, non registrati: una firma che chiede un valore che il corpo
# butta via fa credere al chiamante (e a chi legge) che serva.
PARAMETRI_ESENTI: dict[str, str] = {}


def _parametri_morti(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Parametri che il corpo della funzione non legge mai.

    Ruff non ha questa regola fra quelle attive (ARG) e mypy nemmeno: un
    parametro in piu' e' invisibile a tutti e due, e a differenza di
    un'importazione inutilizzata non ha nessun altro rilevatore. Il costo non
    e' cosmesi: il chiamante passa un valore per niente e chi legge crede che
    quel valore decida qualcosa.

    Restano fuori: `self`/`cls`, i dunder (la firma la impone il protocollo
    Python) e gli stub (vedi ``_corpo_stub``).
    """
    da_esaminare = _percorsi_da_esaminare(percorsi)
    morti: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        albero = _albero(path)
        for nodo in ast.walk(albero):
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if nodo.name.startswith("__") and nodo.name.endswith("__"):
                continue
            if _corpo_stub(nodo.body):
                continue
            letti = {
                nome.id
                for nome in ast.walk(nodo)
                if isinstance(nome, ast.Name) and isinstance(nome.ctx, ast.Load)
            }
            argomenti = nodo.args
            tutti = [*argomenti.posonlyargs, *argomenti.args, *argomenti.kwonlyargs]
            if argomenti.vararg is not None:
                tutti.append(argomenti.vararg)
            if argomenti.kwarg is not None:
                tutti.append(argomenti.kwarg)
            for argomento in tutti:
                if argomento.arg in {"self", "cls"} or argomento.arg in letti:
                    continue
                if argomento.arg in PARAMETRI_ESENTI:
                    continue
                morti.append((path.name, argomento.lineno, f"{nodo.name}({argomento.arg})"))
    return morti


class TestNessunaFunzioneOrfana(unittest.TestCase):
    """Una funzione che nessuno nomina e' codice morto, e va tolta.

    E' cosi' che e' saltata fuori `main._load_sync_report`: lo shim di
    `pipeline_cache.load_sync_report` rimasto in piedi quando i chiamanti
    erano gia' passati al modulo vero. Ruff e mypy non lo vedono (una funzione
    definita non e' un import inutilizzato) e nessun test lo nominava, quindi
    sarebbe restato a far credere che il report si leggesse da main.
    """

    def test_nessuna_funzione_di_produzione_e_orfana(self) -> None:
        orfane = _funzioni_orfane()
        dettaglio = ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in orfane)
        self.assertEqual(
            orfane,
            [],
            f"funzioni che nessuno chiama, importa o nomina: {dettaglio}. "
            f"Se servono davvero, porta '{MARCA_TEST}' nel docstring e "
            f"registrale in ORACOLI; altrimenti si tolgono.",
        )

    def test_la_scansione_guarda_i_sorgenti(self) -> None:
        """Senza questa rete un glob sbagliato renderebbe il test verde a vuoto."""
        file_esaminati = [p for p in _sorgenti() if not p.name.startswith("test_")]
        self.assertGreater(len(file_esaminati), 30)
        self.assertIn("main.py", [p.name for p in file_esaminati])

    def test_l_esenzione_degli_hook_e_stretta(self) -> None:
        """L'esenzione per gli hook di protocollo non e' una scappatoia.

        `__getattr__` lo invoca Python (PEP 562): segnalarlo come "funzione che
        nessuno chiama" sarebbe un falso positivo per costruzione. Qualunque
        altro nome resta sorvegliato.
        """
        self.assertTrue(_e_hook_di_protocollo("__getattr__"))
        self.assertFalse(_e_hook_di_protocollo("durata_audio"))
        self.assertFalse(_e_hook_di_protocollo("__getattrx__"))
        self.assertEqual(len(PROTOCOLLO_PYTHON), 5)


class TestAltroCodiceMorto(unittest.TestCase):
    """Il rilevatore guardava solo le FUNZIONI di modulo. Mancava il resto.

    E' cosi' che e' passata `semantic_sync._TEXT_EMBEDDING`: una globale scritta
    una volta e mai letta, introdotta proprio per rendere pigro fastembed.
    Ruff non la vede (una globale assegnata non e' un import inutilizzato),
    mypy nemmeno (il tipo e' corretto), e "nessuno la nomina" era falso: la
    nomina il `global` che la assegna. Qui la si cerca per LETTURE.
    """

    def _dettaglio(self, voci: list[tuple[str, int, str]]) -> str:
        return ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in voci)

    def test_nessun_globale_scritto_e_mai_letto(self) -> None:
        morti = _globali_morti()
        self.assertEqual(
            morti,
            [],
            f"globali assegnate e mai lette: {self._dettaglio(morti)}. "
            "Se servono davvero, registrale in GLOBALI_ESENTI con il motivo; "
            "altrimenti si tolgono.",
        )

    def test_nessuna_classe_morta(self) -> None:
        morte = _classi_morte()
        self.assertEqual(
            morte,
            [],
            f"classi che nessuno nomina: {self._dettaglio(morte)}. "
            f"Se servono davvero, porta '{MARCA_TEST}' nel docstring o "
            "registrale in ORACOLI; altrimenti si tolgono.",
        )

    def test_nessun_metodo_morto(self) -> None:
        morti = _metodi_morti()
        self.assertEqual(
            morti,
            [],
            f"metodi che nessuno nomina: {self._dettaglio(morti)}. "
            "Un metodo si nomina anche da una stringa "
            "(`patch.object(x, \"metodo\")`): se serve davvero, dagliene una.",
        )

    def test_i_rilevatori_trovano_davvero(self) -> None:
        """Con un file finto e nessuna citazione: devono trovarli tutti."""
        import test_codice_morto

        with tempfile.TemporaryDirectory() as td:
            finto = Path(td) / "finto_modulo.py"
            finto.write_text(
                "MAI_LETTO = 1\n"
                "\n"
                "\n"
                "class MaiUsata:\n"
                "    pass\n"
                "\n"
                "\n"
                "class ConMetodo:\n"
                "    def mai_chiamato(self):\n"
                "        pass\n",
                encoding="utf-8",
            )
            # I nomi del file finto compaiono in QUESTO test (come stringhe), e
            # per il rilevatore una stringa e' una citazione: si azzera il
            # registro per vedere se la scansione li trova davvero.
            with mock.patch.object(test_codice_morto, "_nomi_citati", return_value=set()):
                self.assertIn("MaiUsata", [n for _, _, n in _classi_morte([finto])])
                self.assertIn(
                    "ConMetodo.mai_chiamato", [n for _, _, n in _metodi_morti([finto])]
                )
            self.assertIn("MAI_LETTO", [n for _, _, n in _globali_morti([finto])])

            # ...e una lettura vera non deve essere segnalata.
            finto.write_text("LETTO = 1\nprint(LETTO)\n", encoding="utf-8")
            self.assertNotIn("LETTO", [n for _, _, n in _globali_morti([finto])])

    def test_un_global_assegnato_non_e_una_lettura(self) -> None:
        """`global X` + `X = ...` non contano come uso: e' il buco da chiudere."""
        with tempfile.TemporaryDirectory() as td:
            finto = Path(td) / "finto_global.py"
            finto.write_text(
                "CONTATORE = 0\n"
                "\n"
                "\n"
                "def incrementa():\n"
                "    global CONTATORE\n"
                "    CONTATORE = 1\n",
                encoding="utf-8",
            )
            self.assertIn("CONTATORE", [n for _, _, n in _globali_morti([finto])])


class TestParametriCheNessunoLegge(unittest.TestCase):
    """La firma non deve CHIEDERE un valore che il corpo poi butta via.

    Cinque parametri vivevano marcati con l'underscore e un commento "non
    usato": `_name` in `config._try_system_install`, `_rec` in
    `machine_setup._downgrade`, `_radice` in `verifica_pc.prova_spazio`,
    `_accelerato` in `video._tentativi_encoding`, `_total_duration` in
    `semantic_sync.repair_segments_from_frames_from_words`. Nessuno strumento
    li vedeva: ruff controlla gli import inutilizzati, non i parametri; mypy
    vede un tipo corretto e tace; e "nessuno lo nomina" era falso, perche' a
    nominarli erano i chiamanti. Il costo era un valore passato per niente e
    un lettore che crede che quel valore decida qualcosa.
    """

    def test_nessun_parametro_mai_letto(self) -> None:
        morti = _parametri_morti()
        dettaglio = ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in morti)
        self.assertEqual(
            morti,
            [],
            f"parametri che nessuno legge: {dettaglio}. "
            "Si tolgono dalla firma e dai chiamanti; se devono restare, "
            "registrali in PARAMETRI_ESENTI con il motivo.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        """Su un file finto: un parametro non letto esce, uno letto no."""
        with tempfile.TemporaryDirectory() as td:
            finto = Path(td) / "finto_parametri.py"
            finto.write_text(
                "def con_morto(letto, mai_letto):\n"
                "    return letto\n"
                "\n"
                "\n"
                "def solo_letto(valore):\n"
                "    return valore\n",
                encoding="utf-8",
            )
            trovati = [nome for _, _, nome in _parametri_morti([finto])]
            self.assertIn("con_morto(mai_letto)", trovati)
            self.assertNotIn("con_morto(letto)", trovati)
            self.assertNotIn("solo_letto(valore)", trovati)

    def test_gli_stub_e_i_dunder_restano_fuori(self) -> None:
        """`Embedder.embed` esiste per essere implementato, `__exit__` per essere
        invocato: i loro parametri non li legge nessuno PER COSTRUZIONE."""
        with tempfile.TemporaryDirectory() as td:
            finto = Path(td) / "finto_protocollo.py"
            finto.write_text(
                "class Embedder:\n"
                "    def embed(self, testi):\n"
                "        ...\n"
                "\n"
                "\n"
                "class Astratto:\n"
                "    def esegui(self, dato):\n"
                "        raise NotImplementedError\n"
                "\n"
                "\n"
                "class Gestore:\n"
                "    def __exit__(self, tipo, valore, traccia):\n"
                "        return False\n",
                encoding="utf-8",
            )
            self.assertEqual(_parametri_morti([finto]), [])


class TestImportCheMorira(unittest.TestCase):
    """Import che funzionano oggi e spariranno: il conto lo paga chi arriva dopo.

    Le API deprecate sono codice morto con una data di scadenza. Sono peggio
    del codice morto normale, perche' oggi sono VERDI: nessuno le guarda, e
    quando l'upstream le toglie il KO arriva dove meno serve. E' successo
    qui: `import fitz` e' l'alias storico di PyMuPDF, che avvisa a ogni
    import ('The fitz API is deprecated ... use import pymupdf') e ha gia'
    annunciato la rimozione. Il codice di produzione era gia' passato a
    `import pymupdf as fitz`; due test no, e sarebbero stati loro a rompersi
    — come se il progetto fosse rotto, mentre funzionava.

    La scansione e' sull'AST e non sul testo: `import pymupdf as fitz` e'
    l'uso CORRETTO (nome importato `pymupdf`, alias locale `fitz`), e un
    grep della parola `fitz` lo segnalerebbe come colpevole.
    """

    def test_nessun_modulo_usa_api_rimosse_o_deprecate(self) -> None:
        trovati, esaminati = _import_vietati()
        # Se il walk non trova file, il test passerebbe senza guardare niente.
        self.assertGreater(esaminati, 50, "la scansione non ha esaminato i sorgenti")
        self.assertEqual(
            trovati,
            [],
            "import di API deprecate/rimosse: " + ", ".join(f"{dove} -> {nome}" for dove, nome in trovati),
        )

class TestCodiceCheSembraMorto(unittest.TestCase):
    def test_gli_oracoli_esistono_ancora(self) -> None:
        """Il primo motivo per cui questo file esiste."""
        for nome, (modulo, _, _) in ORACOLI.items():
            with self.subTest(nome=nome):
                self.assertTrue(
                    callable(getattr(modulo, nome, None)),
                    f"{nome} e' sparito: senza il riferimento i test verificano "
                    f"l'implementazione nuova contro se stessa",
                )

    def test_il_docstring_spiega_perche_restano(self) -> None:
        """La spiegazione deve stare nel codice, non in un commit."""
        for nome, (modulo, motivo, _) in ORACOLI.items():
            with self.subTest(nome=nome):
                doc = getattr(modulo, nome).__doc__ or ""
                marcatore = MARCA_TEST if nome == "reset_embed_cache" else MARCA
                self.assertIn(marcatore, doc, f"{nome}: docstring senza la spiegazione ({motivo})")

    def test_sono_davvero_usati_dai_test(self) -> None:
        """Un oracolo non citato da nessun test e' solo codice morto."""
        for nome, (_, _, atteso) in ORACOLI.items():
            with self.subTest(nome=nome):
                citati = _citati_dai_test(nome)
                # Il nome del test non serve solo a corredare il messaggio di
                # errore: e' la prova che il riferimento viene usato DAVVERO
                # nel confronto atteso, non in un qualunque test a caso.
                self.assertIn(
                    atteso,
                    citati,
                    f"{nome}: atteso in {atteso}, citato invece da {citati}",
                )

    def test_ogni_gancio_marcato_e_nel_registro(self) -> None:
        """Il registro non deve dipendere da chi si ricorda di aggiornarlo.

        Le due marche (MARCA e MARCA_TEST) sono la convenzione scritta nel
        codice; ORACOLI e' il registro. Se una funzione viene marcata e non
        registrata, la sua spiegazione non e' protetta da niente: e' successo
        a `reset_zone_models`, che aveva tutte e due le marche e non era
        nell'elenco.
        """
        marcate = _funzioni_marcate()
        senza_registro = sorted(marcate - set(ORACOLI))
        senza_marca = sorted(set(ORACOLI) - marcate)
        self.assertEqual(
            (senza_registro, senza_marca),
            ([], []),
            f"marcate senza registro: {senza_registro}; registrate senza marca: {senza_marca}",
        )

    def test_main_non_le_chiama(self) -> None:
        """L'oracolo non deve finire nel flusso vero: e' lento per scelta.

        Se un giorno main.py la chiama, il confronto con la versione
        veloce non ha piu' senso: questo test segnala di ripensare il
        riferimento invece di lasciare due implementazioni in concorrenza
        silenziosamente.
        """
        chiamati = _chiamate_da_main()
        for nome in ORACOLI:
            if nome == "reset_embed_cache":
                continue  # gancio di test, non un oracolo di confronto
            with self.subTest(nome=nome):
                self.assertNotIn(nome, chiamati)


if __name__ == "__main__":
    unittest.main()
