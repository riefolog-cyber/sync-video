#!/usr/bin/env python3
"""Flusso di sincronizzazione, copertura delle ancore, impronta delle zone
e avvisi sul materiale (P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from chunks import Word
from config import DEFAULT_WHISPER_BEAM_ACCURATE, log
from pipeline_report import format_time as _format_time
from timeline import detect_flow_from_words


def _detect_flow(transcript: str, words: list[Word] | None) -> str | None:
    """
    Auto-rileva il flusso di sincronizzazione dal contenuto della trascrizione.

    Preferisce l'analisi word-level (``detect_flow_from_words``), robusta ai
    numeri in parole ("slide tre" → slide-audio). Se le parole raw non sono
    disponibili, ripiega sulla regex della trascrizione compatta.

    Restituisce:
        "slide-audio" se trova numeri di slide espliciti ("slide 2", "slide tre"...)
        "audio-slide" se trova "blocco successivo" senza numeri di slide
        None se non c'è nessun segnale: l'audio non annuncia le slide, quindi
            non è sincronizzabile e chi chiama interrompe la run
    """
    if words:
        flow = detect_flow_from_words(words)
        if flow:
            return flow
    has_slide_numbers = bool(re.search(r"slide\s*\d+", transcript, re.IGNORECASE))
    has_blocco = bool(re.search(r"blocco\s+succe", transcript, re.IGNORECASE))

    if has_slide_numbers:
        return "slide-audio"
    elif has_blocco:
        return "audio-slide"
    else:
        return None


# Sotto questa durata media per pagina il podcast e' probabilmente troppo
# sintetico: il prompt chiede sezioni da 45-180 secondi, e a 20s per pagina il
# video scorre. L'avviso arriva prima della trascrizione (la fase lunga):
# l'OCR di poche pagine costa un secondo, Whisper costa minuti.
_SECONDI_MINIMI_PER_PAGINA = 30.0



def _avviso_materiale_poco_denso(n_slide: int, durata: float) -> None:
    """Avvisa se il parlato e' poco rispetto alle pagine.

    La durata arriva gia' letta da chi ha aperto l'audio all'inizio della run:
    riaprire lo stesso file solo per `.duration` costava un secondo accesso a
    ffprobe (e su Windows un altro handle sul file), senza nessuna informazione
    in piu'.
    """
    if durata <= 0 or n_slide <= 0:
        return
    per_pagina = durata / n_slide
    if per_pagina < _SECONDI_MINIMI_PER_PAGINA:
        log.warning(
            "   ⚠️  %d pagine in %s: %.0fs per pagina. Le sezioni del podcast "
            "dovrebbero durare 45-180s: cosi' il video scorre. Meglio un "
            "podcast piu' lungo (o meno pagine).",
            n_slide,
            _format_time(durata),
            per_pagina,
        )



def _anchor_coverage_ok(n_anchored: int, total_slides: int, minimum: float) -> bool:
    """True se la copertura delle ancore raggiunge la soglia minima.

    Copertura = ancore trovate / transizioni (slide 2..N). Con una sola slide
    non ci sono transizioni: copertura vacua, sempre ok. Soglia <= 0 disattiva.
    """
    transitions = max(total_slides - 1, 0)
    if transitions <= 0 or minimum <= 0:
        return True
    return n_anchored / transitions >= minimum



def _coverage_gate_fails(
    flow_assumed: bool, n_anchored: int, total_slides: int, minimum: float
) -> bool:
    """True se la soglia di copertura deve FERMARE la run.

    Con il flusso assunto le ancore sono zero per definizione: applicare
    la soglia significherebbe fermarsi sempre, cioe' annullare il
    fallback che esiste apposta per far uscire il video anche senza
    annunci. Il gate esplicito ``--require-full-anchors`` resta attivo,
    perche' li' la scelta di fermarsi e' dell'utente.
    """
    if flow_assumed:
        return False
    return minimum > 0 and not _anchor_coverage_ok(n_anchored, total_slides, minimum)



def _thin_slide_advice() -> str:
    """Rimedio per una slide con durata troppo breve.

    L'unico flusso supportato è slide -> podcast, dove ogni pagina è annunciata:
    il rimedio è ampliare l'audio oppure pronunciare un'ancora esplicita.
    """
    return (
        "amplia l'audio su quei temi oppure fai pronunciare "
        "un'ancora esplicita 'slide N' al momento della transizione"
    )


def _zone_hash(words: Sequence[Word], lo: float, hi: float) -> str:
    """Impronta del CONTENUTO di una zona cieca.

    Due zone con lo stesso contenuto (stesse parole, stessi tempi) sono la
    stessa zona: ritrascriverla darebbe lo stesso risultato. L'impronta
    cambia se cambia una parola o un tempo, e in quel caso la zona va
    ritrascritta davvero.
    """
    dentro = [
        f"{w['word']}@{float(w['start']):.2f}"
        for w in words
        if lo <= float(w["start"]) <= hi
    ]
    return hashlib.sha1(
        ("|".join(dentro) + f"@{lo:.1f}-{hi:.1f}").encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:16]


def _recovery_attempts_note(recovered: list[int], accurate_beam_tried: bool) -> str:
    """Cosa è già stato tentato per riparare le ancore, in una riga.

    Il gate di copertura e l'avviso finale accusano l'audio ("poche slide
    annunciate, conviene rigenerare il podcast"): da quando il recupero delle
    zone cieche e la decodifica accurata arrivano PRIMA, quell'accusa deve dire
    anche cosa è stato provato. Altrimenti il consiglio è sbagliato due volte:
    la riparazione può semplicemente non essere bastata (e allora rigenerare
    l'audio è davvero l'unica strada), oppure non è stata applicabile.

    Vuota se non si è tentato niente: lì l'avviso resta quello di sempre.
    """
    if not recovered and not accurate_beam_tried:
        return ""
    tentativi: list[str] = []
    dettaglio = (
        ", ".join(f"slide {s}" for s in recovered) + " recuperate"
        if recovered
        else "nessuna ancora recuperata"
    )
    tentativi.append(f"ritrascrizione mirata delle zone cieche ({dettaglio})")
    if accurate_beam_tried:
        tentativi.append(f"decodifica accurata dell'audio intero (beam {DEFAULT_WHISPER_BEAM_ACCURATE})")
    return "\n   Già tentato prima di arrivare qui: " + " e ".join(tentativi) + ".\n"
