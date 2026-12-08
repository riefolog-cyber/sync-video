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
ha gia' una data di scadenza — gli import di API deprecate o rimosse.

Esegui con: python -m unittest test_codice_morto -v
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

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
        albero = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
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
        albero = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for nodo in ast.walk(albero):
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            doc = ast.get_docstring(nodo) or ""
            if MARCA in doc or MARCA_TEST in doc:
                trovati.add(nodo.name)
    return trovati

def _chiamate_da_main() -> set[str]:
    """Nomi chiamati dal file d'ingresso, esclusi i suoi import."""
    albero = ast.parse((SRC / "main.py").read_text(encoding="utf-8"))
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
        albero = ast.parse(path.read_text(encoding="utf-8"))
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


def _nomi_citati() -> set[str]:
    """Ogni nome che compare nei sorgenti, come identificatore o come stringa.

    Le stringhe contano: `mock.patch("main.funzione")` e le liste di nomi dei
    test nominano una funzione senza toccarne l'AST. I commenti no (non sono
    Costanti): una funzione citata solo in un commento resta orfana, ed e' il
    caso da vedere.
    """
    citati: set[str] = set()
    for path in _sorgenti():
        albero = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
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
        albero = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for nodo in albero.body:
            if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if nodo.name in citati or _e_hook_di_protocollo(nodo.name):
                continue
            orfane.append((path.name, nodo.lineno, nodo.name))
    return orfane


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
