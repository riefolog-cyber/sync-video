#!/usr/bin/env python3
"""Riepilogo finale in parole semplici (P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import cast

from config import log
from numeri_json import float_sicuro, intero_sicuro, numero_finito
from pipeline_floor import _floor_shortened, _floor_split, _starved_slides
from pipeline_report import format_time as _format_time
from pipeline_report import slide_list_text as _slide_list_text
from pipeline_review import _boundary_doubt_text
from semantic_sync import weak_signal_seen


# =====================================================================
# RIEPILOGO FINALE (helper specifici del report in parole semplici)
# =====================================================================
def _transizioni_senza_ancora(anchors: dict[str, object] | None) -> list[int]:
    """Slide il cui inizio NON è fissato da un'ancora "slide N" pronunciata.

    Sono le transizioni posizionate dal solo contenuto, quindi stimate: è su
    queste che il dubbio di bassa fiducia ha senso. Il report le chiama
    ``unanchored_slides``; se il dato non c'è non si indovina un numero, si
    restituisce lista vuota e il chiamante usa la formulazione senza conteggio.
    """
    if not isinstance(anchors, dict):
        return []
    elencate = anchors.get("unanchored_slides")
    if not isinstance(elencate, list) or not elencate:
        return []
    # Conversione PER ELEMENTO: un valore sporco (None, "abc", Infinity) non
    # deve far credere che la lista fosse vuota, altrimenti il gate
    # `--strict-sync` sulla coda veniva disattivato e il riepilogo diceva
    # l'opposto. Il fallback 0 conserva il fatto "c'e' una slide non ancorata".
    return sorted({intero_sicuro(s, 0) for s in elencate})



def _all_transitions_anchored(anchors: dict[str, object] | None) -> bool:
    """True se OGNI cambio di slide è un'ancora "slide N" pronunciata.

    In quel caso la timeline non è stimata dal contenuto: è la sequenza degli
    annunci dello speaker. Cambia il significato di tutto quello che il motore
    dice — ``avg_z`` non sta misurando i confini, li sta solo confermando — e
    cambia cosa si può chiedere di controllare a mano (niente: non c'è nessuna
    durata stimata).

    Richiede il dato esplicito del report: senza ``anchors`` non si presume,
    perché presumere "tutto ancorato" toglierebbe un dubbio reale su confini
    che nessuno ha pronunciato.
    """
    if not isinstance(anchors, dict):
        return False
    anchored = intero_sicuro(anchors.get("anchored") or 0, 0)
    transitions = intero_sicuro(anchors.get("transitions") or 0, 0)
    # Un valore non numerico/sporco viene trattato come 0 (stessa prudenza di
    # prima: senza dato esplicito non si presume "tutto ancorato").
    return (
        transitions > 0
        and anchored >= transitions
        and not _transizioni_senza_ancora(anchors)
    )


# Sotto questa frazione della durata mediana una slide è "corta" rispetto alle
# altre. Per le slide ANCORATE non significa niente: la loro durata è il tempo
# fra due annunci pronunciati, un fatto. Per quelle STIMATE è il sintomo tipico
# di un confine fuori posto (caso reale 14/10: slide 10 a 63.1s contro una
# mediana di 110.6s, confine arrivato 40s dopo l'annuncio). La soglia è larga
# apposta (0.6, non 0.25 come l'anomalia dura): non deve segnalare una slide un
# po' corta, solo una che sta chiaramente fuori dal gruppo. Misurato su quella
# run: le altre nove durate stanno fra 0.91 e 1.43 volte la mediana, la slide 10
# a 0.57.
_WEAK_ESTIMATE_DURATION_RATIO = 0.6

# Le decisioni del raffinamento dette in parole semplici (il codice dice
# "tenuto: margine dentro il rumore", l'utente deve capire cosa vuol dire).
_DECISION_PHRASES = {
    "tenuto: margine dentro il rumore": (
        "la scelta non è abbastanza netta per fidarsi"
    ),
    "tenuto: vince solo a finestra stretta": (
        "la scelta cambia se si guarda un po' più di parlato attorno"
    ),
    "tenuto: violerebbe un'ancora": (
        "spostarla contrasterebbe un annuncio a voce, che è un punto fermo"
    ),
    "tenuto: il candidato migliore e' al bordo della finestra": (
        "il punto migliore sta ai limiti della zona controllata, quindi il confine vero può essere fuori"
    ),
    "tenuto: sposterebbe oltre meta' finestra": (
        "il candidato migliore è troppo lontano per essere una rifinitura"
    ),
}



def _estimated_boundary_facts(
    durations: Sequence[float],
    slide_ids: Sequence[int],
    estimated: Collection[int],
    refine: Sequence[dict[str, object]],
    floor_report: dict[str, object] | None = None,
    indici: Sequence[int] | None = None,
    ratio: float = _WEAK_ESTIMATE_DURATION_RATIO,
) -> list[dict[str, object]]:
    """Cosa si sa del confine di ogni slide STIMATA: evidenza del contenuto e durata.

    Un confine senza ancora "slide N" è una stima: questa funzione raccoglie, per
    ognuno, se il contenuto lo sostiene (dalla diagnostica del raffinamento:
    ``sigma`` = quanto il candidato migliore batte il confine attuale in unità di
    rumore locale) e se la durata risultante è molto sotto la mediana delle
    altre. Restituisce una voce solo quando c'è qualcosa da dire, così il
    riepilogo non nomina confini che nessuno ha motivo di dubitare.

    Le slide la cui durata è stata GARANTITA, ACCORCIATA o NON SALVATA dal
    pavimento anti-flicker sono escluse: la loro durata è una scelta di
    leggibilità (o il suo fallimento dichiarato altrove), non una misura del
    parlato — senza questa esclusione la stessa slide comparirebbe due volte con
    due spiegazioni diverse.

    Returns:
        Voci ``{slide, duration, median, ratio, sigma, decision}``, in ordine di
        slide.
    """
    if not durations or not estimated:
        return []
    garantite, non_garantite, _ = _floor_split(floor_report)
    esclusi = set(garantite) | set(non_garantite) | set(_floor_shortened(floor_report))
    # Con --skip-slides lo stesso numero compare a piu' posizioni e ci sono
    # piu' voci di refine: la chiave e' l'INDICE del segmento, non il numero
    # della slide, altrimenti la seconda occorrenza copre la prima.
    per_indice: dict[int, dict[str, object]] = {}
    per_slide: dict[int, dict[str, object]] = {}
    for voce in refine:
        if not isinstance(voce, dict):
            continue
        indice_raw = voce.get("indice")
        if indice_raw is not None:
            indice_n = intero_sicuro(indice_raw, -1, stringhe=True)
            if indice_n >= 0:
                per_indice[indice_n] = voce
        # Le vecchie diagnostiche senza "indice" non indicizzano per posizione:
        # restano senza indice e li' si usa il numero slide (comportamento storico).
        # Una diagnosi guidata dall'indice riguarda UNA occorrenza: non puo'
        # essere applicata alle altre con lo stesso numero di slide.
        if indici is None or indice_raw is None:
            slide_n = intero_sicuro(voce.get("slide") or 0, 0, stringhe=True)
            per_slide[slide_n] = voce
    mediana = _median_duration(durations)
    if mediana <= 0:
        return []
    fatti: list[dict[str, object]] = []
    for pos, (slide, durata) in enumerate(zip(slide_ids, durations, strict=True)):
        s = int(slide)
        if s not in estimated or s in esclusi:
            continue
        d = float(durata)
        indice = indici[pos] if indici is not None and pos < len(indici) else None
        # La decisione guidata dall'indice (riparazione frame) prevale su
        # quella per numero slide, ma solo se appartiene ALLA STESSA slide:
        # con --skip-slides un numero puo' comparire piu' volte e l'indice
        # di un'altra occorrenza non puo' descrivere questo confine.
        idx_voce = per_indice.get(intero_sicuro(indice, -1)) if indice is not None else None
        if idx_voce is not None and intero_sicuro(idx_voce.get("slide") or 0, 0, stringhe=True) != s:
            idx_voce = None
        voce = idx_voce or per_slide.get(s, {})
        decisione = str(voce.get("decision") or "")
        sigma_raw = voce.get("sigma")
        sigma = float(cast(float, sigma_raw)) if isinstance(sigma_raw, (int, float)) else None
        debole = (
            decisione.startswith("non valutabile")
            or decisione in _DECISION_PHRASES
            or (sigma is not None and sigma < 1.0)
        )
        corta = d < ratio * mediana
        if not debole and not corta:
            continue
        fatti.append(
            {
                "slide": s,
                "duration": round(d, 1),
                "median": round(mediana, 1),
                "ratio": round(d / mediana, 2),
                "sigma": None if sigma is None else round(sigma, 2),
                "decision": decisione,
            }
        )
    return fatti



def _median_duration(durations: Sequence[float]) -> float:
    """Durata mediana (metà delle slide sopra, metà sotto)."""
    ordered = sorted(float(d) for d in durations)
    n = len(ordered)
    if not n:
        return 0.0
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2



def _weak_estimate_text(f: dict[str, object]) -> str:
    """Frase (in parole semplici) su un confine stimato che non si sostiene."""
    slide = int(cast(int, f["slide"]))
    durata = float(cast(float, f["duration"]))
    mediana = float(cast(float, f["median"]))
    decisione = str(f.get("decision") or "")
    sigma_raw = f.get("sigma")
    sigma = float(cast(float, sigma_raw)) if isinstance(sigma_raw, (int, float)) else None
    pezzi: list[str] = []
    if decisione.startswith("non valutabile"):
        pezzi.append("non si è potuto misurare (" + decisione.split(": ", 1)[-1] + ")")
    elif sigma is not None and sigma < 1.0:
        pezzi.append("il contenuto non la conferma abbastanza")
    elif decisione in _DECISION_PHRASES:
        pezzi.append(_DECISION_PHRASES[decisione])
    if float(cast(float, f.get("ratio") or 1.0)) < 1.0:
        pezzi.append(
            f"la slide dura {_format_time(durata)} contro una media di "
            f"{_format_time(mediana)} delle altre"
        )
    testa = (
        f"L'inizio della slide {slide} non è annunciato a voce: l'ha deciso il "
        "programma"
    )
    if pezzi:
        testa += " — " + "; ".join(pezzi)
    return (
        testa
        + ". Se nel video la slide compare prima o dopo, il punto da guardare è lì."
    )



def _artifact_verified(frame_check: dict[str, object] | None, total_segments: int) -> bool:
    """True se il frame check ha verificato TUTTI i segmenti, senza mismatch.

    È l'unico controllo che gira sull'ARTEFATTO: fiducia del motore, similarità
    e z-score misurano la TIMELINE, che può essere coerente mentre il video è
    sbagliato — o il contrario. Quando il frame check dà il pieno, l'artefatto è
    verificato per quanto riguarda le slide mostrate, e segnalare un dubbio
    "da controllare a mano" sarebbe un falso allarme.

    Il totale è obbligatorio: un frame check PARZIALE (un frame non estratto,
    ffmpeg fallito) non dice niente sui segmenti non guardati, quindi non
    basta che i segmenti controllati siano coerenti.

    Cosa NON dimostra: che ogni confine sia al secondo giusto. Il frame viene
    preso a metà segmento, quindi un errore di posizione uniforme passerebbe
    comunque. Dimostra che ogni segmento mostra la slide che la timeline
    dichiara — che è il difetto che questa verifica nasce per trovare.
    """
    if not isinstance(frame_check, dict) or total_segments <= 0:
        return False
    # Valori sporchi (NaN/inf/stringa/intero enorme) non devono far fallire:
    # il report non e' affidabile, quindi la verifica non e' considerata piena.
    checked = intero_sicuro(frame_check.get("checked") or 0, 0)
    coherent = intero_sicuro(frame_check.get("coherent") or 0, 0)
    mismatches = cast("Sequence[dict[str, object]]", frame_check.get("mismatches") or [])
    return checked >= total_segments and coherent >= checked and not mismatches



def _warn_sync_uncertainty(
    frame_check: dict[str, object] | None = None,
    total_segments: int = 0,
    *,
    all_anchored: bool = False,
) -> None:
    """Avviso nel riepilogo finale se l'ultima sync semantica aveva segnale debole.

    Se il frame check ha verificato tutti i segmenti senza mismatch, l'avviso
    non parte: non è che il motore si sia convinto, è che abbiamo guardato il
    video e le slide sono quelle giuste. La regola vale anche viceversa (frame
    check fallito -> l'avviso del motore basta, aggiunge niente).

    Con ``all_anchored`` (ogni cambio di slide pronunciato dallo speaker) non
    c'è nessuna durata stimata: il segnale debole diventa un limite della
    verifica automatica, non un dubbio sui tempi, e dirlo "le durate sono
    STIMATE" sarebbe falso proprio nel caso in cui le ancore sono complete.
    """
    if not weak_signal_seen():
        return
    if all_anchored:
        log.info(
            "\n   [Il programma non è sicuro, ma i tempi sono certi] Il programma "
            "ha trovato le slide simili tra loro e non è riuscito a confermare "
            "da solo di averle messe nell'ordine giusto. Però ogni cambio di "
            "slide è annunciato a voce dal relatore: nessuna durata è stata "
            "stimata dal contenuto.\n"
            "   %s\n",
            (
                "Il controllo sul video finito ha guardato tutti i pezzi e le "
                "slide mostrate sono quelle attese."
                if _artifact_verified(frame_check, total_segments)
                else "Il video finito non è stato controllato in questa run: "
                "sappiamo dove dovrebbe cambiare ogni slide, non che il file "
                "lo faccia davvero."
            ),
        )
        return
    if _artifact_verified(frame_check, total_segments):
        log.info(
            "\n   [Attenzione, ma il video è stato controllato] Il programma non "
            "era sicuro di dove cambiare slide (le slide si somigliano), però "
            "il video finito è stato controllato: in ogni pezzo compare la "
            "slide attesa.\n"
            "   Alcuni inizi di slide restano però stimati (non sono "
            "annunciati): se un cambio arriva tardi o presto, solo guardandolo "
            "si nota.\n"
        )
        return
    log.warning(
        "\n   [Attenzione] Il programma ha stimato le durate delle slide: il "
        "parlato non segue chiaramente l'ordine della presentazione (o le "
        "slide si somigliano troppo). Se il podcast segue davvero l'ordine "
        "delle slide, il video è giusto; per essere sicuri, fai annunciare le "
        "slide a voce (\"slide 1\", \"slide 2\"...).\n"
        "   Se questo controllo gira in automatico (batch/CI), aggiungi "
        "--require-full-anchors: la run si ferma invece di produrre un video "
        "con durate stimate."
    )



def _log_plain_summary(
    durations: Sequence[float],
    slide_ids: Sequence[int],
    total_duration: float,
    *,
    verdicts: dict[int, str] | None = None,
    frame_check: dict[str, object] | None = None,
    quality: dict[str, float] | None = None,
    repairs: Sequence[dict[str, object]] = (),
    floor_report: dict[str, object] | None = None,
    anchors: dict[str, object] | None = None,
    refine: Sequence[dict[str, object]] = (),
    never_discussed: Sequence[tuple[int, float, str]] = (),
    coda_senza_parole: float = 0.0,
    title: str = "IL VIDEO È PRONTO — COSA C'È DENTRO",
) -> None:
    """Riepilogo finale in parole semplici (quello che l'utente vuole sapere).

    Non sostituisce i log tecnici: li traduce in domande concrete — quante
    slide e quanto durano, se il video finito mostra la slide giusta, cosa è
    stato corretto da solo, cosa conviene controllare a mano. I dubbi sono
    raccolti da TUTTI i segnali della run (verdetto di contenuto, verifica
    frame, fiducia del motore embedding, copertura delle ancore,
    evidenza del raffinamento sui confini stimati) invece che da uno solo.

    L'uscita è divisa in tre blocchi, nell'ordine in cui servono a chi non è
    tecnico: "COSA È CERTO" (verificato sul file o annunciato a voce),
    "COSA NON È CERTO" (stime e punti da guardare) e "COSA HA DECISO IL
    PROGRAMMA" (durate minime, correzioni). Le frasi evitano il gergo del
    codice (ancora, embedding, sigma): la stessa informazione, senza doverla
    tradurre.

    ``refine`` è la diagnostica del raffinamento confini (``refine_diagnostics()``):
    serve a dire, dei confini STIMATI, se il contenuto li sostiene, invece di
    presentarli tutti come misurati.
    """
    verdicts = verdicts or {}
    log.info("\n" + "=" * 70)
    log.info(" %s", title)
    log.info("=" * 70)
    log.info(
        "   %d slide, %s di audio (%.1fs).",
        len(durations),
        _format_time(total_duration),
        total_duration,
    )
    log.info("")
    start = 0.0
    for s, d in zip(slide_ids, durations, strict=True):
        log.info(
            "   slide %2d   da %7s   a %7s   (%s)",
            s,
            _format_time(start),
            _format_time(start + float(d)),
            _format_time(float(d)),
        )
        start += float(d)

    # Quello che l'utente deve capire subito: cosa è stato VERIFICATO (certo),
    # cosa è una STIMA del programma (non certo) e cosa il programma ha deciso da
    # solo. Le tre liste si riempiono qui e si stampano in fondo: la distinzione
    # si vede a colpo d'occhio invece di dipendere dall'ordine dei log.
    certi: list[str] = []
    incerti: list[str] = []
    scelte: list[str] = []

    # --- Il video finito: l'unico controllo che guarda l'artefatto ---
    if frame_check is None:
        incerti.append(
            "Il video finito non è stato controllato: non sappiamo se ogni pezzo "
            "mostra la slide prevista (si controlla con --verify-video)."
        )
    else:
        checked = int(cast("int", frame_check.get("checked") or 0))
        coherent = int(cast("int", frame_check.get("coherent") or 0))
        total = len(durations)
        mismatch_slides = [
            str(m.get("slide"))
            for m in cast("Sequence[dict[str, object]]", frame_check.get("mismatches") or [])
        ]
        if not checked:
            incerti.append(
                "Del video finito non si è potuto controllare nemmeno un pezzo: "
                "non sappiamo se le slide compaiono quando previsto."
            )
        elif coherent < checked:
            sbagliati = checked - coherent
            pezzo = "pezzo" if sbagliati == 1 else "pezzi"
            verbo = "mostra" if sbagliati == 1 else "mostrano"
            incerti.append(
                f"Nel video finito {sbagliati} {pezzo} su {checked} {verbo} la "
                "slide sbagliata"
                + (
                    f" (slide {', '.join(mismatch_slides)})"
                    if mismatch_slides
                    else ""
                )
                + ": guarda i fotogrammi salvati in .cache/verify_frames/."
            )
        else:
            certi.append(
                f"Il video finito è stato controllato: nei {checked} pezzi "
                f"guardati ({checked} su {total}) compare la slide prevista."
            )
        if checked and checked < total:
            # Un frame non estratto viene scartato con un log di DEBUG: senza
            # questa riga "nei 2 pezzi guardati compare la slide prevista" si
            # leggerebbe come se il video fosse stato controllato tutto.
            incerti.append(
                f"Il controllo del video finito è solo parziale: {checked} pezzi "
                f"su {total}. Degli altri non sappiamo se mostrano la slide "
                "prevista."
            )

    # --- Correzioni automatiche (riparazione dei confini) ---
    scelte.extend(
        f"Ha spostato l'inizio della slide {r.get('slide')} da "
        f"{_format_time(float(cast('float', r.get('old_start')) or 0.0))} a "
        f"{_format_time(float(cast('float', r.get('new_start')) or 0.0))}: "
        "il video la mostrava nel momento sbagliato."
        for r in repairs
    )

    # --- Durate garantite dal pavimento anti-flicker ---
    # Non sono misure: sono tempo dato per leggibilità, preso alle slide vicine.
    # Vanno DICHIARATE (l'utente vede "8s" e non sa da dove viene) e tenute
    # fuori dai dubbi: non c'è nulla da correggere, a meno che il pavimento non
    # sia riuscito a salvarle.
    floor_guaranteed, floor_unguaranteed, floor_min = _floor_split(floor_report)
    if floor_guaranteed:
        scelte.append(
            "Per garantire il minimo di "
            f"{floor_min:.0f}s leggibile, il programma è intervenuto sulla durata "
            f"{_slide_list_text(sorted(floor_guaranteed), di=True)}: quella durata "
            "l'ha decisa lui, non viene dal parlato."
        )
    # Le VITTIME del pavimento hanno perso tempo per farne respirare una vicina:
    # anche la loro durata è un effetto dell'anti-flicker, non una misura, quindi
    # va detta. Prima queste slide non comparivano da nessuna parte: non erano
    # né "garantite" né anomale né "thin", cioè erano state alterate in silenzio.
    floor_shortened = _floor_shortened(floor_report)
    if floor_shortened:
        scelte.append(
            "Per dare alle vicine il minimo di lettura, il programma ha accorciato "
            f"la durata {_slide_list_text(sorted(floor_shortened), di=True)}: anche "
            "lì è una scelta, non una misura del parlato."
        )

    # --- Slide "saziate": il sintomo del deck con piu' pagine delle sezioni ---
    # Una slide che il pavimento ha portato al minimo partendo da quasi nulla non
    # e' stata piu' corta perche' il podcast l'ha trattata in fretta: non e'
    # stata trattata affatto. Il tempo per leggerla e' stato preso alle vicine,
    # quindi a video scorre veloce. Prima questo dato finiva solo in una riga
    # informativa e l'utente non aveva modo di capire che il rimedio non fosse
    # "toccare i parametri" ma "rigenerare il deck".
    starved = _starved_slides(floor_report, floor_min)
    if starved:
        incerti.append(
            "Il podcast non parla "
            f"{_slide_list_text(starved, di=True)}: il programma ha messo il "
            f"minimo di {floor_min:.0f}s e nel video scorrono veloci. Per "
            "rimediare, rigenera l'audio chiedendo una sezione per ciascuna "
            "pagina (vedi PROMPT_PRESENTAZIONE (PREDEFINITO).md)."
        )

    # --- Pagine che il parlato non cita mai ---
    # Non e' un dubbio sulla timeline: e' una pagina che il video mostra
    # senza che nessuno la discuta. Run del 01/11: la pagina Socrate restava
    # a schermo per due minuti mentre si parlava del pendolo e di Agostino,
    # e il rimedio (toglierla dal deck) non era deducibile dal riepilogo.
    for _pagina, _sim, _titolo in never_discussed:
        incerti.append(
            f"La pagina {_pagina} («{_titolo}») non viene mai discussa: il "
            f"parlato non la cita in nessun punto (somiglianza {_sim:.2f} su "
            "tutta la registrazione). Se il relatore l'ha saltata, "
            f"--skip-slides {_pagina} la toglie dal video lasciando l'audio com'è."
        )

    # --- Copertura delle ancore: dice COSA la fiducia del motore sta misurando ---
    # Un confine ancorato non è una misura: è il tempo in cui lo speaker ha detto
    # "slide N". Con tutte le transizioni ancorate la qualità del motore non
    # distingue un allineamento corretto da una numerazione parlata sbagliata,
    # quindi il numero va detto insieme alla misura, non al posto suo.
    anchor_info = anchors or {}
    anchored = int(cast("int", anchor_info.get("anchored") or 0))
    transitions = int(cast("int", anchor_info.get("transitions") or 0))
    mapping_suspicious = bool(anchor_info.get("mapping_suspicious", False))
    # Come il contenuto ha contraddetto le ancore: "uniforme" (la numerazione è
    # davvero sfalsata) o "mista" (è il motore che non distingue). Cambia il
    # messaggio, non i tempi.
    _disaccordo = str(anchor_info.get("disaccordo") or "")
    # Offset forzato dall'utente: non e' una correzione del programma,
    # quindi va detto fra le cose certe (i tempi sono annunciati).
    _spoken_offset = int(cast(int, anchor_info.get("spoken_offset") or 0))
    unconfirmed = sorted(
        int(cast("int", u.get("slide") or 0))
        for u in cast("Sequence[dict[str, object]]", anchor_info.get("unconfirmed") or [])
    )
    # Slide il cui inizio NON è fissato da un'ancora pronunciata: è su queste
    # (e solo su queste) che la bassa fiducia del motore diventa un dubbio
    # operativo, perché sono le uniche durate stimate dal contenuto.
    senza_ancora = _transizioni_senza_ancora(anchors)
    all_anchored = _all_transitions_anchored(anchors)
    # I confini stimati che il contenuto non sostiene si calcolano PRIMA di
    # scrivere la copertura delle ancore: così lo stesso dubbio non compare due
    # volte (una in generale, una per slide).
    fatti_stimati = _estimated_boundary_facts(
        durations,
        slide_ids,
        set(senza_ancora),
        refine,
        floor_report=floor_report,
        # Solo le diagnostiche scritte con indice (batch 27+) vanno indicizzate
        # per posizione: le vecchie non hanno "indice" e usano il numero slide.
        indici=(
            list(range(len(durations)))
            if any(isinstance(v, dict) and v.get("indice") is not None for v in refine)
            else None
        ),
    )
    gia_dichiarati = {
        intero_sicuro(f.get("slide") or 0, 0) for f in fatti_stimati
    }
    if _spoken_offset:
        certi.append(
            f"La numerazione parlata è stata spostata di {_spoken_offset:+d} "
            "pagine su tua richiesta (--slide-offset): i cambi di slide restano "
            "quelli annunciati a voce, applicati alla pagina indicata."
        )
    if transitions:
        stimate = transitions - anchored
        if stimate <= 0 and not senza_ancora:
            certi.append(
                "I cambi di slide sono quelli annunciati a voce dal relatore "
                f"({anchored} su {transitions}): non li ha stimati il programma."
            )
        else:
            if anchored > 0 and stimate > 0:
                # Anche in una run mista la parte annunciata è un fatto: si dice
                # in "certo", invece di far sembrare tutto stimato.
                if anchored == 1:
                    certi.append(
                        f"Un cambio di slide su {transitions} è annunciato a voce "
                        "dal relatore: quello è certo."
                    )
                else:
                    certi.append(
                        f"{anchored} cambi di slide su {transitions} sono "
                        "annunciati a voce dal relatore: quelli sono certi."
                    )
            quante = max(stimate, len(senza_ancora))
            elenco = f" ({_slide_list_text(senza_ancora)})" if senza_ancora else ""
            if not (senza_ancora and set(senza_ancora) <= gia_dichiarati):
                if quante == 1:
                    incerti.append(
                        f"Un cambio di slide su {transitions} l'ha posizionato il "
                        "programma in base al contenuto, non un annuncio: è una "
                        f"stima{elenco}."
                    )
                else:
                    incerti.append(
                        f"{quante} cambi di slide su {transitions} li ha "
                        "posizionati il programma in base al contenuto, non un "
                        f"annuncio: sono stime{elenco}."
                    )

    # --- Cosa NON è certo: i dubbi da verificare a mano ---
    misaligned = sorted(
        slide_ids[pos] for pos, v in verdicts.items()
        if v == "disallineata" and pos < len(slide_ids)
    )
    uncertain = sorted(
        slide_ids[pos] for pos, v in verdicts.items()
        if v == "incerto" and pos < len(slide_ids)
        and slide_ids[pos] not in floor_guaranteed
    )
    if floor_unguaranteed:
        incerti.append(
            "Durata sotto il minimo leggibile per "
            f"{_slide_list_text(sorted(floor_unguaranteed))}: il programma non è "
            "riuscito ad allungarla (servirebbe un annuncio 'slide N' in quel "
            "punto o più parlato)."
        )
    if misaligned:
        incerti.append(
            f"Il parlato {_slide_list_text(misaligned, di=True)} somiglia di più "
            "a un'altra slide: guarda quando compare nel video."
        )
    if uncertain:
        incerti.append(
            f"La durata {_slide_list_text(uncertain, di=True)} è anomala e il "
            "contenuto non la conferma: guardala nel video."
        )
    # --- Confini STIMATI che il contenuto non sostiene ---
    # Un confine senza ancora "slide N" non è una misura: è la posizione che
    # l'allineamento ha scelto. Finora il riepilogo li elencava tutti allo stesso
    # modo, quindi una stima non sostenuta era indistinguibile da una che il
    # parlato confermava — il difetto che questo progetto combatte. Qui il
    # raffinamento dice quali confini battono il rumore locale e quali no
    # (``refine_diagnostics``), e la durata dice quanto la slide sta fuori dal
    # gruppo delle altre quando il confine è stimato.
    incerti.extend(_weak_estimate_text(fatto) for fatto in fatti_stimati)
    # --- Contraddizione fra le parole e la timeline dichiarata ---
    # Il parlato annuncia una slide in un momento e il video la mostra in un
    # altro. L'annuncio è il dato più affidabile della catena (le ancore sono
    # l'unico punto 1:1 col parlato), quindi il confine che lo contraddice va
    # guardato — e nessun controllo automatico poteva vederlo, perché il frame
    # check verifica che il video rispetti la timeline DICHIARATA.
    incerti.extend(
        _boundary_doubt_text(item)
        for item in cast("Sequence[dict[str, object]]", anchor_info.get("mentions_off") or [])
    )
    if weak_signal_seen():
        # La fiducia del motore misura la TIMELINE, il frame check misura
        # l'ARTEFATTO: sono due domande diverse e nessuna risponde all'altra.
        # Il frame check può dare il pieno mentre un confine è sbagliato di
        # minuti, perché il frame viene preso a metà segmento e uno spostamento
        # uniforme non lo coglie — è scritto nel docstring di
        # `_artifact_verified`. L'artefatto verificato resta un fatto utile e
        # viene dichiarato come tale, ma non cancella il dubbio sulle durate:
        # altrimenti il riepilogo scriveva "nessuno, la sincronizzazione è
        # risultata solida" tre righe sopra "fiducia del motore: bassa", e il
        # caso reale (7 slide con confusability 100%, confine 1->2 sbagliato di
        # due minuti, 0 ancore) passava dichiarandosi solido.
        # L'artefatto verificato è già dichiarato in "COSA È CERTO" (riga del
        # controllo sul video finito): qui non si ripete.
        # Il dubbio riguarda i confini che NON sono ancorati, e solo quelli:
        # un'ancora "slide N" pronunciata è un fatto, e dichiarare i fatti
        # dubitabili è l'esatto difetto che questo progetto combatte.
        #
        # E se non ci sono confini non ancorati — perché li hanno pronunciati
        # tutti — non c'è nessuna durata stimata da controllare: il segnale
        # debole resta un fatto sulla run (il motore non ha potuto confermare
        # la numerazione da solo) e viene detto nella frase sulla fiducia e
        # nell'avviso "rete di sicurezza", invece di essere travestito da
        # dubbio sui tempi, che qui sarebbe inventato.
        # Se il confine stimato è già stato dichiarato riga per riga
        # (`_estimated_boundary_facts`), non si ripete la stessa cosa in
        # generale: due frasi sullo stesso dubbio sembrano due problemi.
        if senza_ancora and not set(senza_ancora) <= gia_dichiarati:
            incerti.append(
                "Il confronto fra parlato e slide è debole: l'inizio "
                f"{_slide_list_text(senza_ancora, di=True)} non viene da un "
                "annuncio e su una presentazione con pagine simili può cadere "
                "anche a minuti dal punto giusto."
            )
        elif not all_anchored:
            incerti.append(
                "Il confronto fra parlato e slide è debole: le slide si "
                "somigliano troppo fra loro. Guarda a mano dove il parlato "
                "cambia argomento (i cambi annunciati a voce restano esatti)."
            )
    if unconfirmed:
        # Il segnale più insidioso: con quasi tutte le transizioni ancorate, il
        # video può essere perfino rispetto a una numerazione parlata sbagliata,
        # e la sola fiducia del motore non lo distingue.
        if _disaccordo == "mista":
            # Non e' un difetto della numerazione: e' il motore che non
            # distingue le slide. Dirlo cosi' evita di mandare a riguardare un
            # video che i frame hanno gia' verificato.
            incerti.append(
                f"Per {_slide_list_text(unconfirmed)} il parlato che segue "
                "l'annuncio somiglia di più a un'altra pagina, ma solo a tratti: "
                "è il programma che fa fatica con questa presentazione, non un "
                "numero sbagliato. I tempi restano quelli annunciati a voce: "
                "non è un allarme (dettagli in .cache/sync_report.json)."
            )
        else:
            incerti.append(
                f"Dopo l'annuncio {_slide_list_text(unconfirmed, di=True)} il "
                "parlato somiglia di più a un'altra pagina: il numero detto a "
                "voce e la slide mostrata potrebbero non coincidere (dettagli "
                "in .cache/sync_report.json)."
            )
    if mapping_suspicious:
        if _disaccordo == "mista":
            # Prima diceva "la numerazione non è uniforme": su un deck monotema
            # questo è falso (run del 05/10: 13 ancore su 14 esatte al
            # millisecondo) e spingeva a riguardare i cambi di slide, che erano
            # tutti corretti. Ora dice cosa è vero: il confronto non conclude.
            _messaggio = (
                "Il programma non è riuscito a controllare da solo che i numeri "
                "detti a voce corrispondano alle pagine: non ha cambiato niente, "
                "i tempi sono quelli annunciati. Se il video finito ha le slide "
                "giuste, puoi ignorare questo punto."
            )
            # Un offset ripetuto fra le ancore non confermate e' il caso normale
            # del deck con la copertina non contata: senza questa riga si legge
            # "non ci sono riuscito" senza sapere che il rimedio esiste.
            _conteggi: dict[int, int] = {}
            for _u in cast(
                "Sequence[dict[str, object]]", anchor_info.get("unconfirmed") or []
            ):
                _d = int(cast(int, _u.get("points_to") or 0)) - int(
                    cast(int, _u.get("slide") or 0)
                )
                _conteggi[_d] = _conteggi.get(_d, 0) + 1
            if _conteggi:
                _dominante = max(_conteggi, key=lambda k: _conteggi[k])
                if _dominante and _conteggi[_dominante] >= 2:
                    # Un offset dominante NON e' una prova: il parlato che
                    # segue un annuncio anticipa spesso la pagina successiva
                    # (bridge). Caso del 01/11: +1 sembrava dominante e
                    # applicarlo mostro' Socrate mentre si parlava del pendolo,
                    # mentre la numerazione era gia' 1:1. Il rimedio resta, ma
                    # solo come conferma di cio' che si e' VISTO nel video.
                    _messaggio += (
                        f" Se GUARDANDO il video vedi che ogni slide compare una "
                        f"pagina indietro ({_dominante:+d} in numerazione), "
                        f"rilancia con --slide-offset {_dominante:+d}: non "
                        "dedurlo da questi numeri, perché dopo un annuncio il "
                        "parlato spesso anticipa già la pagina seguente."
                    )
            incerti.append(_messaggio)
        else:
            incerti.append(
                "I numeri delle slide detti a voce non tornano con la "
                "presentazione e il programma non è riuscito a correggerli da "
                "solo: controlla dove cambiano le slide nel video."
            )

    # --- Le tre risposte, nell'ordine in cui servono: cosa so, cosa non so,
    # cosa ho deciso io. Un utente non tecnico deve poter rispondere alla
    # domanda "mi fido di questo video?" senza leggere i log tecnici. ---
    log.info("")
    log.info("   COSA È CERTO")
    if certi:
        for voce in certi:
            log.info("     - %s", voce)
    else:
        log.info(
            "     - Niente: nessun controllo ha potuto confermare qualcosa in "
            "questa run."
        )
    log.info("")
    log.info("   COSA NON È CERTO")
    _tutti_annunciati = bool(anchors) and _all_transitions_anchored(anchors)
    if coda_senza_parole > 60.0 and _tutti_annunciati:
        log.info(
            "     - Gli ultimi %.0fs non hanno parlato, ma ogni cambio di "
            "slide e' annunciato: la coda non e' un problema.",
            coda_senza_parole,
        )
    elif coda_senza_parole > 60.0:
        log.info(
            "     - Il parlato si ferma %.0fs prima della fine: gli ultimi "
            "confini non sono verificabili col testo.",
            coda_senza_parole,
        )
    if incerti:
        for voce in incerti:
            log.info("     - %s", voce)
    elif weak_signal_seen() and all_anchored:
        # "niente da controllare" tre righe sopra "il programma non era sicuro"
        # è la contraddizione che questo progetto combatte. Ma nemmeno qui si
        # inventa un dubbio: i tempi sono gli annunci pronunciati, quindi si
        # dice *perché* non c'è niente da controllare a mano.
        log.info(
            "     - Niente da controllare a mano. Il programma non era sicuro "
            "del suo lavoro (le slide si somigliano), ma ogni cambio di slide "
            "è annunciato a voce: nessuna durata è stata stimata."
        )
    else:
        log.info("     - Niente da controllare a mano.")
    if scelte:
        log.info("")
        log.info("   COSA HA DECISO IL PROGRAMMA")
        for voce in scelte:
            log.info("     - %s", voce)
    log.info("")
    log.info(
        "   Quanto è sicuro il programma: %s.",
        _quality_phrase(quality, weak_signal_seen(), all_anchored=all_anchored),
    )
    log.info("=" * 70)



def _quality_phrase(
    quality: dict[str, float] | None, weak: bool, *, all_anchored: bool = False
) -> str:
    """Traduce la misura di qualità del motore in una frase breve.

    ``all_anchored`` cambia la frase, non il numero: con tutti i cambi di
    slide pronunciati dallo speaker la timeline non è stimata dal contenuto,
    quindi dire "la scaletta è stimata dal contenuto" sarebbe falso proprio
    nel caso in cui le ancore ci sono tutte.
    """
    if not quality:
        if all_anchored:
            return (
                "ALTO — i cambi di slide sono tutti quelli annunciati a voce: "
                "il programma non ha dovuto stimarli dal contenuto"
            )
        return "non lo sappiamo (misura non disponibile)"
    avg_z = numero_finito(quality.get("avg_z"), stringhe=True)
    min_z = float_sicuro(quality.get("min_avg_z") or 0.0, 0.0, stringhe=True)
    avg_sim = float_sicuro(quality.get("avg_sim") or 0.0, 0.0, stringhe=True)
    if weak:
        # Il verdetto "basso" NON nasce dal picco (che può essere alto, es. 0.75
        # su soglia 0.45) ma dal fatto che le slide sono confondibili tra loro:
        # citare solo il picco faceva sembrare la frase in contraddizione con il
        # numero accanto. Si nomina il motivo reale, in parole semplici.
        motivo = (
            "le slide si somigliano troppo perché il programma possa "
            "riconoscerle da solo"
        )
        if all_anchored:
            return (
                f"BASSO — {motivo}, ma i cambi di slide sono quelli annunciati "
                "a voce"
            )
        return f"BASSO — {motivo}, quindi le durate sono state stimate dal contenuto"
    if avg_z is None:
        # Tutti i cambi ancorati: la misura del picco non e' stata calcolata
        # (non serviva, i confini li dava il podcast). Il numero non si inventa.
        if all_anchored:
            return (
                "ALTO — i cambi di slide sono tutti quelli annunciati a voce: "
                "il programma non ha dovuto stimarli dal contenuto"
            )
        return "non lo sappiamo (misura non disponibile)"
    # Tre decimali: la soglia si sfiora (0.445 contro 0.450) e con due decimali
    # il numero sembra identico alla soglia proprio nel caso limite.
    return (
        f"ALTO — il parlato somiglia chiaramente alla sua slide (punteggio "
        f"{avg_z:.3f} contro una soglia di {min_z:.3f}; somiglianza media "
        f"{avg_sim:.3f})"
    )
