#!/usr/bin/env python3
"""Pulizia assistita di ``strumenti/pulisci.bat`` in un solo processo Python.

Prima il launcher faceva partire Python due volte: una sonda per risolvere la
cache e stampare lo spazio liberabile, poi (dopo la domanda di cmd) una seconda
chiamata per svuotare la cache. Ora ``esegui`` fa tutto qui: misura, chiede la
conferma (salvo ``--forza``) e svuota la cache tenendo i modelli ML. Il
launcher legge la cache risolta dal file della sonda per i .tmp e i controlli
dei file restanti.

Esce con 0 se la cache e' stata pulita, 1 se la pulizia (o l'avvio) e'
fallita, 2 se l'utente ha annullato.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path


def _chiedi(testo: str) -> str:
    """Stampa il prompt e legge una riga da stdin (stringa vuota su EOF)."""
    sys.stdout.write(testo)
    sys.stdout.flush()
    riga = sys.stdin.readline()
    if riga == "" or not sys.stdin.isatty():
        # Con stdin rediretto l'invio non torna a schermo: manda a capo qui,
        # cosi' l'output dopo la risposta resta su una riga sua.
        sys.stdout.write("\n")
        sys.stdout.flush()
    return riga.strip()


def _scrivi_sonda(percorso: str, cache_dir: Path, spazio: str) -> None:
    """Scrive ``cache|spazio`` per il ``for /f`` del launcher (errori ignorati)."""
    if not percorso:
        return
    with contextlib.suppress(OSError):
        Path(percorso).write_text(f"{cache_dir}|{spazio}", encoding="utf-8")


def esegui(
    tieni_modelli: bool,
    forza: bool,
    chiedi_modelli: bool,
    sonda: str = "",
) -> int:
    """Misura, chiede conferma e svuota la cache: tutto in un processo."""
    from cache_maintenance import (
        format_bytes,
        riepilogo_svuotamento,
        spazio_pulibile,
        svuota_cache,
    )
    from config import BASE_DIR, CACHE_DIR

    spazio_testo = ""
    if not forza:
        spazio = spazio_pulibile(BASE_DIR, CACHE_DIR, tieni_modelli=tieni_modelli)
        spazio_testo = format_bytes(spazio)
        if spazio and spazio_testo != "0 B":
            print(f"Spazio che verra' liberato: {spazio_testo}")
            print()
    _scrivi_sonda(sonda, CACHE_DIR, spazio_testo)
    if not forza:
        if chiedi_modelli:
            risposta = _chiedi(
                "Confermi la rimozione dei modelli ML? (GB da riscaricare) [s/N] "
            )
            procedi = risposta.lower() in ("s", "si")
        else:
            risposta = _chiedi("Procedi? [S/n] ")
            procedi = risposta.lower() != "n"
        if not procedi:
            return 2
    print()
    print("--- cache ---")
    esito = svuota_cache(CACHE_DIR, tieni_modelli=tieni_modelli)
    print("   " + riepilogo_svuotamento(esito))
    return 1 if esito.get("errori") else 0
