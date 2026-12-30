#!/usr/bin/env python3
"""Flusso di sincronizzazione e recupero delle zone cieche
(P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni: ``from main import X`` continua a
funzionare per tutti i test. ``_resolve_flow`` riceve ``abort`` come parametro,
cosi' il modulo non dipende da ``main.py``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from chunks import Word
from config import (
    DEFAULT_FALLBACK_FLOW,
    DEFAULT_RECOVERY_MAX_ZONE_SHARE,
    DEFAULT_WHISPER_THREADS,
    log,
)
from pipeline_flow import _detect_flow, _zone_hash
from timeline import anchor_gaps, extract_slide_anchors, repetition_loops, tail_recovery_zone
from transcription import (
    Glossario,
    _write_raw_transcript,
    correct_transcript_names,
    retranscribe_zone,
)


def _resolve_flow(
    args: Any,
    transcript: str,
    words: list[Word] | None,
    *,
    abort: Callable[[str], NoReturn],
) -> tuple[str, bool]:
    """Sceglie il flusso di sincronizzazione: manuale, rilevato o assunto.

    Il fallback ESISTE perche' un audio senza annunci non e' un errore:
    il podcast puo' essere stato generato con un altro prompt o essere
    un dibattito libero, ma il parlato parla comunque delle slide.
    Fermare la run prima della sincronizzazione lasciava l'utente senza
    video e senza alternativa, perche' l'unico modo di procedere
    (``--flow``) andava scoperto leggendo l'errore.

    Senza riferimenti riconoscibili si assume ``DEFAULT_FALLBACK_FLOW``
    (con zero ancore nel testo i due flussi estraggono comunque niente,
    e se un'ancora sfuggita al rilevatore c'e' "slide N" e' la piu'
    precisa) e la timeline viene STIMATA dal contenuto.
    ``--require-flow`` ripristina l'interruzione per chi preferisce
    fallire invece di degradare (batch/CI).

    Returns:
        ``(flusso, assunto)``: ``assunto`` e' True solo nel fallback, e
        chi chiama lo usa per non applicare la soglia di copertura
        (con zero ancore fallirebbe sempre, cioe' disattiverebbe il
        fallback stesso).
    """
    if args.flow is not None:
        log.info("   Flusso specificato manualmente: %s", args.flow)
        return args.flow, False

    detected = _detect_flow(transcript, words)
    if detected is not None:
        log.info("   Flusso auto-rilevato: %s (usa --flow per sovrascrivere)", detected)
        return detected, False

    if getattr(args, "require_flow", False):
        abort(
            "Nessun flusso rilevato: nella trascrizione non ci sono "
            "riferimenti riconoscibili ('slide N' per slide-audio, "
            "'blocco successivo' per audio-slide), e con --require-flow la "
            "run si ferma. Rigenera l'audio annunciando le slide "
            "('Passiamo alla slide N', vedi PROMPT_PRESENTAZIONE "
            "(PREDEFINITO).md), oppure togli --require-flow per procedere "
            "con la timeline stimata."
        )

    log.warning(
        "\n   [Avviso] Nessun riferimento alle slide nella trascrizione "
        "('slide N' / 'blocco successivo').\n"
        "   Procedo comunque in modalita' stimata (flusso assunto: %s): "
        "senza ancore i confini delle slide li decide il CONTENUTO del "
        "parlato, non gli annunci.\n"
        "   Il video esce; la precisione dei confini e' quella che l'audio "
        "permette. Per confini esatti rigenera il podcast annunciando le "
        "slide (vedi PROMPT_PRESENTAZIONE (PREDEFINITO).md); per "
        "fermarti invece di procedere usa --require-flow.",
        DEFAULT_FALLBACK_FLOW,
    )
    return DEFAULT_FALLBACK_FLOW, True


class ZoneRecovery(NamedTuple):
    """Esito di una passata di recupero delle zone cieche.

    ``skipped`` dice che le zone non sono state ritrascritte perché coprivano
    troppo audio: chi chiama DEVE poterlo distinguere da "ritrascritte e non ha
    trovato niente", perché nel primo caso il rimedio è ancora da fare.

    ``tried`` sono le impronte delle zone tentate (anche quelle saltate perché
    il contenuto non è cambiato): senza questo registro ogni run ritrascrive
    le stesse zone (~25s l'una) per trovare, di nuovo, niente.
    """

    words: list[Word]
    anchors: dict[int, float]
    seconds: float
    recovered: list[int]
    skipped: bool
    tried: list[str]


def _recover_anchor_zones(
    words: list[Word],
    flow_anchors: dict[int, float],
    total_slides: int,
    total_duration: float,
    audio_path: Path,
    args: Any,
    flow: str,
    max_zone_share: float | None = DEFAULT_RECOVERY_MAX_ZONE_SHARE,
    zones_tentate: Sequence[str] = (),
    *,
    vocabolario_nomi: dict[str, int] | None = None,
    correzioni_nomi: list[str] | None = None,
    glossario: Glossario | None = None,
) -> ZoneRecovery:
    """Ritrascrive le zone cieche e restituisce le ancore che ne tornano.

    Il beam veloce mangia intere frasi nelle zone difficili ("la c' la c'..."
    invece di "Passiamo alla slide 3", run del 13/10): l'ancora non è storpiata,
    è distrutta, e nessuna mappa di varianti può recuperarla. Si ritrascrive SOLO
    la zona col beam accurato, e le zone si localizzano con quello che le ancore
    già dicono (tre indizi, tutti deterministici):

    - ``anchor_gaps``: un buco sequenziale fra due ancore (serve la coppia);
    - ``repetition_loops``: un ciclo ripetuto, che distrugge il testo anche
      senza lasciare un buco nella sequenza;
    - ``tail_recovery_zone``: la coda, dove a destra c'è solo la fine dell'audio
      e nessuna ancora può delimitare niente.

    Le zone si fondono prima di ritrascrivere (una passata sola dove si
    sovrappongono: il loop di una zona di coda non si paga due volte) e le parole
    nuove sostituiscono quelle vecchie dentro la zona. La sincronizzazione a
    valle usa ``words_raw``, quindi beneficia anche lei.

    Cosa NON promette: che l'annuncio ci sia. Una zona è un'IPOTESI su dove può
    stare, e il log la dichiara; se dentro non c'è nessuna menzione, si è speso
    tempo e nient'altro. Il costo lo conta il chiamante (i secondi tornano qui).

    Cosa NON fa, e lo dice: quando le zone coprono più di ``max_zone_share``
    dell'audio, non è più un recupero mirato. Succede con poche ancore lontane
    fra loro, ed è il caso in cui la decodifica accurata dell'audio intero è
    comunque in arrivo: ritagliare i pezzi costerebbe quasi come decodificare
    tutto, e in più senza il confronto fra le due trascrizioni. Lì il recupero si
    salta (0 secondi spesi) e il passo successivo fa il suo lavoro. Con
    ``max_zone_share=None`` il vincolo è disattivo e le zone si ritrascrivono
    sempre.

    Args:
        words: parole della trascrizione corrente (veloce, o accurata).
        flow_anchors: ``{slide: tempo}`` delle ancore già note.
        total_slides: slide del deck.
        total_duration: durata dell'audio (nessuna zona esce da lì).
        audio_path: audio da cui ritagliare le zone.
        args: argomenti della run (modello e lingua della ritrascrizione).
        flow: flusso rilevato: le ancore si rileggono con la stessa grammatica.
        max_zone_share: quota massima di audio copribile dalle zone (vedi sopra),
            oppure None per ritrascrivere sempre.
        zones_tentate: impronte delle zone gia' ritrascritte in una run
            precedente. Una zona con lo STESSO contenuto viene saltata: il
            risultato sarebbe lo stesso (e costerebbe ~25s).
        vocabolario_nomi: nomi propri del deck, calcolati UNA volta dalla run.
            Anche le zone ritrascritte vanno trattate come la trascrizione
            veloce e quella accurata, altrimenti un nome corretto nei primi
            minuti resta storpiato proprio nel punto in cui serve a trovare
            un'ancora.
        correzioni_nomi: lista condivisa in cui annotare le correzioni fatte
            (finisce nel report: si vede COSA e' stato cambiato).

    Returns:
        Uno ``ZoneRecovery``: le parole ricucite, le ancore complete, il tempo
        speso a ritrascrivere, le slide la cui ancora esiste solo grazie a questa
        passata (in ordine crescente) e se il recupero è stato saltato per quota.
    """
    zone_anchor = [(lo, hi) for _, lo, hi in anchor_gaps(flow_anchors, total_slides)]
    zone_loop = [(max(0.0, lo), min(total_duration, hi)) for lo, hi in repetition_loops(words)]
    zone_tail = tail_recovery_zone(flow_anchors, total_slides, total_duration)
    tutte = sorted(
        zone_anchor
        + [z for z in zone_loop if z[1] > z[0]]
        + ([(zone_tail[1], zone_tail[2])] if zone_tail else [])
    )
    fuse: list[list[float]] = []
    for lo, hi in tutte:
        if fuse and lo <= fuse[-1][1] + 1.0:
            fuse[-1][1] = max(fuse[-1][1], hi)
        else:
            fuse.append([lo, hi])
    coperta = sum(hi - lo for lo, hi in fuse)
    if (
        max_zone_share is not None
        and total_duration > 0
        and fuse
        and coperta / total_duration > max_zone_share
    ):
        log.info(
            "   [Gap] Le zone cieche coprono %s dell'audio (%d zone): non è più una "
            "ritrascrizione mirata, quindi non la faccio: il testo lo rifà per "
            "intero la decodifica accurata, in un passaggio solo.",
            f"{coperta / total_duration:.0%}",
            len(fuse),
        )
        return ZoneRecovery(words, dict(flow_anchors), 0.0, [], True, list(zones_tentate))

    # Le zone gia' ritrascritte con lo STESSO contenuto non si rifanno: il
    # risultato sarebbe lo stesso (misurato: ~25s l'una, a ogni run). L'impronta
    # e' del CONTENUTO, non dei limiti: se una parola e' cambiata la zona
    # cambia e va ritrascritta davvero.
    tentate = set(zones_tentate)
    da_fare: list[tuple[float, float]] = []
    impronte: list[str] = []
    impronte_per_zona: dict[tuple[float, float], str] = {}
    for lo, hi in fuse:
        impronta = _zone_hash(words, lo, hi)
        impronte_per_zona[(lo, hi)] = impronta
        # Solo le zone gia' riuscite restano "tentate": un futuro retry
        # deve poter riprovare quelle fallite (ffmpeg/model manager).
        if impronta in tentate:
            impronte.append(impronta)
            log.info(
                "   [Gap] Zona %.1f-%.1fs gia' ritrascritta con lo stesso "
                "contenuto: la salto (risparmio ~25s, risultato identico).",
                lo,
                hi,
            )
            continue
        da_fare.append((lo, hi))

    def _fusa(lo: float, hi: float) -> tuple[float, float]:
        """La zona fused che contiene questa zona (per i log)."""
        for flo, fhi in fuse:
            if lo >= flo - 1.0 and hi <= fhi + 1.0:
                return flo, fhi
        return lo, hi

    _da_fare = set(da_fare)
    for mancanti, lo, hi in anchor_gaps(flow_anchors, total_slides):
        if _fusa(lo, hi) not in _da_fare:
            continue
        log.info(
            "   [Gap] Slide %s senza ancora tra due ancore (%.1f-%.1fs): "
            "ritrascrivo la zona col beam accurato...",
            ", ".join(str(s) for s in mancanti),
            lo,
            hi,
        )
    for lo, hi in zone_loop:
        if _fusa(lo, hi) not in _da_fare:
            continue
        log.info(
            "   [Gap] Testo inaffidabile (loop %.1f-%.1fs): ritrascrivo la zona col beam accurato...",
            lo,
            hi,
        )
    if zone_tail and _fusa(zone_tail[1], zone_tail[2]) in _da_fare:
        log.info(
            "   [Gap] Coda senza ancora a destra (%s): ritrascrivo %.1f-%.1fs "
            "per cercarne l'annuncio col beam accurato...",
            ", ".join(f"slide {s}" for s in zone_tail[0]),
            zone_tail[1],
            zone_tail[2],
        )
    seconds = 0.0
    for lo, hi in da_fare:
        t0 = time.time()
        nuove = retranscribe_zone(
            audio_path,
            lo,
            hi,
            model_size=args.whisper_model,
            language=args.lang,
            # Stesso budget della decodifica principale. Senza questo argomento
            # faster-whisper sceglie da solo e su questa macchina il default si
            # comporta come 4 thread: la zona del run del 15/10 (220s) pagava
            # ~28% in piu' del necessario, e le zone sono la fase che decodifica
            # piu' volte (misurato: 32.6s -> 24.7s, testo identico).
            cpu_threads=DEFAULT_WHISPER_THREADS,
        )
        seconds += time.time() - t0
        if not nuove:
            continue  # fallimento transiente: NON segnare la zona come tentata
        impronte.append(impronte_per_zona[(lo, hi)])
        nuove = correct_transcript_names(
            nuove, vocabolario_nomi, correzioni_nomi, glossario=glossario
        )
        words = sorted(
            [w for w in words if not (lo <= float(w["start"]) <= hi)] + nuove,
            key=lambda w: float(w["start"]),
        )
        _write_raw_transcript(words, audio_path)
    dopo = extract_slide_anchors(words, total_slides, flow) if words else {}
    recuperate = sorted(s for s in dopo if s not in flow_anchors)
    if recuperate:
        log.info(
            "   [Gap] Ancore recuperate dalla ritrascrizione mirata: %s.",
            ", ".join(f"slide {s} a {dopo[s]:.1f}s" for s in recuperate),
        )
    return ZoneRecovery(
        words,
        {**flow_anchors, **{s: dopo[s] for s in recuperate}},
        seconds,
        recuperate,
        False,
        impronte,
    )


def _deferred_zone_recovery(
    words: list[Word],
    flow_anchors: dict[int, float],
    total_slides: int,
    total_duration: float,
    audio_path: Path,
    args: Any,
    flow: str,
    zones_tentate: Sequence[str] = (),
    *,
    vocabolario_nomi: dict[str, int] | None = None,
    correzioni_nomi: list[str] | None = None,
    glossario: Glossario | None = None,
) -> ZoneRecovery:
    """Il recupero delle zone cieche rifatto quando era stato differito.

    Il recupero si salta quando le zone coprono quasi tutto l'audio, perché lì
    la decodifica accurata dell'audio intero è già decisa ed è la stessa cosa
    pagata meglio. Se però il confronto SCARTA la decodifica accurata, quel
    rimedio differito diventa l'ultimo che resta prima del gate: senza rifarlo,
    una run che ha pagato — e buttato — la decodifica intera resterebbe con meno
    ancore di quante ne avrebbe avute senza pagarla.

    Qui il vincolo di quota è disattivato di proposito: la decisione è già stata
    presa, e queste zone sono l'unica cosa che è rimasta da provare.
    """
    log.info(
        "   [Gap] La decodifica accurata è stata scartata: recupero adesso le zone "
        "cieche che avevo differito."
    )
    return _recover_anchor_zones(
        words,
        flow_anchors,
        total_slides,
        total_duration,
        audio_path,
        args,
        flow,
        max_zone_share=None,
        zones_tentate=zones_tentate,
        vocabolario_nomi=vocabolario_nomi,
        correzioni_nomi=correzioni_nomi,
        glossario=glossario,
    )
