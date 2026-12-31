#!/usr/bin/env python3
"""Verifica del video, anteprime delle slide, diagnosi delle durate e report
(P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from chunks import Word
from config import log
from pipeline_floor import _FLOOR_TOLERANCE_SECONDS
from pipeline_report import SCHEMA_REPORT
from pipeline_slides import (
    _segment_content_verdict,
    _slide_tokens,
    _speech_tokens_in_window,
)
from semantic_sync import SemanticOptions, repair_segments_from_frames_from_words


def _slide_files_per_verifica(
    slide_ids: Sequence[int], slide_files_allineati: Sequence[str]
) -> list[str]:
    """Referenze per il controllo frame indicizzate dal NUMERO di slide.

    `frame_consistency_check` vuole l'indice 0 = slide 1, ma con
    `--skip-slides` la lista `slide_files` e' riallineata alla sequenza
    MOSTRATA. Passare la lista grezza faceva costruire le immagini di
    riferimento con il canvas della slide saltata (piu' larga), e ogni
    segmento corretto veniva segnalato come mismatch.
    """
    mostrati = {
        int(s): f for s, f in zip(slide_ids, slide_files_allineati, strict=False)
    }
    if not mostrati:
        return list(slide_files_allineati)
    risultato: list[str] = []
    primo = min(mostrati)
    ultimo: int | None = None
    for numero in range(1, max(mostrati) + 1):
        if numero in mostrati:
            risultato.append(mostrati[numero])
            ultimo = numero
            continue
        # Una slide non mostrata e' sostituita nel video dalla precedente
        # valida: usare la sua stessa PNG come riferimento non cambia il canvas.
        risultato.append(mostrati[ultimo if ultimo is not None else primo])
    return risultato


# Tetto alle anteprime nella pagina: il riepilogo si apre offline e viaggia per
# email; con 100 slide a piena risoluzione sarebbe un file da decine di MB.
ANTEPRIMA_LARGHEZZA = 160
ANTEPRIME_MAX_BYTE = 400_000
ANTEPRIME_MAX_SLIDE = 40
# Oltre questi pixel una slide non e' un'immagine di presentazione ma un
# possibile "decompression bomb" (un PNG che si apre in decine di MB di
# memoria): si salta PRIMA di convertirla, leggendo solo l'intestazione.
ANTEPRIME_MAX_PIXEL = 60_000_000



def _firme_slide(
    slide_files: Sequence[str], slide_ids: Sequence[int]
) -> dict[str, list[int]]:
    """Firma (byte, mtime_ns) di ogni slide: dice se l'anteprima in cache vale.

    La cache ``anteprime_slide`` conserva anche queste firme: se il file non e'
    cambiato l'anteprima si riusa invece di riaprire e ricodificare l'immagine.
    """
    firme: dict[str, list[int]] = {}
    for percorso, numero in zip(slide_files, slide_ids, strict=False):
        try:
            info = Path(percorso).stat()
        except OSError:
            continue
        firme[str(int(numero))] = [int(info.st_size), int(info.st_mtime_ns)]
    return firme



def _riusabili_da_cache(dati: object) -> dict[str, tuple[int, int, str]]:
    """Anteprime riusabili lette dalla cache ``anteprime_slide``.

    La cache e' un file su disco: ogni campo si valida prima di usarlo. Una
    forma vecchia o corrotta (manca ``fonti``, firma non numerica, dato non
    ``data:image/``) si ignora del tutto e si ricalcola, senza far fallire la
    run. La firma e' ``(byte, mtime_ns)`` del file della slide.
    """
    if not isinstance(dati, Mapping):
        return {}
    mini = dati.get("anteprime")
    fonti = dati.get("fonti")
    if not isinstance(mini, Mapping) or not isinstance(fonti, Mapping):
        return {}
    riusabili: dict[str, tuple[int, int, str]] = {}
    for chiave, firma in fonti.items():
        dato = mini.get(chiave)
        if (
            isinstance(dato, str)
            and dato.startswith("data:image/")
            and isinstance(firma, list)
            and len(firma) == 2
            and all(
                isinstance(valore, int) and not isinstance(valore, bool)
                for valore in firma
            )
        ):
            riusabili[str(chiave)] = (firma[0], firma[1], dato)
    return riusabili


def _anteprime_slide(
    slide_files: Sequence[str],
    slide_ids: Sequence[int],
    *,
    larghezza: int = ANTEPRIMA_LARGHEZZA,
    max_byte: int = ANTEPRIME_MAX_BYTE,
    max_slide: int = ANTEPRIME_MAX_SLIDE,
    riusabili: Mapping[str, tuple[int, int, str]] | None = None,
) -> dict[int, str]:
    """Anteprime JPEG in data URI per numero di slide (best-effort, con tetto).

    Servono alla pagina del riepilogo per far VEDERE la slide di ogni riga
    della timeline: con i soli numeri bisogna aprire il video per capire se la
    sequenza e' quella giusta. Restano dentro l'HTML (nessun file esterno: la
    CSP ammette ``img-src data:``), quindi si limitano in larghezza, in numero
    e in peso totale: oltre i tetti le slide successive restano senza
    anteprima. Una slide illeggibile si salta, un errore qui non ferma mai
    la run.

    ``riusabili``: anteprime gia' calcolate dalla run precedente, per chiave
    ``str(slide)`` e firma ``(byte, mtime_ns, data_uri)``. Con la stessa firma
    (file invariato) il data URI si riusa tale e quale, senza riaprire
    l'immagine; firma diversa o assente si ricalcola.
    """
    try:
        import base64
        import io

        from PIL import Image
    except Exception:  # noqa: BLE001 - anteprime: mai fatali
        return {}
    fuori: dict[int, str] = {}
    usati = 0
    for percorso, numero_slide in zip(slide_files, slide_ids, strict=False):
        if len(fuori) >= max_slide:
            break
        numero = int(numero_slide)
        try:
            info = Path(percorso).stat()
            firma: tuple[int, int] | None = (int(info.st_size), int(info.st_mtime_ns))
        except OSError:
            firma = None
        riuso = (riusabili or {}).get(str(numero))
        if firma is not None and riuso is not None and (riuso[0], riuso[1]) == firma:
            if usati + len(riuso[2]) > max_byte:
                break
            fuori[numero] = riuso[2]
            usati += len(riuso[2])
            continue
        try:
            with Image.open(percorso) as img:
                if img.width * img.height > ANTEPRIME_MAX_PIXEL:
                    continue
                ridotta = img.convert("RGB")
                ridotta.thumbnail((larghezza, larghezza))
                buffer = io.BytesIO()
                ridotta.save(buffer, format="JPEG", quality=60, optimize=True)
        except Exception:  # noqa: BLE001 - una slide rotta si salta
            continue
        dato = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        if usati + len(dato) > max_byte:
            break
        fuori[numero] = dato
        usati += len(dato)
    return fuori


def _repair_durations_from_frames(
    durations: Sequence[float],
    slide_ids: Sequence[int],
    mismatches: Sequence[dict[str, object]],
    words_raw: Sequence[Word],
    slide_texts: Sequence[str],
    options: SemanticOptions,
    anchors: Mapping[int, float] | None = None,
) -> tuple[list[float], list[dict[str, object]]] | None:
    """Riposiziona i confini segnalati dal controllo del video.

    Il mismatch dice quale slide è davvero a schermo in un istante preciso: il
    nuovo confine viene cercato dal motore embedding nella sola direzione
    indicata dall'evidenza (vedi
    ``semantic_sync.repair_segments_from_frame_mismatches``). La sequenza delle
    slide mostrate NON cambia: cambiano solo le durate, quindi il video si
    rigenera dagli stessi file immagine e l'audio resta allineato.

    Returns:
        ``(durate, spostamenti applicati)``, oppure None se non c'è nulla da
        spostare (in quel caso resta valido il video già generato).
    """
    start = 0.0
    segments: list[dict[str, float | int]] = []
    for slide, d in zip(slide_ids, durations, strict=True):
        segments.append({"slide": int(slide), "start": start, "end": start + float(d)})
        start += float(d)
    repaired, applied = repair_segments_from_frames_from_words(
        segments,
        mismatches,
        list(words_raw),
        list(slide_texts),
        options,
        anchors=anchors,
    )
    if not applied or len(repaired) != len(segments):
        return None
    new_durations = [float(seg["end"]) - float(seg["start"]) for seg in repaired]
    if any(d <= 0.0 for d in new_durations):
        log.warning(
            "   [Riparazione] Durate non valide dopo lo spostamento: "
            "riparazione annullata (resta il video già generato)."
        )
        return None
    delta_total = sum(new_durations) - sum(float(d) for d in durations)
    if abs(delta_total) > 1.0:
        log.warning(
            "   [Riparazione] La durata totale cambierebbe di %.1fs: "
            "riparazione annullata.",
            delta_total,
        )
        return None
    return new_durations, applied



# Sotto questa durata una slide è "al minimo" per costruzione, non per misura:
# il pavimento anti-flicker non può scendere sotto `min_slide_seconds` (8s) se
# non è incastrata fra due ancore. Le durate che nascono dal pavimento sono
# scelte di leggibilità, quindi non sono anomalie da attribuire all'allineamento:
# senza questa tolleranza la soglia "breve" (0.25 * mediana) e il pavimento (8s)
# si toccano e la stessa slide veniva segnalata o no a seconda di 0.05s di
# arrotondamento (run del 25/09: slide 6/12/13 a 8.0s flaggate, slide 11 a
# 8.1s no). Il confronto usa la stessa tolleranza del pavimento, così le due
# soglie non possono più contraddirsi.


def _find_anomalous_durations(
    durations: Sequence[float],
    slide_ids: Sequence[int],
    long_ratio: float = 3.0,
    short_ratio: float = 0.25,
    min_seconds: float = 0.0,
) -> list[tuple[int, int, float]]:
    """Segmenti con durata molto fuori dalla mediana delle altre (possibile
    errore di sincronizzazione).

    Returns: lista di triple ``(posizione, slide, durata)``.

    La POSIZIONE è parte del risultato perché la stessa slide può comparire più
    volte nella sequenza mostrata (es. con --skip-slides): restituire solo il numero
    di slide renderebbe indistinguibili due sue occorrenze, e chi consuma il
    risultato non potrebbe più sapere quale finestra temporale guardare. Il
    chiamante storico riceveva coppie ``(slide, durata)``: per compatibilità i
    test e i log continuano a usare i primi due campi.

    ``min_seconds`` è il pavimento anti-flicker in vigore. Una slide ferma a
    quel pavimento non è un errore di allineamento: la sua durata è una scelta
    di leggibilità, non una misura del parlato, quindi viene esclusa. Senza
    questa esclusione la soglia "breve" (0.25 * mediana) e il pavimento si
    toccano e la stessa durata veniva dichiarata anomala o no a seconda di
    0.05s (run del 25/09: 8.0s flaggata, 8.1s no). Passare 0.0 (o non
    passarlo) conserva il comportamento storico.
    """
    if len(durations) < 3:
        return []
    # Il pavimento esclude solo le durate che il pavimento ha CONCESSO, cioè
    # quelle che stanno sul minimo. Una durata SOTTO il minimo è il caso
    # opposto: il pavimento non è riuscito a salvarla (incastrata fra due
    # ancore pronunciate) ed è proprio l'anomalia che va segnalata.
    at_floor = min_seconds + _FLOOR_TOLERANCE_SECONDS if min_seconds > 0 else 0.0
    ordered = sorted(durations)
    n = len(ordered)
    median = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2
    if median <= 0:
        return []
    return [
        (pos, int(s), float(d))
        for pos, (s, d) in enumerate(zip(slide_ids, durations, strict=True))
        if d > long_ratio * median
        or (
            d < short_ratio * median
            and (at_floor <= 0.0 or d < at_floor - _FLOOR_TOLERANCE_SECONDS)
        )
    ]


def _validate_anomalous_segments(
    anomalous_positions: Sequence[tuple[int, int, float]],
    slide_texts: Sequence[str],
    words_raw: Sequence[Word],
    durations: Sequence[float],
    *,
    all_slide_tokens: Sequence[list[str]] | None = None,
) -> dict[int, str]:
    """Verifica di contenuto dei segmenti anomali (durata molto fuori mediana).

    Per ogni segmento anomalo estrae il parlato nel suo intervallo temporale e
    lo confronta con l'OCR di tutte le slide (F1 lessicale). Ritorna
    ``{posizione: 'coerente' | 'disallineata' | 'incerto'}`` così l'avviso può
    distinguere un segmento realmente lungo/corto da un allineamento errato.
    La chiave è la POSIZIONE nel video, non il numero di slide: chi legge il
    risultato deve usare la stessa posizione passata qui (vedi
    ``_first_section_verdict``).

    ``anomalous_positions`` sono triple ``(posizione, slide, durata)``: la
    posizione è necessaria perché la stessa slide può comparire più volte nella
    sequenza mostrata (es. con --skip-slides) e gli offset temporali sono posizionali.
    Vedi il commento nel corpo: con il solo numero di slide si leggeva la
    finestra sbagliata.

    ``all_slide_tokens`` evita di tokenizzare le slide due volte nella stessa
    run (il controllo dei segmenti anomali e quello della prima sezione): e'
    il calcolo identico, fatto una volta sola.
    """
    if all_slide_tokens is None:
        all_slide_tokens = [_slide_tokens(t) for t in slide_texts]
    verdicts: dict[int, str] = {}
    offsets = [0.0]
    for d in durations:
        offsets.append(offsets[-1] + d)
    # La stessa slide può comparire più volte nella sequenza mostrata (es.
    # --skip-slides, o una slide richiamata più avanti nella narrazione). Gli
    # offset sono POSIZIONALI, quindi `slide_ids.index(s)` non basta: restituisce
    # la PRIMA occorrenza e il segmento con durata anomala potrebbe essere una
    # delle successive. Misurato: con slide_ids [1,2,1,3] e la seconda occorrenza
    # anomala, il verdetto veniva calcolato sul segmento 0 invece del 2 — la
    # finestra sbagliata, con dentro il parlato di un'altra parte del video, e il
    # verdetto poteva essere "coerente" mentre il segmento vero era
    # "disallineata". Qui si lavora sulle posizioni, non sui valori.
    for pos, s, d in anomalous_positions:
        if pos < 0 or pos >= len(offsets) - 1:
            continue
        start = offsets[pos]
        speech = _speech_tokens_in_window(words_raw, start, start + d)
        verdicts[pos] = _segment_content_verdict(speech, all_slide_tokens, s)
    return verdicts



def _first_section_verdict(
    slide_ids: Sequence[int],
    durations: Sequence[float],
    slide_texts: Sequence[str],
    words_raw: Sequence[Word],
    all_slide_tokens: Sequence[list[str]] | None = None,
) -> str | None:
    """Verdetto di contenuto della PRIMA sezione, se c'è.

    La slide 1 parte a 0.0s: non è una transizione e nessuna ancora la
    vincola, quindi nessun altro controllo la guarda. Il verdetto va letto per
    POSIZIONE (0), non per numero di slide: ``.get(slide_ids[0])`` restituiva
    sempre ``None`` con un deck che parte da 1, e il controllo restava muto
    anche quando il video apriva con la pagina sbagliata.
    """
    if not slide_ids or not durations:
        return None
    return _validate_anomalous_segments(
        [(0, slide_ids[0], durations[0])],
        slide_texts,
        words_raw,
        durations,
        all_slide_tokens=all_slide_tokens,
    ).get(0)



def _build_sync_report(
    durations: Sequence[float],
    slide_ids: Sequence[int],
    total_duration: float,
    verdicts: dict[int, str] | None = None,
    notes: dict[str, object] | None = None,
    versione: str | None = None,
) -> dict[str, object]:
    """Tabella verificabile dei segmenti effettivamente mostrati nel video.

    Una voce per slide con inizio, fine, durata e (solo per i segmenti
    anomali) il verdetto di contenuto. È l'artefatto che rende ispezionabile a
    posteriori cosa è finito a schermo e DOVE la sincronizzazione è sospetta,
    senza rieseguire il pipeline (usato da ``analysis_sync.py`` e dal debug
    manuale).

    ``notes`` aggiunge le scelte fatte dalla run (es. esito della verifica
    frame): segnali che prima finivano solo nei log e che invece devono
    restare sull'artefatto.
    """
    verdicts = verdicts or {}
    start = 0.0
    segments: list[dict[str, object]] = []
    for i, (s, d) in enumerate(zip(slide_ids, durations, strict=True)):
        segment: dict[str, object] = {
            "slide": int(s),
            "start": round(start, 3),
            "end": round(start + float(d), 3),
            "duration": round(float(d), 3),
        }
        verdict = verdicts.get(i) if verdicts else None
        if verdict is not None:
            segment["verdict"] = verdict
        segments.append(segment)
        start += float(d)
    report: dict[str, object] = {
        "schema_report": SCHEMA_REPORT,
        "audio_duration": round(float(total_duration), 3),
        "segments": segments,
    }
    if versione is not None:
        report["versione"] = versione
    if notes:
        report.update(notes)
    return report
