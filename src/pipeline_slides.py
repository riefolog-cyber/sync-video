#!/usr/bin/env python3
"""Testo delle slide, ancore spostate e pagine mai discusse (fuori da main.py).

Funzioni pure usate dal flusso (abort, riepilogo, review della run): spezzare
il testo nei riquadri, accorciare i titoli, tokenizzare slide e parlato,
spostare le ancore con ``--slide-offset`` e trovare le pagine che il parlato
non cita mai. Nessuna globale di main: la cache e il log arrivano dagli import.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Collection, Sequence

from chunks import Word
from config import STOPWORDS_ITA, log
from pipeline_report import format_time as _format_time


def _righe_a_capo(testo: str, larghezza: int) -> list[str]:
    """Spezza ``testo`` in righe di al massimo ``larghezza`` caratteri.

    Va a capo sulle parole; una parola sola piu' lunga della riga (un percorso
    di Windows, un URL) viene spezzata a meta' invece di uscire dal riquadro.
    """
    righe: list[str] = []
    for paragrafo in str(testo).splitlines() or [""]:
        resto = paragrafo.strip()
        if not resto:
            righe.append("")
            continue
        while len(resto) > larghezza:
            taglio = resto.rfind(" ", 0, larghezza + 1)
            if taglio <= 0:
                righe.append(resto[:larghezza])
                resto = resto[larghezza:].lstrip()
                continue
            righe.append(resto[:taglio].rstrip())
            resto = resto[taglio + 1 :].lstrip()
        righe.append(resto)
    return righe or [""]


def _short_title(text: str, limit: int = 58) -> str:
    """Titolo leggibile di una pagina: testo su una riga, accorciato a parola."""
    flat = " ".join(str(text or "").split())
    if not flat:
        return "senza testo"
    if len(flat) <= limit:
        return flat
    return flat[:limit].rsplit(" ", 1)[0] + "…"


def _slide_tokens(text: str) -> list[str]:
    """Token lessicali puliti di una slide (minuscoli, >=3 char, no stopwords)."""
    return [
        t
        for t in re.findall(r"[a-zà-ù]+", text.lower())
        if len(t) >= 3 and t not in STOPWORDS_ITA
    ]


def _speech_tokens_in_window(
    words_raw: Sequence[Word], start: float, end: float
) -> list[str]:
    """Token lessicali del parlato nell'intervallo [start, end)."""
    return [
        t
        for w in words_raw
        if start <= w["start"] < end
        for t in re.findall(r"[a-zà-ù]+", w["word"].lower())
        if len(t) >= 3 and t not in STOPWORDS_ITA
    ]


def _token_f1(a: Collection[str], b: Collection[str]) -> float:
    """F1 sull'intersezione degli insiemi di token (0 se disgiunti)."""
    if not a or not b:
        return 0.0
    a_set, b_set = set(a), set(b)
    inter = len(a_set & b_set)
    if inter == 0:
        return 0.0
    precision = inter / len(a_set)
    recall = inter / len(b_set)
    return 2 * precision * recall / (precision + recall)


def _segment_content_verdict(
    speech_tokens: list[str],
    all_slide_tokens: Sequence[list[str]],
    displayed_slide: int,
) -> str:
    """Verdetto di contenuto per un segmento di durata anomala.

    Confronta il parlato del segmento con TUTTE le slide: se la slide più
    simile lessicalmente è quella mostrata -> 'coerente' (durata anomala
    reale: il podcast si è soffermato); se vince una slide DIVERSA ->
    'disallineata' (probabile errore di sincronizzazione); se il segnale è
    troppo debole -> 'incerto' (si conserva l'avviso generico).
    """
    if not speech_tokens or not all_slide_tokens:
        return "incerto"
    scores = [_token_f1(speech_tokens, st) for st in all_slide_tokens]
    best_idx = max(range(len(scores)), key=lambda i: scores[i])
    if scores[best_idx] < 0.10:
        return "incerto"
    if best_idx + 1 == displayed_slide:
        return "coerente"
    return "disallineata"


def _apply_slide_offset(
    anchors: dict[int, float], offset: int, total_slides: int
) -> dict[int, float]:
    """Applica al deck l'offset forzato dall'utente (--slide-offset).

    Serve quando la numerazione parlata e' sfasata in modo sistematico ma
    l'euristica automatica non puo' deciderlo: basta UNA ancora rumorosa per
    rendere gli offset "misti" e far rinunciare alla regola dell'offset
    uniforme. Chi ha visto il video sa qual e' lo sfasamento vero, e questo
    lo applica in modo esatto invece di indovinarlo.

    La slide 1 non e' una transizione (il video parte da 0.0) e le pagine
    fuori dal deck non esistono: meglio un confine stimato dal contenuto che
    un vincolo su una pagina sbagliata.
    """
    if offset == 0:
        return dict(anchors)
    spostate: dict[int, float] = {}
    for s, tempo in anchors.items():
        target = s + offset
        if target <= 1 or target > total_slides:
            continue
        spostate[target] = tempo
    return spostate


def _offset_targets(
    anchors: dict[int, float],
    offset: int,
    slide_texts: Sequence[str],
    total_slides: int,
) -> list[tuple[int, float, int, str]]:
    """Dove finisce ogni annuncio con l'offset: (parlato, tempo, pagina, titolo).

    L'offset e' una correzione alla cieca: se e' sbagliato lo si scopre solo dal
    video finito (run del 01/11: +1 sembrava giusto e mise Socrate mentre si
    parlava del pendolo). Con pagina e titolo sotto ogni annuncio l'errore si
    legge nel log, senza guardare il video.
    """
    righe: list[tuple[int, float, int, str]] = []
    for s in sorted(anchors):
        target = s + offset
        # Stesso criterio di `_apply_slide_offset`: la pagina 1 non e' una
        # transizione e verrebbe scartata. Loggare "slide 2 -> pagina 1"
        # faceva credere che la correzione fosse stata applicata.
        if not 1 < target <= total_slides:
            continue
        titolo = ""
        if 1 <= target <= len(slide_texts):
            titolo = _short_title(slide_texts[target - 1])
        righe.append((s, float(anchors[s]), target, titolo))
    return righe


def _log_offset_targets(
    anchors: dict[int, float],
    offset: int,
    slide_texts: Sequence[str],
    total_slides: int,
) -> None:
    """Scrive nel log la destinazione di ogni annuncio spostato."""
    righe = _offset_targets(anchors, offset, slide_texts, total_slides)
    if not righe:
        return
    log.info("   [Ancore] Dove finiscono gli annunci con offset %+d:", offset)
    for parlato, tempo, pagina, titolo in righe:
        log.info(
            '      "slide %d" (%s) -> pagina %d: %s',
            parlato,
            _format_time(tempo),
            pagina,
            titolo or "(titolo non letto)",
        )


def _never_discussed_slides(
    slide_texts: Sequence[str],
    words_raw: Sequence[Word],
    window_seconds: float = 45.0,
    step_seconds: float = 15.0,
    min_tokens: int = 8,
    min_similarity: float = 0.20,
    max_ratio: float = 0.65,
) -> list[tuple[int, float]]:
    """Pagine che il parlato non sembra citare mai: (pagina, somiglianza max).

    Il confronto e' con finestre di TUTTO l'audio, non con il segmento della
    pagina: una pagina che nessuno discute non vince mai, pero' resta a schermo
    perche' un'ancora "slide N" le ha dato un tempo (run del 01/11: la pagina
    Socrate, mai nominata, mostrata mentre si parlava del pendolo e di
    Agostino). La soglia e' anche relativa alla mediana del deck: su
    presentazioni concise tutte le pagine stanno basse, e una soglia assoluta
    le segnalerebbe tutte.
    """
    pagine = [set(_slide_tokens(str(t))) for t in slide_texts]
    utili = [i for i, p in enumerate(pagine) if len(p) >= min_tokens]
    if not words_raw or len(utili) < 4:
        return []
    fine = max(float(w["start"]) for w in words_raw) + window_seconds
    # Le finestre sono contigue e sovrapposte: ogni parola cade in poche
    # finestre consecutive. Ogni parola viene tokenizzata UNA volta e messa
    # nelle finestre che la contengono: prima ogni finestra riscannava TUTTE
    # le parole (O(parole x finestre): 320k confronti su un podcast da 20
    # minuti). Stesso risultato, un ordine di grandezza in meno.
    starts: list[float] = []
    t = 0.0
    while t < fine:
        starts.append(t)
        t += step_seconds
    if not starts:
        return []
    finestre: list[set[str]] = [set() for _ in starts]
    for w in words_raw:
        ts = float(w["start"])
        tokens = [
            tok
            for tok in re.findall(r"[a-zà-ù]+", str(w["word"]).lower())
            if len(tok) >= 3 and tok not in STOPWORDS_ITA
        ]
        if not tokens:
            continue
        # Finestre con inizio in (ts - window, ts]: sono consecutive, e le
        # trovo con due ricerche binarie invece di scandire tutte le finestre.
        primo = bisect.bisect_right(starts, ts - window_seconds)
        ultimo = bisect.bisect_right(starts, ts)
        for k in range(primo, ultimo):
            finestre[k].update(tokens)
    punteggi = {
        i: max(_token_f1(pagine[i], w) for w in finestre) for i in utili
    }
    mediana = sorted(punteggi.values())[len(punteggi) // 2]
    soglia = min(min_similarity, max_ratio * mediana)
    return [(i + 1, round(v, 3)) for i, v in sorted(punteggi.items()) if v < soglia]


def _never_discussed_note(
    slide_texts: Sequence[str], words_raw: Sequence[Word], skip_slides: str | None
) -> list[tuple[int, float, str]]:
    """Pagine mai discusse con il titolo, saltando quelle gia' nascoste a video."""
    salta = {
        int(x.strip())
        for x in str(skip_slides or "").split(",")
        if x.strip().isascii() and x.strip().isdigit()
    }
    fuori: list[tuple[int, float, str]] = []
    for pagina, sim in _never_discussed_slides(slide_texts, words_raw):
        if pagina in salta:
            continue
        titolo = ""
        if 1 <= pagina <= len(slide_texts):
            titolo = _short_title(slide_texts[pagina - 1])
        fuori.append((pagina, sim, titolo))
    return fuori
