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
    import shutil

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

    import main

    cartella = Path(tempfile.mkdtemp(prefix="cache-main-test-"))
    test.addCleanup(shutil.rmtree, cartella, ignore_errors=True)
    for patcher in (
        mock.patch.object(main, "CACHE_DIR", cartella),
        mock.patch.object(main._STATO_RUN, "output_path", None, create=True),
    ):
        patcher.start()
        test.addCleanup(patcher.stop)
    return cartella


def prepara_tesseract() -> str | None:
    """Come sopra, ma lo comunica anche a pytesseract (uso in-process)."""
    percorso = eseguibile_tesseract()
    if percorso:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = percorso
    return percorso
