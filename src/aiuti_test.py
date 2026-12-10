#!/usr/bin/env python3
"""Precondizioni dell'ambiente per i test che usano strumenti di sistema.

Tesseract non e' sempre nel PATH: su Windows il progetto lo cerca in cartelle
note (`config._TESSERACT_CANDIDATE`), ed e' cosi' che funziona sul PC di chi
lo usa. Un test che guarda solo il PATH si salta su una macchina dove il
programma funziona benissimo: qui si usa la STESSA ricerca.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import unittest


def eseguibile_tesseract() -> str | None:
    """Il percorso di tesseract come lo trova il programma (None se manca)."""
    nel_path = shutil.which("tesseract")
    if nel_path:
        return nel_path
    from config import _TESSERACT_CANDIDATE

    for candidato in _TESSERACT_CANDIDATE:
        if Path(candidato).exists():
            return candidato
    return None


def isola_cache_di_main(test: unittest.TestCase) -> Path:
    """Sposta la cache di main in una temporanea, per tutto il test.

    main._abort / _abort_senza_video / _invalida_artefatti_run scrivono
    sync_report.json e cancellano timeline_finale.json direttamente nella
    main.CACHE_DIR del PROGETTO. Un test che li chiama senza spostarla non e'
    isolato: cancella e sovrascrive i file di una run vera, e i due file non si
    distinguono piu' da quelli scritti dalla pipeline. E' successo davvero: la
    suite ha cancellato la timeline e sovrascritto il report di una run appena
    finita, durante un test dei messaggi di abort.

    Anche _STATO_RUN.output_path viene azzerato: l'abort aggiorna la pagina
    leggibile accanto all'output dell'ultima run, e con un percorso rimasto
    nello stato di processo veniva riscritto il riepilogo vero.
    """
    from unittest import mock

    import config
    import hardware
    import main
    import pipeline_cache
    import transcription
    import updates

    cartella = Path(tempfile.mkdtemp(prefix="cache-main-test-"))
    test.addCleanup(shutil.rmtree, cartella, ignore_errors=True)
    # Ogni modulo tiene la SUA copia del percorso (`from config import
    # CACHE_DIR` la lega al valore di import): patchare solo main lasciava
    # scrivere gli altri. transcription ci mette il transcript RAW, updates la
    # cache PyPI, pipeline_cache il report: tutti in una cartella temporanea.
    bersagli = [
        (main, "CACHE_DIR"),
        (transcription, "CACHE_DIR"),
        (pipeline_cache, "CACHE_DIR"),
        (hardware, "CACHE_DIR"),
        (config, "CACHE_DIR"),
        (updates, "UPDATES_CACHE"),
    ]
    for modulo, nome in bersagli:
        if not hasattr(modulo, nome):
            continue
        patcher = mock.patch.object(modulo, nome, cartella if nome == "CACHE_DIR" else cartella / nome.lower())
        patcher.start()
        test.addCleanup(patcher.stop)
    stato = mock.patch.object(main._STATO_RUN, "output_path", None, create=True)
    stato.start()
    test.addCleanup(stato.stop)
    return cartella


def prepara_tesseract() -> str | None:
    """Come sopra, ma lo comunica anche a pytesseract (uso in-process)."""
    percorso = eseguibile_tesseract()
    if percorso:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = percorso
    return percorso


def progetto_finto_accanto(cartella: str | Path) -> Path:
    """Un BASE_DIR finto accanto alle cartelle di prova, non sopra di loro.

    Serve ai test che dipendono da "questo percorso NON e' nel progetto".
    Dove finisce il temp dipende dalla macchina: in una sandbox dove %TEMP%
    non e' scrivibile `tempfile.gettempdir()` ripiega sulla cwd, cioe' sul
    progetto (vedi .gitignore, `/tmp*/`), quindi una cartella creata con
    `TemporaryDirectory()` nasce DENTRO il progetto vero e la guardia
    risponde per l'altro ramo — giusto anche quello, ma non quello che il
    test dichiara (batch 108: due test rossi per questo, non per il codice).

    Il percorso restituito sta nella cartella temporanea del test ma non
    contiene (ne' e' contenuto in) le cartelle di prova: usato come BASE_DIR
    patchato, il ramo verificato e' sempre quello scritto nel test.
    """
    return Path(cartella) / "progetto_finto"
