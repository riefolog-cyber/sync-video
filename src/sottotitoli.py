#!/usr/bin/env python3
"""Sottotitoli e capitoli ricavati dalla trascrizione e dalla timeline.

Sono due file di testo accanto al video, senza dipendenze e senza rete:

- ``<video>.srt``: i sottotitoli, raggruppando le parole gia' trascritte in
  didascalie corte (pausa, punteggiatura, lunghezza massima);
- ``<video>.capitoli.txt``: i capitoli nel formato che accettano YouTube e i
  lettori comuni (``MM:SS Titolo``), uno per cambio di slide.

Non modificano il video: se il file non si puo' scrivere, chi chiama avvisa e
la run resta valida.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

MAX_CARATTERI_RIGA = 84
MAX_DURATA_DIDASCALIA = 6.0
PAUSA_SECONDI = 0.8

# Parole che si attaccano alla precedente senza spazio (punteggiatura chiusa).
_ATTACCATE = frozenset({".", ",", ";", ":", "!", "?", ")", "]", "}", "%", "»", '"'})


def _numero(valore: object) -> float | None:
    """Secondo finito e non negativo, oppure None se il dato e' sporco."""
    if isinstance(valore, bool):
        return None
    try:
        numero = float(valore)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numero) or numero < 0.0:
        return None
    return numero


def _parole_pulite(words: Sequence[Mapping[str, Any]]) -> list[tuple[float, float, str]]:
    """(inizio, fine, testo) per ogni parola utilizzabile, in ordine di tempo.

    Whisper mette spesso lo spazio iniziale nelle parole; qui si conserva il
    testo grezzo (senza newline) e si calcola la fine dal timestamp della
    parola stessa, se c'e', altrimenti dalla parola successiva.
    """
    grezze: list[tuple[float, float | None, str]] = []
    for w in words:
        if not isinstance(w, Mapping):
            continue
        testo = " ".join(str(w.get("word", "")).split())
        if not testo:
            continue
        inizio = _numero(w.get("start"))
        if inizio is None:
            continue
        fine = _numero(w.get("end"))
        grezze.append((inizio, fine, testo))
    grezze.sort(key=lambda voce: voce[0])
    fuori: list[tuple[float, float, str]] = []
    for i, (inizio, fine, testo) in enumerate(grezze):
        prossimo = grezze[i + 1][0] if i + 1 < len(grezze) else None
        if fine is None or fine <= inizio:
            fine = prossimo if prossimo is not None and prossimo > inizio else inizio + 0.25
        if prossimo is not None and fine > prossimo:
            fine = max(inizio + 0.05, prossimo)
        fuori.append((inizio, fine, testo))
    return fuori


def _incolla(testo: str, pezzo: str) -> str:
    """Aggiunge una parola a ``testo`` rispettando punteggiatura e spazi."""
    if not pezzo:
        return testo
    if not testo:
        return pezzo
    # `_ATTACCATE` contiene solo caratteri singoli: basta il primo.
    if pezzo[0] in _ATTACCATE:
        return testo + pezzo
    return testo + " " + pezzo


def _unisci_parole(parole: Sequence[str]) -> str:
    """Unisce pezzi di parola rispettando punteggiatura e spazio iniziale."""
    testo = ""
    for pezzo in parole:
        testo = _incolla(testo, pezzo)
    return " ".join(testo.split())


def _tempo_srt(secondi: float) -> str:
    """``HH:MM:SS,mmm`` per il formato SubRip."""
    millisecondi = max(0, round(secondi * 1000))
    ore, resto = divmod(millisecondi, 3_600_000)
    minuti, resto = divmod(resto, 60_000)
    sec, ms = divmod(resto, 1000)
    return f"{ore:02d}:{minuti:02d}:{sec:02d},{ms:03d}"


def _tempo_capitolo(secondi: float) -> str:
    """``M:SS`` (o ``H:MM:SS`` oltre l'ora) per i capitoli."""
    interi = max(0, int(secondi))
    ore, resto = divmod(interi, 3600)
    minuti, sec = divmod(resto, 60)
    if ore:
        return f"{ore}:{minuti:02d}:{sec:02d}"
    return f"{minuti:02d}:{sec:02d}"


def didascalie_da_parole(
    words: Sequence[Mapping[str, Any]],
    durata: float | None = None,
) -> list[tuple[float, float, str]]:
    """Raggruppa le parole in didascalie leggibili: (inizio, fine, testo)."""
    parole = _parole_pulite(words)
    if not parole:
        return []
    limite = _numero(durata)
    didascalie: list[tuple[float, float, str]] = []

    def _aggiungi(gruppo: list[tuple[float, float, str]]) -> None:
        if not gruppo:
            return
        inizio = gruppo[0][0]
        fine = max(gruppo[-1][1], inizio + 0.25)
        if limite is not None and limite > 0.0:
            inizio = min(inizio, limite)
            fine = min(max(fine, inizio + 0.05), limite)
        testo = _unisci_parole([p[2] for p in gruppo])
        if testo:
            didascalie.append((inizio, fine, testo))

    gruppo: list[tuple[float, float, str]] = []
    testo_gruppo = ""
    for inizio, fine, testo in parole:
        if gruppo:
            inizio_gruppo = gruppo[0][0]
            fine_gruppo = gruppo[-1][1]
            testo_con = _incolla(testo_gruppo, testo)
            if (
                inizio - fine_gruppo >= PAUSA_SECONDI
                or fine - inizio_gruppo > MAX_DURATA_DIDASCALIA
                or len(testo_con) > MAX_CARATTERI_RIGA
            ):
                _aggiungi(gruppo)
                gruppo = []
                testo_gruppo = ""
            elif testo_gruppo and testo_gruppo[-1] in ".!?" and len(testo_gruppo) >= 20:
                # Fine frase: la didascalia si chiude qui, la prossima riparte.
                gruppo.append((inizio, fine, testo))
                _aggiungi(gruppo)
                gruppo = []
                testo_gruppo = ""
                continue
        gruppo.append((inizio, fine, testo))
        testo_gruppo = _incolla(testo_gruppo, testo)
        # Fine frase raggiunta con questa parola: chiude la didascalia.
        if testo_gruppo and testo_gruppo[-1] in ".!?" and len(testo_gruppo) >= 20:
            _aggiungi(gruppo)
            gruppo = []
            testo_gruppo = ""
    _aggiungi(gruppo)
    return didascalie


def srt_da_parole(
    words: Sequence[Mapping[str, Any]],
    durata: float | None = None,
) -> str:
    """Contenuto completo di un file ``.srt`` (stringa vuota senza parole)."""
    didascalie = didascalie_da_parole(words, durata)
    blocchi: list[str] = []
    for numero, (inizio, fine, testo) in enumerate(didascalie, start=1):
        blocchi.append(f"{numero}\n{_tempo_srt(inizio)} --> {_tempo_srt(fine)}\n{testo}\n")
    return "\n".join(blocchi)


def capitoli_da_segmenti(
    segmenti: Sequence[Mapping[str, Any]],
    titoli: Mapping[int, str] | None = None,
) -> list[tuple[float, str]]:
    """Capitoli del video: (inizio in secondi, titolo) da ``slide``/``start``."""
    titoli = titoli or {}
    capitoli: list[tuple[float, str]] = []
    visti: set[tuple[int, float]] = set()
    for seg in segmenti:
        if not isinstance(seg, Mapping):
            continue
        inizio = _numero(seg.get("start"))
        if inizio is None:
            continue
        try:
            slide = int(seg.get("slide"))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            continue
        if slide <= 0 or (slide, inizio) in visti:
            continue
        visti.add((slide, inizio))
        titolo = " ".join(str(titoli.get(slide, "")).split())
        etichetta = f"Slide {slide}" + (f" — {titolo}" if titolo else "")
        if not capitoli and inizio > 0.05:
            capitoli.append((0.0, "Introduzione"))
        # Con --skip-slides la stessa slide puo' ripetersi in segmenti
        # consecutivi: un capitolo per volta, non uno per segmento.
        if capitoli and capitoli[-1][1] == etichetta:
            continue
        capitoli.append((inizio, etichetta))
    return capitoli


def capitoli_txt(
    segmenti: Sequence[Mapping[str, Any]],
    titoli: Mapping[int, str] | None = None,
) -> str:
    """Testo dei capitoli (formato ``MM:SS Titolo``), pronto per la descrizione."""
    righe = [
        f"{_tempo_capitolo(inizio)} {titolo}"
        for inizio, titolo in capitoli_da_segmenti(segmenti, titoli)
    ]
    return "\n".join(righe) + ("\n" if righe else "")


def nomi_file_accessori(output_path: Path) -> tuple[Path, Path]:
    """I due file accanto al video: ``video.srt`` e ``video.capitoli.txt``."""
    return (
        output_path.with_name(output_path.stem + ".srt"),
        output_path.with_name(output_path.stem + ".capitoli.txt"),
    )
