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
ha gia' una data di scadenza — gli import di API deprecate o rimosse. Poi ci
sono i morti che nessun altro strumento guarda: il **parametro** che il corpo
non legge mai (`TestParametriCheNessunoLegge`), il **campo del report**
scritto su disco e mai riletto (`TestCampiDelReportCheNessunoLegge`) e la
funzione di `main.py` che serve ormai solo a chi testa
(`TestNessunoShimSoloTest`).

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

import config
import semantic_sync
import timeline
import transcription
import ui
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
    "_distanza_le_1": (
        transcription,
        "riferimento lento del confronto a una lettera, superato dall'indice per parole",
        "test_transcription.py",
    ),
    "cache_dir_per_modulo": (
        config,
        "gancio per i test: fotografa i CACHE_DIR per ripristinarli dopo --lezione",
        "test_lezione.py",
    ),
    "ripristina_cache_dir": (
        config,
        "gancio per i test: rimette i CACHE_DIR fotografati da cache_dir_per_modulo",
        "test_lezione.py",
    ),
    "larghezza_visibile": (
        ui,
        "usato dai test per misurare la larghezza visibile delle righe del riquadro",
        "test_ui.py",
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
            trovati.extend(
                (f"{path.name}:{riga}", nome)
                for nome in nomi
                if nome.split(".")[0] in IMPORT_VIETATI
            )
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


_CHIAMATE_NEI_TEST: dict[str, list[str]] | None = None


def _citati_dai_test(nome: str) -> list[str]:
    """File di test che chiamano davvero il nome.

    Conta sia `nome(...)` sia `modulo.nome(...)`: gli oracoli si chiamano
    in tutti e due i modi e il primo controllo ne ignorava meta'.

    Le chiamate dei test si raccolgono UNA volta in una mappa nome -> file:
    la versione che ripercorreva tutti gli alberi per ogni oracolo costava
    nove scansioni complete della suite.
    """
    global _CHIAMATE_NEI_TEST
    if _CHIAMATE_NEI_TEST is None:
        mappa: dict[str, list[str]] = {}
        for path in sorted(SRC.glob("test_*.py")):
            nomi_chiamati: set[str] = set()
            for nodo in ast.walk(_albero(path)):
                if not isinstance(nodo, ast.Call):
                    continue
                func = nodo.func
                chiamato = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if chiamato:
                    nomi_chiamati.add(chiamato)
            for nom in nomi_chiamati:
                mappa.setdefault(nom, []).append(path.name)
        _CHIAMATE_NEI_TEST = mappa
    return list(_CHIAMATE_NEI_TEST.get(nome, []))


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


_CACHE_NOMI_CITATI: dict[bool, set[str]] = {}
_CACHE_LETTI: dict[bool, set[str]] = {}


def _aggiungi_nomi_citati(albero: ast.Module, citati: set[str]) -> None:
    """Aggiunge a ``citati`` identificatori, attributi, import e parole di stringa."""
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


def _nomi_citati(extra: Sequence[Path] = (), *, includi_test: bool = True) -> set[str]:
    """Ogni nome che compare nei sorgenti, come identificatore o come stringa.

    Le stringhe contano: `mock.patch("main.funzione")` e le liste di nomi dei
    test nominano una funzione senza toccarne l'AST. I commenti no (non sono
    Costanti): una funzione citata solo in un commento resta orfana, ed e' il
    caso da vedere.

    ``extra``: sorgenti in piu' da guardare (i test se ne servono per provare
    che i rilevatori funzionino davvero, su un file finto). Con ``extra`` vuoto
    il risultato si ricorda: i sorgenti non cambiano durante una run di test e
    ogni rilevatore li richiede.

    ``includi_test=False`` guarda SOLO la produzione: serve a distinguere "lo
    nomina qualcuno" da "lo nomina il prodotto" (vedi
    ``_funzioni_di_main_solo_test``).
    """
    base = _CACHE_NOMI_CITATI.get(includi_test)
    if base is None:
        base = set()
        for path in _sorgenti():
            if not includi_test and path.name.startswith("test_"):
                continue
            _aggiungi_nomi_citati(_albero(path), base)
        _CACHE_NOMI_CITATI[includi_test] = base
    if not extra:
        return base
    # I file ``extra`` sono quelli finti dei test: possono cambiare fra un
    # test e l'altro, quindi si rileggono ogni volta sull'insieme in cache.
    citati = set(base)
    for path in extra:
        if not includi_test and path.name.startswith("test_"):
            continue
        _aggiungi_nomi_citati(_albero(path), citati)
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


def _funzioni_di_main_solo_test() -> list[tuple[str, int, str]]:
    """Funzioni di ``main.py`` che NESSUN file di produzione nomina.

    E' il caso di `main._load_sync_report` (tolto nel batch 107): lo shim era
    rimasto in piedi quando i chiamanti erano gia' passati a
    `pipeline_cache.load_sync_report`, e a nominarlo erano rimasti solo i test.
    `_funzioni_orfane` non poteva vederlo — "qualcuno lo nomina" era vero,
    erano i test — quindi `main` continuava a esportare una porta che il
    prodotto non usava piu', e chi leggeva credeva che il report si leggesse
    da li'.
    """
    citati = _nomi_citati(includi_test=False)
    orfane: list[tuple[str, int, str]] = []
    for nodo in _albero(SRC / "main.py").body:
        if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if nodo.name in citati:
            continue
        orfane.append(("main.py", nodo.lineno, nodo.name))
    return orfane


# Moduli che sono attrezzi della suite, non del prodotto: le loro funzioni sono
# usate solo dai test per costruzione.
MODULI_SOLO_TEST = frozenset({"aiuti_test.py"})


def _funzioni_solo_test(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Funzioni di produzione che NESSUN file di produzione nomina.

    ``_funzioni_orfane`` accetta anche la citazione di un test: una funzione
    viva solo per la suite le sembra viva. E' codice di test dentro un modulo
    di prodotto (``capitoli_txt``, ``cache_disk_usage``): i test la chiamano,
    il prodotto no. I ganci dichiarati portano la marca (``MARCA`` /
    ``MARCA_TEST``) e stanno in ``ORACOLI``; ``aiuti_test.py`` resta fuori
    perche' e' l'attrezzo della suite.
    """
    da_esaminare = _percorsi_da_esaminare(percorsi)
    citati = _nomi_citati(list(percorsi) if percorsi is not None else (), includi_test=False)
    trovati: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        if path.name.startswith("test_") or path.name in MODULI_SOLO_TEST:
            continue
        albero = _albero(path)
        for nodo in albero.body:
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if nodo.name in citati or _e_hook_di_protocollo(nodo.name):
                continue
            doc = ast.get_docstring(nodo) or ""
            if MARCA in doc or MARCA_TEST in doc:
                continue
            trovati.append((path.name, nodo.lineno, nodo.name))
    return trovati


def _metodi_solo_test(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Metodi di classi di produzione che NESSUN file di produzione nomina.

    Stessa idea di ``_funzioni_solo_test`` per i metodi: ``_metodi_morti``
    accetta anche la citazione di un test, quindi un metodo tenuto vivo solo
    dalla suite (``BloccoRun.acquired``, tolto in seguito) le sembra vivo.
    Restano fuori i dunder (protocollo Python), i metodi ``test_*`` e i
    moduli attrezzo della suite.
    """
    da_esaminare = _percorsi_da_esaminare(percorsi)
    citati = _nomi_citati(list(percorsi) if percorsi is not None else (), includi_test=False)
    trovati: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        if path.name.startswith("test_") or path.name in MODULI_SOLO_TEST:
            continue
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
                trovati.append((path.name, nodo.lineno, f"{classe.name}.{nodo.name}"))
    return trovati


def _reexport_morti_di_main(
    sorgente_main: str, altri_testi: Sequence[str]
) -> list[tuple[int, str, str]]:
    """[(riga, modulo, nome)] dei ``from X import nome`` di main.py senza uso.

    Un nome importato in main.py serve solo se qualcuno lo usa ATTRAVERSO main:
    il corpo di main lo chiama, oppure altrove si scrive ``main.nome``,
    ``from main import nome``, la stringa ``"main.nome"`` (mock.patch) o
    ``patch.object(main, "nome")``. Gli alias ``... as _X_impl`` restano fuori:
    sono il dettaglio interno degli shim.

    Serve dopo le tappe di estrazione: il blocco di re-export ha
    ``# noqa: F401`` e ruff non vede i nomi rimasti orfani, mentre
    ``_funzioni_orfane`` li vede vivi perche' a nominarli e' il modulo nuovo.
    """
    albero = ast.parse(sorgente_main)
    usati_in_main: set[str] = set()
    for nodo in ast.walk(albero):
        if isinstance(nodo, ast.Name):
            usati_in_main.add(nodo.id)
        elif isinstance(nodo, ast.Import):
            for alias in nodo.names:
                usati_in_main.add(alias.asname or alias.name.split(".")[0])
    esterni: set[str] = set()
    for testo in altri_testi:
        try:
            altro = ast.parse(testo)
        except SyntaxError:
            continue
        for nodo in ast.walk(altro):
            if (
                isinstance(nodo, ast.Attribute)
                and isinstance(nodo.value, ast.Name)
                and nodo.value.id == "main"
            ):
                esterni.add(nodo.attr)
            elif isinstance(nodo, ast.ImportFrom) and nodo.module == "main":
                for alias in nodo.names:
                    esterni.add(alias.name)
            elif isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
                if nodo.value.startswith("main."):
                    esterni.add(nodo.value.split(".", 1)[1].split(".")[0])
            elif (
                isinstance(nodo, ast.Call)
                and len(nodo.args) >= 2
                and isinstance(nodo.args[0], ast.Name)
                and nodo.args[0].id == "main"
                and isinstance(nodo.args[1], ast.Constant)
                and isinstance(nodo.args[1].value, str)
            ):
                esterni.add(nodo.args[1].value)
    morti: list[tuple[int, str, str]] = []
    for nodo in albero.body:
        if not isinstance(nodo, ast.ImportFrom) or nodo.module in (None, "__future__"):
            continue
        for alias in nodo.names:
            locale = alias.asname or alias.name
            if locale.endswith("_impl"):
                continue
            if locale in usati_in_main or locale in esterni:
                continue
            morti.append((nodo.lineno, nodo.module, locale))
    return morti


# Globali ammessi a restare scritti-e-mai-letti: nome -> perche'. Vuoto oggi;
# un'eccezione va motivata qui, non in un commento sparso nel modulo.
GLOBALI_ESENTI: dict[str, str] = {}


def _percorsi_da_esaminare(percorsi: Sequence[Path] | None) -> list[Path]:
    """I file da controllare: quelli di produzione, o quelli passati dai test."""
    if percorsi is not None:
        return list(percorsi)
    return [p for p in _sorgenti() if not p.name.startswith("test_")]


def _aggiungi_letture(albero: ast.Module, letti: set[str]) -> None:
    """Aggiunge a ``letti`` i nomi caricati e i target di ``+=``."""
    for nodo in ast.walk(albero):
        if isinstance(nodo, ast.Name) and isinstance(nodo.ctx, ast.Load):
            letti.add(nodo.id)
        elif isinstance(nodo, ast.Attribute) and isinstance(nodo.ctx, ast.Load):
            letti.add(nodo.attr)
        elif isinstance(nodo, ast.AugAssign) and isinstance(nodo.target, ast.Name):
            letti.add(nodo.target.id)


def _letture(extra: Sequence[Path] = (), *, includi_test: bool = True) -> set[str]:
    """Nomi LETTI davvero: `X`, `modulo.X` e `X += 1`.

    Un `global X` non e' una lettura. E' il buco che nascondeva
    `semantic_sync._TEXT_EMBEDDING`: scritto una volta, mai usato, invisibile a
    ruff (una globale assegnata non e' un import inutilizzato) e a mypy.

    ``includi_test=False`` guarda solo la produzione: serve a distinguere "lo
    legge qualcuno" da "lo legge il prodotto" (vedi
    ``_globali_letti_solo_dai_test``).
    """
    base = _CACHE_LETTI.get(includi_test)
    if base is None:
        base = set()
        for path in _sorgenti():
            if not includi_test and path.name.startswith("test_"):
                continue
            _aggiungi_letture(_albero(path), base)
        _CACHE_LETTI[includi_test] = base
    if not extra:
        return base
    letti = set(base)
    for path in extra:
        if not includi_test and path.name.startswith("test_"):
            continue
        _aggiungi_letture(_albero(path), letti)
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


def _globali_letti_solo_dai_test(
    percorsi_scrittura: Sequence[Path] | None = None,
    percorsi_test: Sequence[Path] | None = None,
) -> list[tuple[str, int, str]]:
    """Globali di modulo che la produzione scrive ma legge solo la suite.

    Ruff non le vede (una globale assegnata non e' un import), mypy nemmeno, e
    nemmeno ``_globali_morti``: per quel controllo una lettura nei test e' una
    lettura. Ma una costante che serve solo a un'asserzione e' codice di test
    che vive nel file di produzione — e il guaio non e' il drift, e' credere
    che il prodotto usi quella lista (vedi `cache_maintenance.KEEP_STEMS`,
    copia di `pipeline_cache.KEEP_CACHE_STEMS`, letta da un solo test di
    equivalenza).
    """
    da_esaminare = _percorsi_da_esaminare(percorsi_scrittura)
    letti_prod = _letture(
        list(percorsi_scrittura) if percorsi_scrittura is not None else (), includi_test=False
    )
    letti_test = _letture(list(percorsi_test) if percorsi_test is not None else ())
    solo_test: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        albero = _albero(path)
        for nodo in albero.body:
            nome = _nome_assegnato(nodo)
            if nome is None or nome.startswith("__"):
                continue
            if nome in letti_prod or nome not in letti_test or nome in GLOBALI_ESENTI:
                continue
            solo_test.append((path.name, nodo.lineno, nome))
    return solo_test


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


# Perche' qui NON si controllano i "default che usa solo la suite": misurati
# nel batch 111 sono ~100, e sono default d'API (`transcribe_audio(...)`,
# `riepilogo_html(...)`, `verify_anchor_mapping_embedding(...)`): le suite
# li usano per chiamare una funzione con meno cerimonia, e un chiamante nuovo
# fara' lo stesso. L'unica variante DIMOSTRABILE — funzione privata con un solo
# riferimento in tutto il progetto, che passa tutti i parametri — e' stata
# tolta nel batch 110 (quattro casi). Segnalare gli altri sarebbe rumore.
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


# Moduli in cui `report["x"] = ...` e' il sync_report. Altrove `report` e' un
# altro artefatto (il report A/B di updates.py, il referto del monitor
# modelli) e mescolarli falserebbe il conto.
MODULI_CHE_SCRIVONO_IL_REPORT = frozenset({"main.py", "pipeline_review.py", "cache_maintenance.py"})

# Nomi che nel progetto sono IL report della run.
NOMI_DEL_REPORT = frozenset({"report", "sync_report", "sync_notes"})

# Campi del report che restano scritti e mai riletti: nome -> perche'. Vuoto
# oggi. Un campo che serve solo a chi apre il JSON si registra qui, non si
# lascia passare in silenzio.
CAMPI_REPORT_ESENTI: dict[str, str] = {}


def _chiavi_scritte_del_report(percorsi: Sequence[Path] | None = None) -> dict[str, list[str]]:
    """Chiavi di PRIMO LIVELLO del sync_report, coi punti dove sono scritte.

    Tre sorgenti, tutte esplicite: il dict costruito in ``_build_sync_report``
    (assegnato a ``report``), le assegnazioni ``sync_report["x"]`` /
    ``sync_notes["x"]``, e ``report["x"]`` nei moduli che scrivono il report.
    Le chiavi ANNIDATE (dentro ``segments``, ``anchors``, ``tempi``) restano
    fuori: hanno lettori propri e qui sarebbero rumore.
    """
    da_esaminare = _percorsi_da_esaminare(percorsi)
    scritte: dict[str, list[str]] = {}

    def registra(chiave: object, dove: str) -> None:
        if isinstance(chiave, str):
            scritte.setdefault(chiave, []).append(dove)

    for path in da_esaminare:
        albero = _albero(path)
        scrive_il_report = percorsi is not None or path.name in MODULI_CHE_SCRIVONO_IL_REPORT
        # Fuori da questi moduli `report` e' un altro artefatto (il report A/B
        # di updates.py): `sync_report` e `sync_notes` invece sono sempre il
        # nostro, ovunque compaiano.
        nomi_qui = NOMI_DEL_REPORT if scrive_il_report else frozenset({"sync_report", "sync_notes"})
        for nodo in ast.walk(albero):
            if isinstance(nodo, ast.Assign) and len(nodo.targets) == 1:
                bersaglio, valore, riga = nodo.targets[0], nodo.value, nodo.lineno
            elif isinstance(nodo, ast.AnnAssign) and nodo.value is not None:
                bersaglio, valore, riga = nodo.target, nodo.value, nodo.lineno
            else:
                continue
            if isinstance(bersaglio, ast.Name) and bersaglio.id in nomi_qui:
                if isinstance(valore, ast.Dict):
                    for chiave in valore.keys:
                        if isinstance(chiave, ast.Constant):
                            registra(chiave.value, f"{path.name}:{chiave.lineno}")
            elif (
                isinstance(bersaglio, ast.Subscript)
                and isinstance(bersaglio.value, ast.Name)
                and bersaglio.value.id in nomi_qui
                and isinstance(bersaglio.slice, ast.Constant)
            ):
                registra(bersaglio.slice.value, f"{path.name}:{riga}")
    return scritte


def _chiavi_lette_dalla_produzione(percorsi: Sequence[Path] | None = None) -> set[str]:
    """Ogni stringa usata come chiave di un dict nella produzione.

    Permissivo per scelta: se la stessa stringa compare come chiave da qualche
    parte, il campo non si dichiara morto. Meglio un falso negativo (un campo
    "letto" da un dict diverso) che un falso positivo su codice vivo.
    """
    lette: set[str] = set()
    for path in _percorsi_da_esaminare(percorsi):
        for nodo in ast.walk(_albero(path)):
            if isinstance(nodo, ast.Subscript) and isinstance(nodo.slice, ast.Constant):
                if isinstance(nodo.slice.value, str):
                    lette.add(nodo.slice.value)
            elif (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Attribute)
                and nodo.func.attr in {"get", "pop", "setdefault"}
                and nodo.args
            ):
                primo = nodo.args[0]
                if isinstance(primo, ast.Constant) and isinstance(primo.value, str):
                    lette.add(primo.value)
    return lette


# Attributi di `ctypes` che esistono SOLO su Windows. La CI fa il type-check
# su tre piattaforme: `mypy --platform linux` boccia `ctypes.windll` con
# "Module has no attribute windll", e il rosso arriva solo DOPO il push (e'
# successo due volte, batch 112 e 113). La regola del progetto (mypy.ini) e'
# passare da una variabile `Any`:
#     windows: Any = ctypes
#     windows.windll.kernel32...
# A runtime la funzione esce prima se `os.name != "nt"`.
ATTRIBUTI_SOLO_WINDOWS = frozenset({"windll", "WinDLL", "oledll"})
# Moduli che su Linux non esistono: un `import` a livello di MODULO farebbe
# fallire l'avvio del programma prima ancora del primo test. Dentro una
# funzione (o dentro un `if os.name == "nt"`) vanno benissimo.
MODULI_SOLO_WINDOWS = frozenset({"winreg", "_winreg"})


def _accessi_solo_windows(percorsi: Sequence[Path] | None = None) -> list[tuple[str, int, str]]:
    """Accessi Windows-only scritti in modo che il type-check non-Windows vede."""
    da_esaminare = _percorsi_da_esaminare(percorsi)
    trovati: list[tuple[str, int, str]] = []
    for path in da_esaminare:
        albero = _albero(path)
        for nodo in ast.walk(albero):
            if (
                isinstance(nodo, ast.Attribute)
                and nodo.attr in ATTRIBUTI_SOLO_WINDOWS
                and isinstance(nodo.value, ast.Name)
                and nodo.value.id == "ctypes"
            ):
                trovati.append((path.name, nodo.lineno, f"ctypes.{nodo.attr}"))  # noqa: PERF401 - una voce per nodo
        # Solo il livello di modulo: un import dentro una funzione o dentro un
        # `if os.name == "nt"` e' gia' guardato.
        for nodo in albero.body:
            if isinstance(nodo, ast.Import):
                trovati.extend(
                    (path.name, nodo.lineno, f"import {alias.name}")
                    for alias in nodo.names
                    if alias.name in MODULI_SOLO_WINDOWS
                )
            elif isinstance(nodo, ast.ImportFrom) and nodo.module in MODULI_SOLO_WINDOWS:
                trovati.append((path.name, nodo.lineno, f"from {nodo.module} import ..."))
    return trovati


# Il controllo guarda solo il PRIMO LIVELLO del report. Le chiavi annidate
# (dentro `segments`, `anchors`, `tempi`) sono in parte scritte per chi apre il
# JSON e in parte raggiunte da codice che le costruisce a runtime: misurate nel
# batch 111, 12 su 27 risultavano "mai lette" ma almeno una (`tempi["ocr"]`) era
# letta in un ciclo. Meglio nessun controllo che un registro di eccezioni che
# nessuno puo' verificare.
def _campi_report_morti(
    percorsi_scrittura: Sequence[Path] | None = None,
    percorsi_lettura: Sequence[Path] | None = None,
) -> list[tuple[str, str]]:
    """Campi del report scritti e mai letti da nessun sorgente di produzione."""
    scritte = _chiavi_scritte_del_report(percorsi_scrittura)
    lette = _chiavi_lette_dalla_produzione(percorsi_lettura)
    return [
        (chiave, ", ".join(dove[:2]))
        for chiave, dove in sorted(scritte.items())
        if chiave not in lette and chiave not in CAMPI_REPORT_ESENTI
    ]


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


class TestNessunoShimSoloTest(unittest.TestCase):
    """Una funzione di `main.py` che solo i test nominano e' un ponte per i test.

    `main.py` tiene gli shim che iniettano `CACHE_DIR` nelle primitive di
    `pipeline_*`: e' voluto (i test patchano `main._load_cache` e il flusso
    resta leggibile). Ma quando i chiamanti veri passano al modulo, lo shim
    resta in piedi col solo "utente" che e' la suite — ed e' esattamente il
    caso di `main._load_sync_report`, tolto nel batch 107. `_funzioni_orfane`
    non lo vede: a nominarlo erano proprio i test. Qui il conto e' sulla
    PRODUZIONE, che e' l'unica che puo' dire se la porta serve ancora.
    """

    def test_ogni_funzione_di_main_serve_alla_produzione(self) -> None:
        sole = _funzioni_di_main_solo_test()
        dettaglio = ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in sole)
        self.assertEqual(
            sole,
            [],
            f"funzioni di main.py che solo i test nominano: {dettaglio}. "
            "Se main non le usa piu', si tolgono insieme ai test che le "
            "patchavano; se sono ganci di test dichiarati, si marcano e si "
            "registrano in ORACOLI.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        """Una funzione nominata SOLO dai test non deve risultare citata."""
        with tempfile.TemporaryDirectory() as td:
            produzione = Path(td) / "finto_produzione.py"
            produzione.write_text(
                "def usata_dal_prodotto():\n"
                "    return 1\n"
                "\n"
                "\n"
                "def chiama():\n"
                "    return usata_dal_prodotto()\n",
                encoding="utf-8",
            )
            ponte = Path(td) / "test_finto.py"
            ponte.write_text(
                "def test_qualcosa():\n    funzione_fantasma_solo_test()\n", encoding="utf-8"
            )
            citati = _nomi_citati((produzione,), includi_test=False)
            self.assertIn("usata_dal_prodotto", citati)
            self.assertNotIn("funzione_fantasma_solo_test", citati)


class TestNessunaFunzioneSoloTest(unittest.TestCase):
    """Una funzione di produzione che nominano solo i test e' codice di test.

    ``_funzioni_orfane`` non le vede: per lui una citazione nei test e' un uso.
    E' cosi' che ``sottotitoli.capitoli_txt`` e ``cache_maintenance.
    cache_disk_usage`` sono rimaste in produzione dopo che il flusso vero era
    passato ad altre funzioni: i test le chiamavano, il prodotto no.
    """

    def test_ogni_funzione_di_produzione_e_usata_dalla_produzione(self) -> None:
        sole = _funzioni_solo_test()
        dettaglio = ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in sole)
        self.assertEqual(
            sole,
            [],
            f"funzioni di produzione che nessun file di produzione nomina: {dettaglio}. "
            "Se sono ganci per i test, porta la marca nel docstring e registrale in "
            "ORACOLI; altrimenti si tolgono insieme ai test che le chiamavano.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            produzione = Path(td) / "finto_produzione.py"
            produzione.write_text(
                "def funzione_viva_finta():\n"
                "    return 1\n"
                "\n"
                "\n"
                "def chiama():\n"
                "    return funzione_viva_finta()\n"
                "\n"
                "\n"
                "def funzione_solo_suite_finta():\n"
                "    return 2\n"
                "\n"
                "\n"
                "def funzione_marcata_finta():\n"
                "    '''usato dai test'''\n"
                "    return 3\n",
                encoding="utf-8",
            )
            test_f = Path(td) / "test_finto.py"
            test_f.write_text(
                "funzione_solo_suite_finta()\nfunzione_marcata_finta()\n", encoding="utf-8"
            )
            trovati = [
                nome for _, _, nome in _funzioni_solo_test([produzione, test_f])
            ]
            self.assertEqual(trovati, ["funzione_solo_suite_finta"])


class TestNessunMetodoSoloTest(unittest.TestCase):
    """Un metodo di produzione che nominano solo i test e' codice di test.

    ``_metodi_morti`` non lo vede: per lui una citazione nei test e' un uso.
    E' cosi' che ``BloccoRun.acquired`` e' rimasto in produzione dopo che il
    flusso vero era passato a ``tenta``: lo chiamava solo ``test_blocco_run``.
    """

    def test_ogni_metodo_di_produzione_e_usato_dalla_produzione(self) -> None:
        soli = _metodi_solo_test()
        dettaglio = ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in soli)
        self.assertEqual(
            soli,
            [],
            f"metodi di produzione che nessun file di produzione nomina: {dettaglio}. "
            "Se sono ganci per i test, porta la marca nel docstring e registrali in "
            "ORACOLI; altrimenti si tolgono insieme ai test che li chiamavano.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            produzione = Path(td) / "finto_produzione.py"
            produzione.write_text(
                "class ClasseFinta:\n"
                "    def metodo_vivo_finto(self):\n"
                "        return 1\n"
                "\n"
                "    def metodo_solo_suite_finto(self):\n"
                "        return 2\n"
                "\n"
                "\n"
                "def usa_la_classe_finta():\n"
                "    return ClasseFinta().metodo_vivo_finto()\n",
                encoding="utf-8",
            )
            test_f = Path(td) / "test_finto.py"
            test_f.write_text(
                "ClasseFinta().metodo_solo_suite_finto()\n", encoding="utf-8"
            )
            trovati = [
                nome for _, _, nome in _metodi_solo_test([produzione, test_f])
            ]
            self.assertEqual(trovati, ["ClasseFinta.metodo_solo_suite_finto"])


class TestNessunReexportMorto(unittest.TestCase):
    """I re-export di main.py servono solo se qualcuno li usa ATTRAVERSO main.

    Le tappe di estrazione hanno lasciato in main.py nomi che nessuno chiama
    piu' come ``main.X``: il modulo nuovo li usa direttamente e i test lo
    importano direttamente. Ruff non li vede (il blocco di re-export ha
    ``# noqa: F401``) e ``_funzioni_orfane`` nemmeno (in ``pipeline_*`` il
    nome e' vivo). Qui si guarda l'unica cosa che conta: chi passa da main?
    """

    def test_ogni_reexport_di_main_e_usato_attraverso_main(self) -> None:
        altri = [
            path.read_text(encoding="utf-8", errors="replace")
            for path in _sorgenti()
            if path != SRC / "main.py"
        ]
        morti = _reexport_morti_di_main(
            (SRC / "main.py").read_text(encoding="utf-8"), altri
        )
        dettaglio = ", ".join(f"L{riga} {modulo}:{nome}" for riga, modulo, nome in morti)
        self.assertEqual(
            morti,
            [],
            "nomi re-esportati in main.py che nessuno usa attraverso main: "
            + dettaglio
            + ". Si tolgono dall'import; il modulo nuovo resta la fonte.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        finto_main = (
            "from altrove import usato, morto, usato_da_test\n"
            "from altrove import interno as _interno_impl\n"
            "from altrove import anche_cosi, da_stringa\n"
            "\n"
            "\n"
            "def f():\n"
            "    return usato()\n"
        )
        test_finto = (
            "import main\n"
            "main.usato_da_test()\n"
            "from main import anche_cosi\n"
            'mock.patch("main.da_stringa")\n'
        )
        morti = _reexport_morti_di_main(finto_main, [test_finto])
        self.assertEqual(morti, [(1, "altrove", "morto")])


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

    def test_nessun_globale_letto_solo_dai_test(self) -> None:
        """Una costante che serve solo a un'asserzione e' codice di test.

        `cache_maintenance.KEEP_STEMS` era la copia di
        `pipeline_cache.KEEP_CACHE_STEMS`; l'unico lettore era il test che
        verificava che le due copie restassero uguali. Costava: un elenco in
        piu' da aggiornare a ogni chiave nuova; e faceva credere che
        `--clean-cache` usasse quella lista, mentre la pulizia passa
        dall'altra. `_globali_morti` non poteva vederla: per lui una lettura
        nei test e' una lettura.
        """
        solo_test = _globali_letti_solo_dai_test()
        self.assertEqual(
            solo_test,
            [],
            f"globali lette solo dai test: {self._dettaglio(solo_test)}. "
            "Se sono un valore del prodotto, qualcuno in produzione deve "
            "leggerle (altrimenti si tolgono); se sono un'eccezione "
            "dichiarata, si registra in GLOBALI_ESENTI col motivo.",
        )

    def test_il_rilevatore_trova_anche_le_globali_solo_test(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prod = Path(td) / "finto_modulo.py"
            prod.write_text("SOLO_TEST = 1\nLETTA = 2\nprint(LETTA)\n", encoding="utf-8")
            test_f = Path(td) / "test_finto.py"
            test_f.write_text("print(SOLO_TEST, LETTA)\n", encoding="utf-8")
            trovati = [nome for _, _, nome in _globali_letti_solo_dai_test([prod], [test_f])]
            self.assertEqual(trovati, ["SOLO_TEST"])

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


class TestAccessiSoloWindows(unittest.TestCase):
    """`ctypes.windll` esiste solo su Windows, e la CI fa il type-check su tre.

    E' successo due volte (batch 112 e 113): `mypy --platform linux` e
    `--platform darwin` bocciano `ctypes.windll`, e il rosso arriva solo dopo
    il push. La regola del progetto e' `windows: Any = ctypes` (come
    `config._physical_cpus`): sul type-check non-Windows non si cerca
    l'attributo, e a runtime la funzione esce prima di usarlo.
    """

    def test_nessun_accesso_diretto(self) -> None:
        trovati = _accessi_solo_windows()
        dettaglio = ", ".join(f"{dove}:{riga} {nome}" for dove, riga, nome in trovati)
        self.assertEqual(
            trovati,
            [],
            f"accessi Windows-only diretti: {dettaglio}. Passa da una variabile "
            "`Any` (vedi config._physical_cpus) oppure importa dentro la funzione.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            finto = Path(td) / "finto_windows.py"
            finto.write_text(
                "import ctypes\n"
                "import winreg\n"
                "\n"
                "\n"
                "def vt():\n"
                "    return ctypes.windll.kernel32\n",
                encoding="utf-8",
            )
            trovati = [nome for _, _, nome in _accessi_solo_windows([finto])]
            self.assertIn("ctypes.windll", trovati)
            self.assertIn("import winreg", trovati)


class TestCampiDelReportCheNessunoLegge(unittest.TestCase):
    """Un campo scritto nel report e mai riletto e' peso morto su disco.

    E' cosi' che e' saltato fuori `audio_duration`: scritto da ogni run in
    `_build_sync_report`, riletto SOLO dai test. `analysis_sync.py`, che pure
    ne aveva bisogno, ridecodificava l'audio per ricavare la stessa cifra —
    lento, e se il file era stato sostituito anche sbagliato. Ora lo legge
    (`pipeline_cache.audio_duration_from_report`) e il campo ha un lettore
    vero.

    Il conto e' sui campi di PRIMO LIVELLO: le chiavi annidate (dentro
    `segments`, `anchors`, `tempi`) hanno lettori propri e qui sarebbero
    rumore.
    """

    def test_nessun_campo_scritto_e_mai_letto(self) -> None:
        morti = _campi_report_morti()
        dettaglio = ", ".join(f"{dove} {chiave}" for chiave, dove in morti)
        self.assertEqual(
            morti,
            [],
            f"campi del sync_report che nessuno legge: {dettaglio}. "
            "Se servono a chi apre il JSON si registrano in CAMPI_REPORT_ESENTI "
            "col motivo; altrimenti si smettono di scrivere.",
        )

    def test_il_rilevatore_trova_davvero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            scrittore = Path(td) / "finto_scrittore.py"
            scrittore.write_text(
                "def costruisci(report):\n"
                "    report['letto'] = 1\n"
                "    report['morto'] = 2\n"
                "    return report\n",
                encoding="utf-8",
            )
            lettore = Path(td) / "finto_lettore.py"
            lettore.write_text(
                "def usa(report):\n    return report.get('letto')\n", encoding="utf-8"
            )
            trovati = [chiave for chiave, _ in _campi_report_morti([scrittore], [lettore])]
            self.assertIn("morto", trovati)
            self.assertNotIn("letto", trovati)

    def test_solo_il_primo_livello(self) -> None:
        """Le chiavi dentro `segments` non entrano nel conto."""
        with tempfile.TemporaryDirectory() as td:
            finto = Path(td) / "finto_report.py"
            finto.write_text(
                "def costruisci():\n"
                "    segmento = {'start': 0.0, 'end': 1.0}\n"
                "    report = {'segments': [segmento]}\n"
                "    return report\n",
                encoding="utf-8",
            )
            scritte = _chiavi_scritte_del_report([finto])
            self.assertEqual(list(scritte), ["segments"])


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
