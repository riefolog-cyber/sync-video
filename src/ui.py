#!/usr/bin/env python3
"""Tema di console "Quarzo": un banner, una palette, una larghezza.

La "UI" di questo programma e' cio' che si legge in console: l'intestazione
della run, i riquadri del riepilogo tempi e il banner dei launcher `.bat`.
Qui c'e' una sola geometria — 66 colonne, entra in un cmd 80x25 — e una sola
palette, la stessa della pagina `riepilogo.html` (lavanda e corallo su
grafite, con turchese di servizio).

Regole:

- Niente codici ANSI quando l'output non e' un terminale (redirect su file,
  pipe, suite di test) o quando `NO_COLOR` e' impostata: un log su file non
  deve contenere ESC.
- Solo caratteri che `chcp 65001` (lo impostano tutti i `.bat`) renderizza:
  ``═ ║ ╔ ╗ ╚ ╝ ╠ ╣ │ ├ ┤ └ •``, piu' il pallino ``•`` dei dettagli.

Nessuna dipendenza: il tema e' puro testo.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

LARGHEZZA = 66

# Palette ANSI. `colora()` non fa niente quando i colori sono spenti, quindi
# chi chiama non deve sapere che tipo di terminale c'e' sotto. Solo i codici
# che il tema USA davvero: un colore definito e mai usato e' codice morto
# (il guard-rail di test_codice_morto lo segnala, giustamente).
RESET = "\033[0m"
GRASSETTO = "\033[1m"
GRIGIO = "\033[90m"
# Bordo e struttura: lavanda del tema Quarzo (il nome resta CIANO perche'
# molti chiamanti e test lo usano cosi').
CIANO = "\033[95m"
# Titolo del banner: perla luminosa, stacca dal bordo lavanda anche su
# console con palette chiara.
CHIARO = "\033[97m"
# Usati dal formatter del log (config._LivelloColorato) e dagli esiti di
# verifica_pc (colorati solo su terminale, mai nel bundle diagnostico).
VERDE = "\033[32m"
GIALLO = "\033[33m"
ROSSO = "\033[31m"

_VT_RICHIESTO = False
_ANSI = re.compile(r"\033\[[0-9;]*m")


def _abilita_vt_su_windows() -> None:
    """Chiede a Windows il supporto ANSI una volta sola (best effort).

    Senza, i codici ESC comparirebbero come testo (`←[36m`). Se la console non
    li supporta — o non siamo su Windows — non succede niente: si stampa senza
    colore, che e' sempre leggibile.
    """
    global _VT_RICHIESTO
    if _VT_RICHIESTO or os.name != "nt":
        return
    _VT_RICHIESTO = True
    try:
        import ctypes

        # `ctypes.windll` esiste SOLO su Windows: gli accessi Windows-only del
        # progetto passano da una variabile `Any` (stessa convenzione di
        # config._physical_cpus), cosi' il type-check con `--platform linux`
        # non cerca un attributo che su quel sistema non c'e' e non serve un
        # `type: ignore` legato alla piattaforma.
        windows: Any = ctypes
        kernel32 = windows.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        modo = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(modo)) == 0:
            return
        kernel32.SetConsoleMode(handle, modo.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:  # noqa: BLE001 - console esotica: si resta senza colore
        return


def colori_attivi() -> bool:
    """True se ha senso emettere ANSI: terminale vero e `NO_COLOR` assente."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    if not getattr(sys.stdout, "isatty", lambda: False)():
        return False
    _abilita_vt_su_windows()
    return True


def colora(testo: str, *codici: str) -> str:
    """`testo` con i codici ANSI dati, o com'e' se i colori sono spenti."""
    if not codici or not colori_attivi():
        return testo
    return "".join(codici) + testo + RESET


def larghezza_visibile(testo: str) -> int:
    """Lunghezza senza codici ANSI.

    NON CHIAMARE DA `main.py`: e' usato dai test per misurare i bordi del
    riquadro (i codici di colore non occupano colonne).
    """
    return len(_ANSI.sub("", testo))


def link(testo: str, percorso: str | os.PathLike[str]) -> str:
    """Testo cliccabile verso un file nei terminali che supportano OSC 8.

    Windows Terminal, VS Code, iTerm2, kitty e simili trasformano la sequenza
    OSC 8 in un link: dal log si apre il video o la pagina con un clic. Dove
    i colori sono spenti (``NO_COLOR``, output rediretto, pipe) resta il solo
    testo: un log su file non deve contenere escape.
    """
    if not colori_attivi():
        return testo
    try:
        uri = Path(percorso).resolve().as_uri()
    except (OSError, ValueError):
        return testo
    # ESC ] 8 ; parametri ; URI ST  testo  ESC ] 8 ; ; ST   (ST = ESC backslash)
    return f"\033]8;;{uri}\033\\{testo}\033]8;;\033\\"


def _tronca(testo: str, larghezza: int) -> str:
    if larghezza <= 0:
        return ""
    if len(testo) <= larghezza:
        return testo
    return testo[: max(0, larghezza - 1)] + "…"


def _riga_pulita(testo: str) -> str:
    """Testo su UNA riga: un newline o un tab non devono spezzare il riquadro."""
    return re.sub(r"[\r\n\t]+", " ", str(testo)).strip()


def banner(titolo: str, sottotitolo: str = "", dettagli: Sequence[str] = ()) -> str:
    """Riquadro d'apertura: titolo, una riga di contesto, i dettagli.

    Ogni riga e' larga esattamente ``LARGHEZZA`` caratteri VISIBILI (i codici
    di colore non contano) e i dettagli troppo lunghi vengono troncati con
    ``…``: il banner non deve mai andare a capo, altrimenti il riquadro si
    sfascia in un terminale stretto. Anche un newline nel testo viene
    appiattito in uno spazio.

    Struttura a doppio bordo: bordo superiore, titolo (in evidenza),
    sottotitolo, una riga di separazione interna e i dettagli con un pallino
    d'accento. La riga di separazione c'e' solo se ci sono dettagli da separare.
    """
    interno = LARGHEZZA - 4  # "║ " + contenuto + " ║"
    righe = [colora("╔" + "═" * (LARGHEZZA - 2) + "╗", CIANO)]

    def contenuto(testo: str, *codici: str, pallino: bool = False) -> str:
        prefisso = "• " if pallino else ""
        visibile = _tronca(_riga_pulita(testo), interno - len(prefisso))
        # La larghezza si misura sul SOLO testo visibile: il prefisso colorato
        # porta codici ANSI che non occupano colonne.
        riempimento = " " * (interno - len(prefisso) - len(visibile))
        testa = colora("║ ", CIANO) + (colora(prefisso, CIANO) if prefisso else "")
        return testa + colora(visibile, *codici) + riempimento + colora(" ║", CIANO)

    righe.append(contenuto(titolo, GRASSETTO, CHIARO))
    if sottotitolo:
        righe.append(contenuto(sottotitolo, GRIGIO))
    if dettagli:
        righe.append(colora("╠" + "═" * (LARGHEZZA - 2) + "╣", GRIGIO))
        righe.extend(contenuto(dettaglio, GRIGIO, pallino=True) for dettaglio in dettagli)
    righe.append(colora("╚" + "═" * (LARGHEZZA - 2) + "╝", CIANO))
    return "\n".join(righe)


def sezione(titolo: str, *, larghezza: int = LARGHEZZA) -> str:
    """Riga di separazione col titolo: ``══ TITOLO ═════…``.

    Il titolo va in grassetto; con i colori spenti la riga e' esattamente il
    testo di sempre (i test e i log su file non cambiano). Un titolo piu'
    lungo dello spazio disponibile viene troncato con ``…``: la riga resta
    della larghezza chiesta, come il banner.
    """
    titolo = _riga_pulita(titolo)
    spazio_titolo = larghezza - len("══ ") - len(" ")
    if spazio_titolo >= 1 and len(titolo) > spazio_titolo:
        titolo = _tronca(titolo, spazio_titolo)
    testa = f"══ {titolo} "
    coda = "═" * max(0, larghezza - len(testa))
    return colora("══ ", CIANO) + colora(titolo, GRASSETTO, CHIARO) + colora(" " + coda, CIANO)
