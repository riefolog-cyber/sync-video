#!/usr/bin/env python3
"""
Estrazione deterministica della timeline dalla trascrizione Whisper.
Supporta entrambi i flussi: 'audio-slide' e 'slide-audio'.

Quando i riferimenti sono parziali o fuori ordine cronologico (anticipazioni,
citazioni a posteriori), la timeline viene completata usando le ancore reali
(sotto-sequenza crescente più lunga) + interpolazione delle slide mancanti.
"""

import bisect
import math
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from itertools import pairwise
from typing import cast

from chunks import Word
from config import (
    DEFAULT_MAX_LOOP_CYCLE_WORDS,
    DEFAULT_MIN_SEGMENT_SECONDS,
    DEFAULT_TAIL_RECOVERY_RATIO,
    log,
)

# Parole che introducono un riferimento di slide. Include le varianti di
# trascrizione misheard comuni: "sla" e "asl" per "slide" ("passiamo
# alla sla e due", "passiamo alla asl cinque"), oltre alle deformazioni
# fonetiche "sallay" e "slaib" (whisper-small su pronuncia italiana).
# Le varianti non elencate vengono riconosciute dal fuzzy fonetico in
# ``_is_slide_word``.
_SLIDE_WORDS = frozenset({"slide", "diapositiva", "sla", "asl", "sallay", "slaib"})

# Parole italiane che iniziano davvero per "sl" e passerebbero il fuzzy fonetico
# ("slitta" -> scheletro "slt", "slogan" -> "slgn"): non sono varianti di
# "slide", ma senza questo elenco diventerebbero la parola slide di una falsa
# ancora ("la slitta ha tre ruote" -> "slide 3"). Elenco per esclusione: non
# contiene nessuna variante reale di "slide" ("slaib", "slaidotto", ...), quindi
# non può far perdere un richiamo vero.
_NOT_SLIDE_WORDS = frozenset(
    {
        "slitta",
        "slittino",
        "slitta2",
        "slittata",
        "slancio",
        "slanci",
        "slanciare",
        "slanc1",
        "slogan",
        "slavoro",
        "slavori",
        "slip",
        "sloop",
        # Parole italiane vere che iniziano per "sl" e non sono "slide":
        # fuzzy `sl...`+scheletro le accettava (D5) -> ancora fantasma.
        "sloveno",
        "slalom",
        "slum",
        "slegato",
        "slegata",
        "slegare",
        "sleale",
        "slegale",
    }
)

# Parole che il relatore usa per "slide" quando non dice "slide". "Pagina" e'
# la piu' comune ("passiamo alla pagina 3"), ma e' anche la parola con cui si
# cita una pagina di un libro ("a pagina 3 del libro"): qui la menzione vale
# SOLO con un verbo di transizione vicino (vedi `_collect_page_mentions`).
# "pag" e' la forma troncata che Whisper produce ("alla pag 3").
_PAGE_WORDS = frozenset({"pagina", "pagine", "pag"})


@lru_cache(maxsize=16384)
def _is_page_word(word: str) -> bool:
    """True se ``word`` e' "pagina" (o una sua forma)."""
    return _normalize(word) in _PAGE_WORDS


# Parole di CHIUSURA/riepilogo finale (es. "e chiudiamo con la slide 14").
# Un "slide N" preceduto da queste parole non è una transizione di inizio
# sezione: è un riferimento a posteriori che, usato come ancora, sposterebbe
# la slide alla fine dell'audio (video che sembra troncarsi). Va scartato.
_CLOSING_MARKERS = frozenset({
    "chiudiamo", "chiudendo", "chiudere", "chiude",
    "concludiamo", "concludendo", "concludere", "conclusione",
})

# Verbi di transizione che, se più vicini alla slide del marcatore di chiusura,
# indicano un passaggio reale e non un ripasso finale (es. "chiudiamo questo
# argomento e passiamo alla slide 5"): in quel caso l'ancora è legittima.
_TRANSITION_VERBS = frozenset({"passiamo", "procediamo", "andiamo", "ora"})
# Per la cancellazione della chiusura NON si usa `_TRANSITION_VERBS`: `"ora"`
# e' avverbio comune ("chiudiamo ora con la slide 14") non transizione, e
# ritornerebbe False annullando `_CLOSING_MARKERS`.
_CLOSING_CANCEL_VERBS = frozenset({"passiamo", "procediamo", "andiamo"})


def _is_closing_recap(
    words: list[Word], slide_word_idx: int, lookback: int = 6
) -> bool:
    """True se 'slide N' è preceduto (entro ``lookback`` parole) da un'espressione
    di chiusura finale (es. "e chiudiamo con la slide 14") senza una transizione
    intermedia più vicina. In quel caso il riferimento è un ripasso a posteriori,
    non una transizione di inizio sezione: non deve diventare un'ancora."""
    for w in reversed(words[max(0, slide_word_idx - lookback):slide_word_idx]):
        token = _normalize(w["word"])
        if token in _CLOSING_CANCEL_VERBS:
            return False
        if token in _CLOSING_MARKERS:
            return True
    return False


def _has_transition_verb(words: list[Word], index: int, lookback: int = 6) -> bool:
    """True se entro ``lookback`` parole PRIMA di ``index`` c'è un verbo di
    transizione ("passiamo alla slide 5").

    È il modo in cui il progetto distingue un annuncio da un richiamo: "come
    dicevo nella slide 4" non ha nessun verbo di transizione davanti, quindi non
    è una contraddizione con la timeline anche se cade lontano dal confine.
    """
    return any(
        _normalize(w["word"]) in _TRANSITION_VERBS
        for w in words[max(0, index - lookback):index]
    )


def _conta_ancore_reali(
    anchors: dict[int, float],
    kinds: dict[int, list[tuple[float, bool]]],
) -> int:
    """Quante ancore poggiano su una TRANSIZIONE e non su un conteggio.

    I tempi delle ancore sono gli stessi ``float`` delle menzioni qualificate
    (``_first_transition_per_slide`` li riusa cosi' come sono), quindi basta il
    confronto per valore. Serve a rompere il pareggio fra due catene con lo
    stesso numero di ancore: quella con piu' transizioni vere e' l'attendibile.
    """
    tempi_reali = {
        t
        for items in kinds.values()
        for t, is_count in items
        if not is_count
    }
    return sum(1 for t in anchors.values() if t in tempi_reali)


# =====================================================================
# ESTRAZIONE DETERMINISTICA TIMELINE
# =====================================================================
def extract_timeline_from_transcript(
    words: list[Word],
    total_slides: int,
    total_duration: float,
    flow: str = "audio-slide",
    window_seconds: float = 2.0,
) -> dict[int, float] | None:
    """
    Estrae la timeline deterministicamente dalla trascrizione Whisper,
    usando i timestamp precisi (al decimo di secondo).

    NON CHIAMARE DA `main.py`: qui non c'e' nessuna chiamata di questa
    funzione, e non e' un errore. Il flusso di produzione usa
    `extract_slide_anchors` -> `semantic_timeline_from_words` ->
    `reconcile_timeline` (le ancore dichiarate dal conduttore vincono
    sempre su questa euristica). Resta come RIFERIMENTO: `test_sync.py`
    e `test_integration.py` la usano come caso base conosciuto, e senza
    di essa quei test avrebbero solo l'implementazione nuova da confrontare
    - cioe' nessun riferimento. Non rimuoverla.

    Args:
        words: lista di parole Whisper con 'word' e 'start'
        total_slides: numero totale di slide
        total_duration: durata audio in secondi
        flow: "audio-slide" (frase "passiamo al blocco successivo")
              oppure "slide-audio" (frase "slide N")
        window_seconds: finestra per raggruppare parole consecutive

    Returns:
        Timeline {slide_num: start_second} oppure None se i segnali sono
        troppo pochi per una sincronizzazione affidabile.
        Se alcune slide mancano di riferimento esplicito, vengono interpolate
        tra le ancore reali trovate (slide citate fuori ordine escluse via LIS).

    Note:
        In produzione main.py usa direttamente ``extract_slide_anchors``
        (solo le ancore ad alta precisione, lasciando il posizionamento al DP
        semantico). Questa funzione è il motore deterministico completo:
        viene usata dai test come superficie di verifica end-to-end del flusso.
    """
    if not words:
        return None

    if flow == "audio-slide":
        return _extract_audio_slide_flow(words, total_slides, total_duration, window_seconds)
    else:
        return _extract_slide_audio_flow(words, total_slides, total_duration)


def extract_slide_anchors(
    words: list[Word],
    total_slides: int,
    flow: str = "slide-audio",
    window_seconds: float = 2.0,
) -> dict[int, float]:
    """
    Restituisce i riferimenti temporali affidabili (filtrati con LIS, quindi
    senza anticipazioni o citazioni all'indietro) trovati nella trascrizione.

    Usato da main.py come ancore ad alta precisione per la sincronizzazione
    semantica: il DP monotono deve rispettare questi timestamp esatti per le
    slide corrispondenti.
    """
    if not words:
        return {}
    if flow == "audio-slide":
        # Clamp: al massimo total_slides - 1 transizioni (una per slide 2..N).
        # Troppe frasi "blocco successivo" non devono generare ancore oltre il
        # numero reale di slide del PDF (ignorate dal DP, ma confondono i log).
        transitions = _collect_transitions(words, window_seconds)
        # `_lis_anchors`: ordine temporale strettamente crescente + sottosequenza.
        anchors = {i + 2: t for i, t in enumerate(sorted(transitions)[: max(0, total_slides - 1)])}
        return _lis_anchors(anchors)
    mention_kinds = _collect_slide_mention_kinds(words, total_slides)
    # Un conteggio in apertura ("copre le 13 slide") non e' un annuncio: se non
    # c'e' NESSUNA menzione reale, restituire il conteggio come ancora faceva
    # partire la slide 13 dall'inizio del discorso (deck da 20, una sola frase).
    if mention_kinds and not any(
        not conteggio for items in mention_kinds.values() for _, conteggio in items
    ):
        return {}
    # Le menzioni col numero implicito ("la prossima slide") entrano insieme
    # alle altre, risolte come "l'ultima slide menzionata + 1".
    mention_kinds = _risolvi_mentioni_implicite(
        mention_kinds, _collect_implicit_mentions(words), total_slides
    )
    ordered, deferred = split_ordered_mentions(mention_kinds)
    # Le menzioni in ordine sono già coerenti fra loro (per costruzione non
    # scendono mai di numero): il LIS resta come rete di sicurezza.
    anchors = _lis_anchors(ordered)
    # La regola "in ordine" ha un difetto: un CONTEGGIO in apertura ("questa
    # puntata copre le 13 slide") è la prima menzione, quindi sembra una
    # transizione e alza il tetto a 13: tutte le transizioni reali (2, 3, 4...)
    # diventano citazioni fuori ordine e il recupero non le può recuperare,
    # perché la loro finestra è chiusa dal conteggio. In quel caso la catena del
    # LIS classico, che scarta il conteggio, è più lunga: è la prova che il set
    # "in ordine" poggia su una menzione che non è una transizione.
    # A PARITA' di numero di ancore il vecchio confronto "strettamente maggiore"
    # lasciava vincere il conteggio: con una sola transizione vera le due catene
    # valgono 1 a 1 e il confine restava spostato di minuti. In caso di pareggio
    # vince quindi la catena con PIU' ancore reali (transizioni, non conteggi).
    classic = _lis_anchors(_first_transition_per_slide(dict(mention_kinds)))
    punteggio_classico = (len(classic), _conta_ancore_reali(classic, mention_kinds))
    punteggio_ordine = (len(anchors), _conta_ancore_reali(anchors, mention_kinds))
    if punteggio_classico > punteggio_ordine:
        log.info(
            "   [Ancore] Il set di menzioni in ordine poggia su un numero che non è "
            "una transizione (conteggio in apertura?): uso la catena con più "
            "ancore reali (%d ancore, %d transizioni, contro %d e %d).",
            len(classic),
            punteggio_classico[1],
            len(anchors),
            punteggio_ordine[1],
        )
        anchors = classic
    if mention_kinds:
        # Da qui in poi la diagnostica ragiona sui TEMPI delle menzioni, non
        # sulle tuple qualificate: l'etichetta conteggio serve alla scelta della
        # transizione (sopra), non al report delle citazioni scartate.
        mentions = {s: [t for t, _ in items] for s, items in mention_kinds.items()}
        # Recupero delle citazioni a posteriori (recap): una slide citata ma
        # mai annunciata in ordine ("come dicevamo nella slide 3", detto dopo
        # la 4) rientra solo se la sua menzione cade fra le ancore vicine.
        recovered = _recover_first_in_order(anchors, deferred)
        if recovered:
            log.info(
                "   [Ancore] %d ancora/e recuperata/e dalla prima menzione "
                "in ordine: %s.",
                len(recovered),
                ", ".join(f"slide {s} a {t:.1f}s" for s, t in sorted(recovered.items())),
            )
            anchors = {**anchors, **recovered}
        # I CONTEGGI ("le 2 slide del documento") non sono transizioni: restano
        # un ripiego, aggiunto DOPO aver scelto le ancore reali. Prima venivano
        # infilati nella catena LIS, dove un numero basso dopo una transizione
        # vera vinceva per pareggio e le rubava l'ancora (slide 3 a 101s
        # sostituita dal conteggio "2" a 301s).
        for s, items in mention_kinds.items():
            if s in anchors or not any(is_count for _, is_count in items):
                continue
            conteggi = [t for t, is_count in items if is_count]
            if not conteggi or any(not is_count for _, is_count in items):
                continue
            t_conteggio = max(conteggi)
            # Il ripiego deve restare MONOTONO: una slide con numero piu'
            # grande non puo' entrare prima di una gia' ancorata ("le 13
            # slide" a 6s con la 2 annunciata a 93s), ne' una piu' piccola
            # dopo ("le 2 slide" a 301s con la 3 annunciata a 11s).
            if any(
                (ss > s and ts <= t_conteggio) or (ss < s and ts >= t_conteggio)
                for ss, ts in anchors.items()
            ):
                continue
            anchors[s] = t_conteggio
        dropped = sorted(s for s in mentions if s not in anchors)
        if dropped:
            # Il tempo della menzione scartata è la diagnosi del danno che
            # avrebbe fatto: un confine spostato di minuti sembra altrimenti un
            # difetto del motore embeddings.
            log.warning(
                "   [Ancore] Riferimenti scartati (fuori ordine cronologico, "
                "nessuna menzione in ordine): %s.",
                ", ".join(
                    f"slide {s} a {t:.1f}s"
                    for s, t in sorted(
                        (
                            (s, t)
                            for s in dropped
                            for t in mentions[s]
                        ),
                        key=lambda p: p[1],
                    )
                ),
            )
        # Una slide annunciata in ordine ma CITATA anche più avanti ("i tre
        # concetti della slide", "la slide spiega il ciclo in quattro fasi"):
        # quel numero è una quantità di contenuto, non una transizione.
        displaced = sorted(
            ((s, t) for s, times in mentions.items() for t in times if anchors.get(s) != t),
            key=lambda p: p[1],
        )
        if displaced:
            # Una menzione DOPO l'ancora scelta è un richiamo ("guarda sempre
            # slide 3") o una quantità di contenuto: non è più un errore, perché
            # l'ancora resta sulla transizione (prima menzione non-conteggio).
            # Si segnala a INFO perché è la traccia del difetto dell'AUDIO, su
            # cui il prompt NotebookLM ha una regola dedicata.
            # Una menzione PRIMA dell'ancora scelta è il caso opposto: l'ancora
            # è stata alzata (anticipazione o LIS) e la menzione precoce è stata
            # scartata, quindi il confine può essere troppo tardi: qui il WARNING
            # resta giustificato.
            late = sorted((s, t) for s, t in displaced if anchors.get(s, -1.0) <= t)
            early = sorted((s, t) for s, t in displaced if anchors.get(s, -1.0) > t)
            if early:
                log.warning(
                    "   [Ancore] Menzioni scartate come citazioni (dopo un numero di "
                    "slide più grande, quindi non sono transizioni): %s.",
                    ", ".join(f"'slide {s}' a {t:.1f}s" for s, t in early),
                )
            if late:
                log.info(
                    "   [Ancore] Slide richiamate più volte (richiamo ignorato, "
                    "l'ancora resta sulla transizione): %s.",
                    ", ".join(f"'slide {s}' a {t:.1f}s" for s, t in late),
                )
        missing = sorted(s for s in range(2, total_slides + 1) if s not in anchors)
        if missing:
            log.info(
                "   [Ancore] %d riferimenti trovati, %d usati come ancore; slide senza riferimento esplicito: %s.",
                len(mentions),
                len(anchors),
                ", ".join(str(s) for s in missing),
            )
    return anchors


def _recover_first_in_order(
    anchors: dict[int, float],
    mentions: dict[int, list[float]],
) -> dict[int, float]:
    """Recupera le ancore scartate (fuori ordine) usando la PRIMA menzione.

    Una citazione a posteriori (es. "come dicevamo nella slide 3" pronunciata
    dopo la slide 4) fa sì che l'ultima menzione (last-wins) cada fuori
    sequenza e il LIS la scarti, perdendo anche la menzione reale in ordine.
    Per ogni slide non ancorata si prova la menzione più antica che cade
    STRETTAMENTE tra le ancore vicine (o dopo l'ultima): se esiste, diventa
    l'ancora. Le ancore recuperate servono da riferimento per le successive.

    Restituisce le sole ancore recuperate ({} se nessuna).
    """
    recovered: dict[int, float] = {}
    current = dict(anchors)
    for s in sorted(mentions):
        if s in current:
            continue
        prev_t = max((t for k, t in current.items() if k < s), default=0.0)
        next_t = min((t for k, t in current.items() if k > s), default=float("inf"))
        for t in mentions[s]:  # già in ordine cronologico crescente
            if prev_t < t < next_t:
                recovered[s] = t
                current[s] = t
                break
    return recovered


def _first_transition_per_slide(
    candidates: dict[int, list[tuple[float, bool]]],
) -> dict[int, float]:
    """Per ogni slide, la PRIMA menzione di transizione ancora valida.

    "Prima" e non "ultima" perché l'ultima menzione di una pagina quasi sempre è
    un richiamo a posteriori ("guarda sempre slide 3"), che sposta il confine in
    avanti di decine di secondi e lascia la pagina mostrata insieme alla
    precedente: sul podcast d'esempio tre ancore su otto erano finite così, con
    scarti di 74s, 85s e 53s.

    I conteggi ("le 13 slide di questo documento") sono esclusi: non sono
    transizioni e occuperebbero il posto dell'annuncio vero. Restano però come
    ripiego: se una slide ha SOLO conteggi si prende l'ultimo disponibile, perché
    una slide priva di confine verrebbe comunque assegnata per contenuto e
    l'avviso sulle slide senza ancora deve restare leggibile.

    La passeggiata segue l'ordine dei numeri di slide e ogni transizione deve
    cadere dopo l'ancora già accettata per la slide precedente. Quando una
    slide ha SOLO conteggi il ripiego `max(usable)` puo' pero' tornare indietro:
    la monotonicita' NON e' garantita qui, e il LIS del chiamante resta la rete
    di sicurezza (non e' più una semplice precauzione).

    Args:
        candidates: ``{slide: [(tempo, e_conteggio), ...]}`` in ordine
            cronologico, già filtrate alle menzioni in ordine.

    Returns:
        ``{slide: tempo}``.
    """
    chosen: dict[int, float] = {}
    previous = 0.0
    for slide in sorted(candidates):
        # I conteggi NON entrano qui: prima venivano usati come ripiego e la
        # catena "classica" ne risultava piu' lunga di quella con solo
        # transizioni, vincendo il confronto e rimettendo il conteggio come
        # ancora primaria. `extract_slide_anchors` li aggiunge alla fine, con
        # il guard di monotonicita'.
        usable = [t for t, is_count in candidates[slide] if not is_count]
        if not usable:
            continue
        after = [t for t in usable if t > previous]
        picked = min(after) if after else max(usable)
        chosen[slide] = picked
        previous = picked
    return chosen


def split_ordered_mentions(
    mentions: dict[int, list[tuple[float, bool]]],
) -> tuple[dict[int, float], dict[int, list[float]]]:
    """Separa le menzioni 'slide N' che sono TRANSIZIONI da quelle che sono citazioni.

    Una menzione è *in ordine* se, al suo tempo, nessuna slide di numero maggiore
    era già stata annunciata: è l'ingresso in una slide nuova. È *fuori ordine*
    altrimenti (richiamo a posteriori, "come dicevamo nella slide 3", oppure un
    numero che NON è un riferimento: "i tre concetti della slide", "la slide
    spiega il ciclo in quattro fasi").

    Il problema che risolve: la finestra di poche parole che circonda la parola
    "slide" non distingue un riferimento da una quantità di contenuto, e il
    last-wins fidava sulla menzione più recente. Su un podcast reale la menzione
    fantasma di "i tre concetti della slide" (296.7s) pilotava il LIS, che
    scartava l'annuncio vero di "passiamo alla slide 5" (284.0s): la slide 3
    durava 0.5s e la 5 partiva 21s in ritardo.

    Le menzioni in ordine sono coerenti fra loro per costruzione (non scendono
    mai di numero), quindi sono le ancore; quelle fuori ordine restano a
    disposizione di ``_recover_first_in_order``, che le riammette solo se cadono
    fra le ancore vicine. Non entrano nel LIS: altrimenti un pareggio nel
    conteggio delle ancore lascerebbe vincere una citazione a una transizione
    vera (è successo con "la slide spiega il ciclo in quattro fasi", che
    occupava la slide 4 e faceva perdere la slide 5).

    Fra le menzioni in ordine di una slide vale la PRIMA che cada dopo l'ancora
    già accettata, non l'ultima: l'ultima è il richiamo a posteriori ("guarda
    sempre slide 3"), che sposta il confine della pagina in avanti di decine di
    secondi e la lascia mostrata insieme alla precedente. Misurato sul podcast
    d'esempio: 3 ancore su 8 erano sbagliate di 74s, 85s e 53s.

    Il last-wins esisteva per l'ANTICIPAZIONE ("le 13 slide di questo documento"
    prima della transizione sulla 13): i due casi sono indistinguibili sul solo
    tempo, perché entrambe sono due menzioni dello stesso numero. Li separa la
    qualificazione di ``_collect_slide_mention_kinds``: i conteggi sono marcati
    e NON entrano nella scelta della transizione. Se una slide ha solo conteggi
    l'ancora viene aggiunta DOPO la scelta (in `extract_slide_anchors`), senza
    poter rubare il confine a una transizione pronunciata: non si inventa mai
    un confine, ma non si sposta nemmeno uno certo.

    Returns:
        ``(ordinate, differite)``: le transizioni (``{slide: tempo}``) e le
        citazioni, che possono ancora essere recuperate
        (``{slide: [tempi in ordine cronologico]}``).
    """
    in_order: dict[int, list[tuple[float, bool]]] = {}
    deferred: dict[int, list[float]] = {}
    highest = 0
    for t, s, is_count in sorted(
        (t, s, is_count)
        for s, items in mentions.items()
        for t, is_count in items
    ):
        if is_count:
            # Un conteggio NON e' una transizione: non entra NELLA catena in
            # ordine (prima veniva aggiunto come ripiego qui, e in caso di
            # pareggio LIS rubava l'ancora a una transizione vera successiva).
            # `extract_slide_anchors` lo riprende alla fine, solo per le slide
            # che non hanno nessuna ancora reale.
            continue
        if s >= highest:
            highest = s
            in_order.setdefault(s, []).append((t, False))
        else:
            deferred.setdefault(s, []).append(t)
    return _first_transition_per_slide(in_order), deferred


# =====================================================================
# FLUSSO audio-slide: "Passiamo al blocco successivo"
# =====================================================================
# Aggettivi che rendono implicito il numero della slide: "passiamo alla
# prossima slide", "la slide successiva". Il numero vale "l'ultima slide
# menzionata + 1", e serve un verbo di transizione vicino: senza, "la
# prossima pagina" del libro non è un cambio di slide.
_IMPLICIT_ADJECTIVES = frozenset(
    {"prossima", "prossimo", "successiva", "successivo"}
)


def _is_implicit_adjective(word: str) -> bool:
    """True se ``word`` e' un aggettivo che rende implicito il numero."""
    return _normalize(word) in _IMPLICIT_ADJECTIVES


def _collect_implicit_mentions(words: list[Word]) -> list[tuple[float, bool]]:
    """Menzioni di slide col numero IMPLICITO ("la prossima slide").

    Il relatore spesso non dice il numero: dice "passiamo alla prossima".
    Il numero implicito vale "l'ultima slide menzionata + 1" (la risoluzione
    avviene in ``_risolvi_mentioni_implicite``).

    Servono tre cose insieme, altrimenti la frase non e' una transizione:
    un aggettivo ("prossima/successiva"), la parola slide/diapositiva/pagina
    accanto, e un verbo di transizione vicino ("passiamo", "procediamo",
    "andiamo", "ora"). Senza il verbo, "a pagina 3 del libro" e "la prossima
    pagina del capitolo" non sono cambi di slide.

    Returns:
        I tempi delle menzioni implicite (in ordine cronologico).
    """
    found: list[tuple[float, bool]] = []
    for i, w in enumerate(words):
        if not _is_implicit_adjective(w["word"]):
            continue
        # La parola slide puo' stare PRIMA ("la prossima slide") o DOPO
        # ("la slide successiva").
        indice_slide: int | None = None
        for j in range(i + 1, min(i + 4, len(words))):
            if _is_slide_word(words[j]["word"]) or _is_page_word(words[j]["word"]):
                indice_slide = j
                break
        if indice_slide is None:
            # All'indietro, partendo dalla parola piu' vicina: con due parole
            # "slide" prima dell'aggettivo quella che conta e' l'ultima, non
            # la prima (il ciclo in avanti prendeva la piu' lontana).
            for j in range(i - 1, max(-1, i - 4), -1):
                if _is_slide_word(words[j]["word"]) or _is_page_word(words[j]["word"]):
                    indice_slide = j
                    break
        if indice_slide is None:
            continue
        if _is_closing_recap(words, indice_slide):
            continue
        if not _has_transition_verb(words, indice_slide):
            continue
        found.append((_reference_boundary(words, max(i, indice_slide)), False))
    return found


def _risolvi_mentioni_implicite(
    kinds: dict[int, list[tuple[float, bool]]],
    implicite: list[tuple[float, bool]],
    total_slides: int,
) -> dict[int, list[tuple[float, bool]]]:
    """Assegna un numero alle menzioni che non lo avevano.

    Il numero implicito ("la prossima slide") vale "l'ultima slide menzionata
    + 1": e' cosi' che un relatore parla. La numerazione e' quella del
    RELATORE (che puo' essere sfalsata rispetto al deck: la correzione del
    mapping, piu' avanti, sposta tutte le ancore dello stesso delta).

    Il vincolo e' la MONOTONIA': una menzione implicita che punta a una slide
    gia' detta (o oltre il deck) non vale niente (e' un richiamo, non una
    transizione) e non sposta nulla.
    """
    if not implicite:
        return kinds
    eventi: list[tuple[float, int | None, bool]] = []
    for slide, items in kinds.items():
        for t, is_count in items:
            eventi.append((t, slide, is_count))
    for t, is_count in implicite:
        eventi.append((t, None, is_count))
    eventi.sort(key=lambda e: e[0])
    ultima: int | None = None
    ultimo_t_esplicito: float | None = None
    for t, numero, is_count in eventi:
        if is_count:
            # Un conteggio ("le 13 slide") non e' una transizione: non sposta
            # il "numero implicito" successivo.
            continue
        if numero is None:
            if ultima is None:
                continue  # senza un numero noto non c'e' nulla da cui partire
            candidata = ultima + 1
            if candidata > total_slides:
                continue
        else:
            candidata = numero
            ultimo_t_esplicito = t
        if (
            numero is None
            and ultimo_t_esplicito is not None
            and abs(t - ultimo_t_esplicito) < 1e-6
            and ultima is not None
            and candidata == ultima + 1
        ):
            # "passiamo alla prossima slide 4" con il 4 come ULTIMA parola:
            # implicita ed esplicita hanno lo stesso istante (fine parola).
            # Risolvere l'implicita inventava la slide 5 nello stesso punto,
            # che il clamp monotono trasformava in un lampo da 0,5s.
            continue
        if ultima is not None and candidata <= ultima:
            continue  # richiamo di una slide gia' detta
        if numero is None:
            # Solo le menzioni implicite vanno aggiunte: riscrivere anche
            # quelle esplicite le duplicava (ogni volta che c'era un
            # "prossima slide"), gonfiando "N riferimenti trovati" e i
            # conteggi di ancore scartate. Inserimento ordinato: il
            # contratto e' 'in ordine cronologico'.
            bisect.insort(kinds.setdefault(candidata, []), (t, False))
        ultima = max(ultima or 0, candidata)
    return kinds


def _extract_audio_slide_flow(
    words: list[Word],
    total_slides: int,
    total_duration: float,
    window_seconds: float,
) -> dict[int, float] | None:
    """
    Cerca occorrenze di "passiamo"/"procediamo"/"andiamo" seguite da "blocco" e
    "successivo"/"prossimo" entro una finestra temporale. Mappa sequenzialmente:
    1ª occorrenza = slide 2, 2ª = slide 3, ecc.

    Se le frasi-segnale non coprono TUTTE le slide, completa i buchi per
    estrapolazione se le transizioni trovate sono sufficienti; altrimenti None.
    """
    transitions = _collect_transitions(words, window_seconds)

    needed = total_slides - 1  # slide da 2 a N
    if len(transitions) < needed:
        completed = _complete_transitions(transitions, total_slides, total_duration)
        if completed is not None:
            log.warning(
                "   [Deterministico] Transizioni parziali (%d/%d): timeline "
                "completata con interpolazione delle slide mancanti.",
                len(transitions),
                needed,
            )
            return completed
        log.warning(
            "   [Deterministico] Trovate %d frasi 'passiamo al blocco successivo', "
            "ma servono %d per sincronizzare tutte le %d slide. "
            "Sincronizzazione impossibile senza distribuzione uniforme.",
            len(transitions),
            needed,
            total_slides,
        )
        return None

    log.info(
        "   [Deterministico] Trovate %d frasi-segnale: %s",
        len(transitions),
        ", ".join(f"{t:.1f}s" for t in transitions),
    )

    # Mappa sequenziale: 1ª occorrenza = slide 2, 2ª = slide 3, ecc.
    # `transitions` ordinate cronologicamente + riconciliata: senza, un trigger
    # fuori ordine produce slide non strettamente crescenti (reconcile -> error).
    transitions = sorted(transitions)
    # Clamp: al piu' total_slides-1 transizioni; non emettere chiavi > total_slides.
    transitions = transitions[: max(0, total_slides - 1)]
    timeline: dict[int, float] = {1: 0.0}
    for i, t in enumerate(transitions):
        timeline[i + 2] = t
    try:
        reconcile_timeline(timeline, total_slides, total_duration)
    except ValueError:
        return None
    return timeline


def _find_block_transition(
    words: list[Word],
    idx: int,
    window_seconds: float,
) -> float | None:
    """Timestamp della frase "passiamo ... blocco successivo/prossimo" che parte
    dall'indice del trigger, oppure None se non trovata entro la finestra.

    Condivisa tra ``_collect_transitions`` e ``detect_flow_from_words``: la
    scansione (parole successive entro ``window_seconds``, gestione "il blocco")
    è identica nei due casi.
    """
    # Un timestamp NaN/Inf (cache JSON sporca, ASR rotto) diventava una
    # transizione e disattivava il recupero delle zone cieche: `anchor_gaps`
    # con NaN non ha un intervallo finito. Si scarta il trigger, non la frase.
    try:
        start_time = float(words[idx]["start"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(start_time):
        return None
    found_blocco = False
    found_successivo = False
    for j in range(idx + 1, min(idx + 15, len(words))):
        try:
            word_time = float(words[j]["start"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(word_time):
            continue
        if word_time - start_time > window_seconds:
            break
        w_norm = _normalize(words[j]["word"])
        if w_norm == "blocco" or (
            w_norm == "il" and j + 1 < len(words) and _normalize(words[j + 1]["word"]) == "blocco"
        ):
            found_blocco = True
        if w_norm in ("successivo", "prossimo"):
            found_successivo = True
    if found_blocco and found_successivo:
        return start_time
    return None


def _collect_transitions(
    words: list[Word],
    window_seconds: float,
) -> list[float]:
    """Raccoglie i timestamp delle frasi "passiamo/procediamo/andiamo ...
    blocco successivo/prossimo"."""
    # Parole che introducono una transizione di blocco
    triggers = {"passiamo", "procediamo", "andiamo"}
    # Scandisci in ordine cronologico: `words` puo' non essere ordinato per
    # `start`, e `_find_block_transition` legge `start` grezzo.
    def _start_key(i: int) -> float:
        try:
            t = float(words[i]["start"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return float("inf")
        return t if math.isfinite(t) else float("inf")

    trigger_indices = sorted(
        (i for i, w in enumerate(words) if _normalize(w["word"]) in triggers),
        key=lambda i: (_start_key(i), i),
    )

    transitions: list[float] = []
    chiusure_usate: set[int] = set()
    for idx in trigger_indices:
        transition_time = _find_block_transition(words, idx, window_seconds)
        if transition_time is None:
            continue
        # "passiamo, passiamo al blocco successivo" e' UNA transizione
        # balbettata, non due: senza questa deduplica i due trigger a 0.2s
        # di distanza diventavano le slide 2 e 3, con un lampo di 0.2s che
        # `enforce_min_durations` non poteva correggere (erano ancore).
        chiusura = next(
            (
                j
                for j in range(idx + 1, min(idx + 15, len(words)))
                if _normalize(words[j]["word"]) in ("successivo", "prossimo")
            ),
            None,
        )
        if chiusura is not None:
            if chiusura in chiusure_usate:
                continue
            chiusure_usate.add(chiusura)
        transitions.append(transition_time)
        log.debug(
            "   [Deterministico] Trovato 'passiamo al blocco successivo' a %.1fs",
            transition_time,
        )
    return transitions


def _complete_transitions(
    transitions: list[float],
    total_slides: int,
    total_duration: float,
) -> dict[int, float] | None:
    """Completa la timeline per il flusso audio-slide interpolando i buchi
    quando le transizioni trovate sono sufficienti, altrimenti None."""
    if not transitions:
        return None
    min_known = max(3, (total_slides + 1) // 2)  # slide 1 + transizioni richieste
    if 1 + len(transitions) < min_known:
        return None
    # `transitions` ordinate; `_lis_anchors` recupera sotto-sequenza crescente.
    anchors = _lis_anchors({i + 2: t for i, t in enumerate(sorted(transitions))})
    return _complete_from_anchors(anchors, total_slides, total_duration)


# =====================================================================
# FLUSSO slide-audio: "Passiamo alla slide N"
# =====================================================================
def _extract_slide_audio_flow(
    words: list[Word],
    total_slides: int,
    total_duration: float,
) -> dict[int, float] | None:
    """
    Cerca riferimenti "slide N" dove N può essere in cifre ("slide 3")
    o in parole italiane ("slide tre"). Gestisce anche il numero prima
    di "slide" ("passiamo ora nove ... la slide").

    Prima applica un post-filtro di monotonicità strettamente crescente.
    Se restano slide mancanti (tipico di riferimenti fuori ordine: anticipazioni
    o citazioni a posteriori), recupera usando la sotto-sequenza crescente più
    lunga (LIS) come ancore reali e interpola le slide senza riferimento.
    Restituisce None solo se i segnali sono troppo pochi.
    """
    refs = _collect_slide_references(words, total_slides)
    if not refs:
        return None

    timeline: dict[int, float] = {1: 0.0, **refs}

    # --- Post-filtro: monotonicità strettamente crescente ---
    # Scarta i riferimenti che violano l'ordine cronologico, tipici di frasi
    # anticipate ("come vedremo nella slide 8" detto prima della slide 7).
    prev_time = 0.0
    for s in range(2, total_slides + 1):
        if s in timeline:
            if timeline[s] <= prev_time:
                log.warning(
                    "   [Deterministico] Riferimento 'slide %d' a %.1fs ignorato "
                    "(viola l'ordine crescente dopo la slide %d a %.1fs).",
                    s,
                    timeline[s],
                    s - 1,
                    prev_time,
                )
                del timeline[s]
            else:
                prev_time = timeline[s]

    if len(timeline) >= total_slides:
        # Valida come reconcile_timeline: slide < total_duration, strettamente
        # crescente, durata finale positiva. Una slide oltre la fine audio non
        # e' una timeline affidabile.
        try:
            reconcile_timeline(timeline, total_slides, total_duration)
        except ValueError:
            return _complete_from_anchors(refs, total_slides, total_duration)
        return timeline

    # --- Riferimenti fuori ordine: ancore LIS + interpolazione ---
    # Un riferimento all'indietro (es. "l'ultima diapositiva... numero due"
    # a fine discorso) può "avvelenare" il filtro monotono. Recupera la
    # sotto-sequenza di riferimenti temporalmente coerente e completa i buchi.
    completed = _complete_from_anchors(refs, total_slides, total_duration)
    if completed is not None:
        log.warning(
            "   [Deterministico] Riferimenti parziali/fuori ordine: timeline "
            "completata con ancore reali + interpolazione delle slide mancanti."
        )
        return completed

    missing = [s for s in range(2, total_slides + 1) if s not in timeline]
    log.warning(
        "   [Deterministico] Riferimenti 'slide N' trovati solo per %d slide su %d "
        "(mancanti: %s). Sincronizzazione impossibile senza distribuzione uniforme.",
        len(timeline),
        total_slides,
        ", ".join(str(s) for s in missing),
    )
    return None


def _collect_slide_references(
    words: list[Word],
    total_slides: int,
    include_slide_one: bool = False,
) -> dict[int, float]:
    """Riferimenti 'slide N' con l'occorrenza PIÙ RECENTE (last-wins).

    Una citazione anticipata del numero totale delle slide (es. "le 13 slide
    di questo documento" a inizio episodio) non deve occupare la slide e far
    scartare la vera ancora "passiamo alla slide 13" pronunciata dopo.
    L'ordinamento cronologico resta filtrato dal chiamante (LIS).

    Nota: il recupero delle citazioni a posteriori (recap) richiede TUTTE le
    menzioni: usare ``_collect_slide_mentions`` + ``_recover_first_in_order``.
    """
    # Scarta i CONTEGGI (`is_count`): una quantita' ("le 3 slide", "copre le 3
    # slide") non e' una transizione di inizio pagina. `_collect_slide_mentions`
    # butta il flag; usa `_collect_slide_mention_kinds`. Prima transizione.
    kinds = _collect_slide_mention_kinds(words, total_slides, include_slide_one)
    out: dict[int, float] = {}
    for s, items in kinds.items():
        real = [t for t, is_count in sorted(items) if not is_count]
        if real:
            out[s] = real[0]
    return out


# Determinanti e quantificatori che, precedendo un numero, lo rendono un CONTEGGIO
# ("le 13 slide di questo documento") e non un riferimento di transizione.
#
# È il segnale che distingue le due menzioni che altrimenti sono identiche:
#   - "le 13 slide" (120s) → poi "passiamo alla slide 13" (2058s)   -> vale la 2a
#   - "passiamo alla slide 2" (112s) → poi "guarda slide 2" (186s)  -> vale la 1a
# Entrambe sono "slide N" ripetuta, ma la prima vuole l'ultima menzione (il
# conteggio non è una transizione) e la seconda la prima (il richiamo non è una
# transizione). Un determinante davanti al numero distingue i due casi senza
# euristiche sul tempo.
_COUNT_DETERMINERS = frozenset(
    {
        "le", "la", "i", "gli", "delle", "della", "dei", "degli",
        # Preposizioni articolate: "nelle 13 slide" e' un conteggio quanto
        # "le 13 slide". Senza queste, l'unica transizione pronunciata veniva
        # scartata e sostituita dal numero dell'introduzione.
        # Solo le forme PLURALI: "passiamo alla tre slide" contiene "alla"
        # ma e' una transizione, non un conteggio.
        "nelle", "negli", "nell", "sulle", "sugli", "dalle", "dagli",
        "alle", "agli", "colle",
        "questo", "questa", "questi", "queste",
        "tutto", "tutta", "tutti", "tutte",
        "un", "una", "uno", "quel", "quella",
    }
)

# Separatori che interrompono la ricerca del determinante all'indietro: oltre
# questi, il determinante non governa più il numero ("e poi le 13 slide" conta).
# Le parole sono in forma NORMALE (senza accenti): `_normalize` mappa `però`
# in `pero`, quindi la forma con l'accento non poteva mai essere trovata.
_COUNT_BREAKS = frozenset({",", ".", "?", "!", "e", "ma", "pero", "poi", "quando", "se"})


def _preceded_by_determiner(words: list[Word], num_idx: int, lookback: int = 3) -> bool:
    """True se il numero all'indice ``num_idx`` è quantificato ("LE 13 slide").

    Si guarda indietro di poche parole (``lookback``) per coprire anche
    "tutte le 13 slide", dove il determinante è due parole prima. La ricerca si
    ferma al primo separatore forte: un determinante lontano non governa più il
    numero, quindi non lo rende un conteggio.
    """
    for k in range(num_idx - 1, max(num_idx - lookback - 1, -1), -1):
        w = _normalize(words[k]["word"])
        if not w:
            return False
        if w in _COUNT_BREAKS:
            return False
        if w in _COUNT_DETERMINERS:
            return True
    return False


def _collect_slide_mention_kinds(
    words: list[Word],
    total_slides: int,
    include_slide_one: bool = False,
) -> dict[int, list[tuple[float, bool]]]:
    """Raccoglie le menzioni 'slide N' qualificando ciascuna come CONTEGGIO
    o come riferimento.

    Returns:
        ``{slide: [(tempo, e_conteggio), ...]}`` in ordine cronologico. Il flag
        è True per i conteggi ("le 13 slide di questo documento"), che non sono
        transizioni; False per i riferimenti veri, richiami compresi.
    """
    min_slide = 1 if include_slide_one else 2
    refs: dict[int, list[tuple[float, bool]]] = {}
    # Una parola "slide" puo' essere rivendicata da PIU' numeri che la
    # precedono ("cinque tre slide"): senza questa memoria due slide diverse
    # ricevevano lo stesso timestamp e il clamp di monotonicita' ne spostava
    # una a mano, violando la precisione dell'ancora pronunciata.
    slide_rivendicate: set[int] = set()
    # Indici di "slide" già usati come CONTEGGIO dal pattern 2 ("le 13 slide"):
    # il pattern 1 non deve riusarli per agganciare un numero estraneo che viene
    # dopo ("le 13 slide del documento il capitolo 4").
    slide_conteggio: set[int] = set()
    for i, w in enumerate(words):
        w_norm = _normalize(w["word"])
        if _is_slide_word(w["word"]):
            if i in slide_conteggio:
                continue
            # NOTA: il guard sul punto attaccato VA dopo `_embedded_slide_number`:
            # "slaritridici." e' un numero FUSO valido con punto finale, non
            # una fine di frase prima del numero.
            # Pattern 1: "slide N" con N nelle 8 parole successive
            # (finestra ampia: gestisce "slide, come potete vedere, la numero tre").
            # `_embedded_slide_number` estrae il numero anche dalle forme FUSE
            # con cardinali italiani ("slaidotto" -> 8, "slaidue" -> 2): il solo
            # `_number_from_word` vede le cifre ("slaib6") ma non i numeri fusi.
            embedded = _embedded_slide_number(w_norm)
            if embedded is not None and min_slide <= embedded <= total_slides:
                if _is_closing_recap(words, i):
                    log.info(
                        "   [Ancore] 'slide %d' a %.1fs: citazione di chiusura, scartata.",
                        embedded,
                        w["start"],
                    )
                    continue
                # "slide N" è un riferimento deittico: non un conteggio.
                refs.setdefault(embedded, []).append((_reference_boundary(words, i), False))
                log.debug(
                    "   [Deterministico] Trovato '%s' con numero incorporato a %.1fs",
                    w["word"],
                    w["start"],
                )
                continue
            if embedded is not None:
                # Numero FUSO ma fuori dal deck ("slaidiciannove" su 14 slide):
                # cadere nel Pattern 1 agganciava il PRIMO numero successivo,
                # anche se apparteneva a un'altra frase, creando un'ancora
                # fantasma in anticipo. Si scarta la parola, non il numero dopo.
                log.debug(
                    "   [Deterministico] Numero incorporato %d fuori dal deck (1..%d): scartato.",
                    embedded,
                    total_slides,
                )
                continue
            if _termina_frase(w["word"]):
                # "la slide. il numero 4": il punto e' attaccato alla parola
                # chiave, non al numero, quindi il guard sul numero non basta.
                continue
            for j in range(i + 1, min(i + 8, len(words))):
                # Un "."/?/"!" chiude la frase: il numero dopo appartiene a
                # un'altra frase e non puo' diventare un'ancora ("slide . e
                # adesso parliamo del numero 4"). Le virgole non chiudono.
                if _fine_frase(words[j]["word"]):
                    break
                slide_num = _number_from_word(_normalize(words[j]["word"]))
                if slide_num is not None:
                    if min_slide <= slide_num <= total_slides:
                        if _is_closing_recap(words, i) or _is_closing_recap(words, j):
                            log.info(
                                "   [Ancore] 'slide %d' a %.1fs: citazione di chiusura, scartata.",
                                slide_num,
                                w["start"],
                            )
                        else:
                            # "slide N": riferimento, mai conteggio.
                            refs.setdefault(slide_num, []).append(
                                (_reference_boundary(words, j), False)
                            )
                            log.debug(
                                "   [Deterministico] Trovato 'slide %d' a %.1fs",
                                slide_num,
                                w["start"],
                            )
                    break
        else:
            # Pattern 2: numero prima di "slide" (es. "ora nove ... la slide").
            # Un numero GIA' parte di una frase "slide N" (preceduto da una
            # parola slide entro la finestra del pattern 1) NON va ri-rilevato
            # qui: altrimenti, con last-wins, il numero della slide precedente
            # scansonerebbe in avanti fino al "slide" della frase successiva e
            # sovrascriverebbe l'ancora con il timestamp sbagliato
            # (es. "slide 2 ... slide 3" -> refs[2] spostato su "slide 3").
            num = _number_from_word(w_norm)
            if (
                num is not None
                and min_slide <= num <= total_slides
                and not _preceded_by_slide_word(words, i)
                # Un numero che appartiene a una frase "pagina N" ("a pagina 3
                # del libro") non e' un numero che precede la slide: senza
                # questo, il 3 di "pagina 3" veniva agganciato alla parola
                # "slide" che viene dopo ("... del libro passiamo alla slide
                # 2") e diventava una menzione della slide 3.
                and not _preceded_by_page_word(words, i)
            ):
                for j in range(i + 1, min(i + 7, len(words))):
                    # "."/?/"!" chiudono la frase: "il documento ha 5 .
                    # passiamo alla slide 2" non deve ancorare la slide 5.
                    if _fine_frase(words[j]["word"]):
                        break
                    if _is_slide_word(words[j]["word"]):
                        # Il numero PIU' VICINO alla parola "slide" e' quello
                        # vero: "5 minuti e 3 slide" non e' la slide 5. Lasciare
                        # rivendicare il 5 faceva sparire anche il 3.
                        if any(
                            _number_from_word(_normalize(words[k]["word"])) is not None
                            for k in range(i + 1, j)
                        ):
                            break
                        if j in slide_rivendicate:
                            break
                        slide_rivendicate.add(j)
                        if _is_closing_recap(words, j):
                            log.info(
                                "   [Ancore] 'slide %d' a %.1fs: citazione di chiusura, scartata.",
                                num,
                                words[j]["start"],
                            )
                        else:
                            # È l'UNICA forma in cui può comparire un conteggio:
                            # "le 13 slide di questo documento". Un numero
                            # quantificato non è una transizione, quindi va
                            # marcato: il chiamante non lo scambierà per l'inizio
                            # della pagina.
                            is_count = _preceded_by_determiner(words, i)
                            if is_count:
                                slide_conteggio.add(j)
                            # La parola-slide ha gia' il proprio numero
                            # (`...terza parte sulla slide quattro`: 'terza' e'
                            # ordinale di parte, vale il 'quattro' di Pattern 1).
                            own = _number_from_word(_normalize(words[j + 1]["word"])) if j + 1 < len(words) else None
                            if own is None:
                                refs.setdefault(num, []).append(
                                    (_reference_boundary(words, j), is_count)
                                )
                            log.debug(
                                "   [Deterministico] Trovato '%s ... slide' a %.1fs%s",
                                w["word"],
                                words[j]["start"],
                                " (conteggio)" if is_count else "",
                            )
                        break
    # Le menzioni "pagina N" entrano insieme alle altre: valgono solo con un
    # verbo di transizione vicino (vedi `_collect_page_mentions`), quindi non
    # possono essere una citazione di una pagina di un libro.
    for num, items in _collect_page_mentions(words, total_slides, include_slide_one).items():
        refs.setdefault(num, []).extend(items)
    return {
        num: [item for item in sorted(times, key=lambda x: x[0])]
        for num, times in refs.items()
    }


def announcements_off_timeline(
    words: list[Word],
    starts: Mapping[int, float],
    total_slides: int,
    tolerance: float = 5.0,
    lookback: int = 6,
    slide_offset: int = 0,
    starts_alternativi: Mapping[int, Sequence[float]] | None = None,
) -> list[tuple[int, float, float]]:
    """Annunci "slide N" lontani dal confine dichiarato per quella slide.

    Il tempo in cui il parlato annuncia una slide è un FATTO (è l'unico punto
    1:1 della catena: le ancore sono i momenti pronunciati), mentre il confine
    che il video usa è il risultato di ancore, filtro LIS, raffinamento e
    pavimento anti-flicker. Quando i due si contraddicono — "Passiamo alla slide
    10" a 16:56 e la slide mostrata da 17:38, run del 14/10 — nessuno dei
    controlli automatici poteva accorgersene: il frame check certifica che il
    video rispetta la timeline DICHIARATA, non che la timeline sia quella
    giusta.

    Contano solo le menzioni di transizione (``_has_transition_verb``): un
    richiamo come "come dicevo nella slide 4" cade lontano dal confine per
    costruzione e non è una contraddizione, quindi non va segnalato. La
    grammatica delle menzioni è quella di ``_collect_slide_mention_kinds``
    ("slide N" e "N ... slide", forme fuse comprese) e i conteggi restano
    esclusi: senza verbo di transizione davanti, "le 13 slide" non entra.

    Args:
        words: parole Whisper con 'word' e 'start'.
        starts: inizio dichiarato (secondi) di ogni slide della timeline finale.
        total_slides: numero di slide del deck, per delimitare i numeri validi.
        slide_offset: sfasamento dei numeri parlati applicato alla timeline
            (--slide-offset). Il numero detto va riportato alla pagina
            dell'artefatto PRIMA di cercarne il confine: senza, ogni annuncio
            contraddirebbe il confine della pagina sbagliata e il riepilogo
            segnalerebbe tutte le slide mentre la correzione e' giusta.
        tolerance: scarto (secondi) oltre il quale l'annuncio e il confine sono
            considerati in contraddizione. Un'ancora vera sta a frazioni di
            secondo dal proprio annuncio (``_reference_boundary``), quindi la
            soglia può essere larga senza falsi allarmi.
        starts_alternativi: altri inizi della stessa slide (con
            ``--skip-slides``): un annuncio coerente con uno di questi non e'
            un dubbio anche se `starts` tiene solo l'ultima occorrenza.

    Returns:
        ``[(slide, tempo_annuncio, inizio_dichiarato), ...]`` in ordine di tempo.
    """
    found: list[tuple[int, float, float]] = []
    for i, w in enumerate(words):
        # "pagina N" vale come "slide N" solo con un verbo di transizione
        # (vedi `_collect_page_mentions`): qui il percorso e' gia' stretto,
        # basta ammettere la parola.
        if not (_is_slide_word(w["word"]) or _is_page_word(w["word"])):
            continue
        slide_num: int | None = None
        pagina: int | None = None
        mention_idx = i
        boundary: float | None = None
        # Il numero detto e' in spazio PARLATO, quello del deck e' in spazio PDF:
        # l'offset va applicato PRIMA del controllo di portata. Filtrare il
        # numero parlato con `total_slides` (il conteggio del PDF) faceva sparire
        # proprio gli annunci che l'offset serve a correggere: "slide 15" con
        # offset -1 su un deck da 14 e' la pagina 14, non un numero fuori range.
        embedded = _embedded_slide_number(_normalize(w["word"]))
        if embedded is not None:
            candidata = embedded + slide_offset
            if 1 < candidata <= total_slides:
                slide_num, pagina, boundary = embedded, candidata, _reference_boundary(words, i)
        if slide_num is None and _termina_frase(w["word"]):
            # Stessa grammatica di `_collect_slide_mention_kinds`: un annuncio
            # che il motore scarta non puo' diventare un dubbio di revisione.
            continue
        if slide_num is None:
            for j in range(i + 1, min(i + 8, len(words))):
                if _fine_frase(words[j]["word"]):
                    break
                num = _number_from_word(_normalize(words[j]["word"]))
                if num is None:
                    continue
                if _preceded_by_determiner(words, j):
                    continue
                candidata = num + slide_offset
                if 1 < candidata <= total_slides:
                    slide_num, pagina, mention_idx = num, candidata, j
                    boundary = _reference_boundary(words, j)
                break
        if slide_num is None:
            # Pattern "quattro ... alla slide", documentato nella docstring ma
            # mai implementato qui: `_collect_slide_mention_kinds` lo riconosce
            # e lo usa come ancora, mentre il controllo incrociato non vedeva
            # nessun annuncio e non poteva segnalare un confine sbagliato.
            for j in range(i - 1, max(-1, i - 7), -1):
                if _fine_frase(words[j]["word"]):
                    break
                num = _number_from_word(_normalize(words[j]["word"]))
                if num is None:
                    continue
                # "ora le 13 slide del documento" e' un CONTEGGIO, non un
                # annuncio: senza questa qualifica la nuova grammatica creava
                # falsi dubbi, contraddicendo la docstring della funzione.
                if _preceded_by_determiner(words, j):
                    continue
                if _preceded_by_slide_word(words, j) or _preceded_by_page_word(words, j):
                    continue
                candidata = num + slide_offset
                if 1 < candidata <= total_slides:
                    # Il verbo puo' stare PRIMA del numero ("passiamo e
                    # come abbiamo detto prima quattro alla slide"): usare
                    # l'indice della parola 'slide' faceva sparire l'annuncio
                    # dal controllo incrociato pur essendo stato usato come
                    # ancora. Si guarda dal numero, che e' piu' vicino al verbo.
                    slide_num, pagina, mention_idx = num, candidata, j
                    boundary = _reference_boundary(words, i)
                break
        if slide_num is None or boundary is None or pagina is None:
            continue
        declared = starts.get(pagina)
        if declared is None:
            continue
        if _is_closing_recap(words, i):
            continue
        if not _has_transition_verb(words, mention_idx, lookback):
            continue
        if abs(boundary - float(declared)) <= tolerance:
            continue
        if starts_alternativi:
            # Con --skip-slides lo stesso numero compare piu' volte: un
            # annuncio puo' essere coerente con una delle occorrenze diverse
            # da quella scelta come `starts` (l'ultima). Senza questo, la
            # seconda occorrenza (spesso il rimpiazzo di una slide saltata,
            # mai pronunciata) generava un falso "video in ritardo".
            occorrenze = starts_alternativi.get(pagina, ())
            if any(abs(boundary - float(t)) <= tolerance for t in occorrenze):
                continue
        found.append((pagina, boundary, float(declared)))
    # Un "slide slide 10" o un richiamo voluto produceva voci duplicate:
    # il riepilogo contava due dubbi per lo stesso confine. `discarded_citations`
    # deduplica allo stesso modo; qui si usano pagina e tempo arrotondato.
    unici = {(pagina, round(t, 1)): (pagina, t, d) for pagina, t, d in found}
    return sorted(unici.values(), key=lambda item: item[1])


def _collect_page_mentions(
    words: list[Word],
    total_slides: int,
    include_slide_one: bool = False,
) -> dict[int, list[tuple[float, bool]]]:
    """Menzioni "pagina N", che valgono solo con un verbo di transizione.

    "Pagina" e' la parola con cui il relatore dice spesso "slide" ("passiamo
    alla pagina 3"), ed e' anche la parola con cui si cita una pagina di un
    libro ("a pagina 3 del libro"). La differenza e' il verbo di transizione:
    senza, la menzione NON e' una transizione e non deve diventare un
    confine (un confine sbagliato sposta la slide di minuti). Con ("passiamo
    alla pagina 3") e' una transizione, e la pagina va misurata come una
    slide: piu' confini misurati, meno confini stimati dal contenuto.

    Il numero e' sempre un riferimento, mai un conteggio ("le 13 pagine" non ha
    un verbo di transizione e quindi non entra).
    """
    min_slide = 1 if include_slide_one else 2
    refs: dict[int, list[tuple[float, bool]]] = {}
    for i, w in enumerate(words):
        if not _is_page_word(w["word"]):
            continue
        if _is_closing_recap(words, i) or _termina_frase(w["word"]):
            continue
        # Pattern P1: "pagina N" (il numero nelle 8 parole successive).
        for j in range(i + 1, min(i + 8, len(words))):
            # Stessa regola di "slide N": un separatore chiude la frase e il
            # numero dopo appartiene a un altro annuncio.
            if _fine_frase(words[j]["word"]):
                break
            num = _number_from_word(_normalize(words[j]["word"]))
            if num is None:
                continue
            # Il verbo puo' essere LONTANO dal numero ("passiamo alla pagina
            # come potete vedere qui la numero tre"): il lookback fisso di 6
            # scartava l'annuncio vero. Si allarga alla distanza effettiva.
            lookback = max(6, j - i + 2)
            if min_slide <= num <= total_slides and _has_transition_verb(
                words, j, lookback=lookback
            ):
                refs.setdefault(num, []).append((_reference_boundary(words, j), False))
                log.debug(
                    "   [Deterministico] Trovato '%s' con numero %d a %.1fs",
                    w["word"],
                    num,
                    w["start"],
                )
            break
        else:
            # Pattern P2: "N ... pagina" (il numero prima della parola).
            # Il numero PIU' VICINO vince: "5 minuti e 3 pagina" e' la pagina
            # 3, non la 5. La scansione in avanti prendeva il primo numero
            # della finestra e lo attribuiva a "pagina".
            for j in range(i - 1, max(-1, i - 7), -1):
                parola = _normalize(words[j]["word"])
                # Non attraversare il confine di frase: "passiamo alla 3 . ora
                # le 13 pagine" non puo' ancorare la 3 al tempo di "pagine".
                # Solo la PUNTEGGIATURA chiude la frase: "3 e le 13 pagine"
                # deve poter risalire dal conteggio al 3 vero oltre la "e".
                if not parola or _termina_frase(words[j]["word"]):
                    # `_normalize` conserva la punteggiatura accanto alle
                    # cifre ("3."), quindi il vecchio guard non chiudeva la
                    # frase con il punto attaccato al numero.
                    break
                num = _number_from_word(parola)
                if num is None:
                    continue
                # "passiamo alla 3 e le 13 pagine": il 13 e' un CONTEGGIO,
                # non la pagina annunciata. Continua a cercare il 3.
                if _preceded_by_determiner(words, j):
                    continue
                if (
                    min_slide <= num <= total_slides
                    and _has_transition_verb(words, j)
                    and not _preceded_by_page_word(words, j)
                ):
                    refs.setdefault(num, []).append((_reference_boundary(words, i), False))
                break
    return refs


def _preceded_by_page_word(words: list[Word], idx: int, lookback: int = 8) -> bool:
    """True se una parola "pagina" precede ``words[idx]`` nella STESSA frase.

    Come per le slide: un numero preceduto da "pagina" appartiene gia' alla
    frase "pagina N" e non deve essere rilevato anche dal pattern inverso.
    Anche qui la ricerca si ferma alle congiunzioni ("pagina 2 e poi 3 slide").
    """
    for w in reversed(words[max(0, idx - lookback) : idx]):
        parola = _normalize(w["word"])
        if not parola:
            return False
        if parola in _TRANSITION_VERBS:
            # "a pagina 3 del libro ORA nove la slide": la pagina e' della
            # frase chiusa dal verbo di transizione, non governa il 9.
            return False
        if parola in _COUNT_BREAKS:
            # Stessa regola di `_preceded_by_slide_word`: l'ellissi con
            # "pagina" subito dopo conta, una "pagina" della frase dopo no.
            if any(
                _is_page_word(words[j]["word"])
                for j in range(idx + 1, min(idx + 3, len(words)))
            ):
                return False
            continue
        if _is_page_word(w["word"]):
            return True
    return False


def _collect_slide_mentions(
    words: list[Word],
    total_slides: int,
    include_slide_one: bool = False,
) -> dict[int, list[float]]:
    """Tempi di tutte le menzioni 'slide N', senza la qualificazione conteggio.

    Comodo per i chiamanti che trattano ogni menzione allo stesso modo (la
    verifica del mapping, il report delle citazioni scartate, la ricerca
    delle "slide 1" parlate). Chi deve scegliere QUALE menzione è la transizione
    usa ``_collect_slide_mention_kinds``: perderebbe la distinzione fra un
    conteggio e un richiamo, che è l'unico caso in cui la scelta cambia.
    """
    kinds = _collect_slide_mention_kinds(words, total_slides, include_slide_one)
    return {num: [t for t, _ in items] for num, items in kinds.items()}


def _reference_boundary(words: list[Word], last_word_idx: int, max_gap: float = 2.0) -> float:
    """Confine naturale della frase 'slide N': inizio della parola successiva.

    L'ancora viene posta ALLA FINE del riferimento (dopo che lo speaker ha
    finito di pronunciare "slide N"), non all'inizio della parola "slide":
    così il taglio cade su un confine di parola e non spezza la parola ancora
    (verificato con analysis_sync.py: tagli 'META-PAROLA' a metà parola).

    Se dopo il numero non c'è una parola vicina (fine trascrizione o pausa
    lunga), l'ancora resta all'inizio della parola: in quel caso non c'è
    niente da spezzare dopo il taglio.
    """
    try:
        start = float(words[last_word_idx]["start"])
    except (KeyError, TypeError, ValueError, OverflowError):
        start = float("nan")
    if not math.isfinite(start):
        # Un tempo non finito (cache JSON sporca o ASR rotto) diventava
        # un'ancora NaN: `max(0.0, nan)` la trasformava in 0.0 e il chiamante
        # segnalava un falso errore "slide 1 non crescente". Si recupera il
        # primo tempo finito prima della parola; se non c'e', 0.0.
        for k in range(last_word_idx - 1, -1, -1):
            try:
                candidato = float(words[k]["start"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(candidato):
                start = candidato
                break
        else:
            start = 0.0
    if last_word_idx + 1 < len(words):
        try:
            nxt = float(words[last_word_idx + 1]["start"])
        except (KeyError, TypeError, ValueError, OverflowError):
            nxt = start
        if math.isfinite(nxt) and 0.0 <= nxt - start <= max_gap:
            return nxt
    return start


def extract_slide_one_references(
    words: list[Word],
    total_slides: int,
) -> dict[int, float]:
    """Riferimenti parlati alla 'slide 1' (es. "slide 1", "la prima slide").

    La slide 1 reale è SEMPRE a 0.0 e non viene mai vincolata come ancora:
    questi riferimenti servono solo come CONTESTO alla verifica del mapping,
    perché la numerazione dello speaker può essere sfasata (es. dice "slide 1"
    mentre mostra la slide 2 del PDF). Non sono mai rimappabili da soli: la
    slide 1 reale non è un confine di transizione (vedi
    ``filter_anchor_remaps``). Restituisce {1: timestamp} o {}.
    """
    if not words:
        return {}
    mentions = _collect_slide_mentions(words, total_slides, include_slide_one=True)
    # Prima menzione: è il momento reale della transizione alla slide 1.
    return {1: mentions[1][0]} if 1 in mentions else {}


def discarded_citations(
    words: list[Word],
    total_slides: int,
    anchors: Mapping[int, float],
) -> list[dict[str, float | int]]:
    """Menzioni 'slide N' NON usate come ancora, con il loro tempo.

    Sono i numeri che il parlato contiene ma che non sono un riferimento di
    transizione: quantità di contenuto ("i tre concetti della slide") o citazioni
    a posteriori. Il tempo è la diagnosi: un confine di timeline spostato di
    minuti corrisponde a una di queste menzioni, e senza di essa un difetto di
    estrazione sembra un difetto del motore embeddings.

    Il confronto è fatto sui TEMPI, non sui numeri: se la verifica del mapping ha
    rimappato le ancore (deck con una pagina in meno, copertina esclusa), i
    numeri parlati e quelli del PDF non coincidono più e un confronto per numero
    segnalerebbe come scartate tutte le ancore legittime.

    Costa una seconda scansione delle parole (nessun embedding): viene usata solo
    per il report e per il riepilogo finale.
    """
    mentions = _collect_slide_mentions(words, total_slides + 2)
    used_times = [float(t) for t in anchors.values()]
    out: list[dict[str, float | int]] = []
    seen: set[tuple[int, float]] = set()
    for s, times in mentions.items():
        for t in times:
            if any(abs(t - u) <= 0.05 for u in used_times):
                continue
            # Una stessa menzione può essere raccolta due volte: il "slide" di un
            # conteggio ("le 13 slide del documento") cattura il numero della frase
            # successiva se è entro 7 parole. Non cambia le ancore (stesso tempo),
            # ma nel report la stessa voce deve comparire una volta sola.
            key = (s, round(t, 1))
            if key in seen:
                continue
            seen.add(key)
            out.append({"slide": s, "time": round(t, 1)})
    return sorted(out, key=lambda d: float(d["time"]))


def out_of_range_tail_anchor(
    words: list[Word],
    total_slides: int,
    anchors: Mapping[int, float],
) -> dict[int, float]:
    """Ultima ancora, perduta solo perché il numero detto è più grande del deck.

    Se lo speaker annuncia "passiamo alla slide 15" mentre il PDF ha 14 slide
    (una pagina in meno, copertina esclusa, deck rigenerato), la menzione è
    fuori portata e ``_collect_slide_mentions`` la scarta: la transizione
    finale sparisce e l'ultima slide resta da posizionare a tentativi, con
    confini che il motore può spostare di decine di secondi.

    La si riammette solo quando non può essere altro che l'ultima slide: numero
    di uno o due oltre il NUMERO DI PAGINE DEL DECK (non oltre l'ultima ancora
    nota), pronunciato DOPO tutte le ancore già note, non classificato come
    conteggio, e ultima slide ancora senza ancora. La verifica del
    mapping resta il posto giusto per correggere i NUMERI: qui si recupera il
    solo TEMPO, che è la misura reale dello speaker.

    Returns:
        ``{total_slides: tempo}`` se la menzione è utilizzabile, altrimenti ``{}``.
    """
    if total_slides < 2 or total_slides in anchors or not anchors:
        return {}
    last_known = max(anchors.values())
    # `kinds` conserva la qualifica conteggio: "_collect_slide_mentions" la
    # butta via, e con il tetto allargato al deck un "le 15 slide del documento"
    # poteva diventare l'ancora dell'ultima pagina.
    for n, items in _collect_slide_mention_kinds(words, total_slides + 2).items():
        # Il limite e' il NUMERO DI PAGINE DEL DECK, non l'ultima ancora nota:
        # con poche ancore (es. sola slide 4 su 14) la menzione finale "slide
        # 15" era scartata da `top_announced + 2` (= 6), perdendo l'ultimo
        # confine pronunciato.
        if n <= total_slides or n > total_slides + 2:
            continue
        after: list[float] = []
        for t, is_count in items:
            if is_count or t <= last_known:
                continue
            # Un richiamo a posteriori ("come dicevo nella slide 15") non e'
            # una transizione: senza questo filtro diventava l'ancora
            # ad alta precisione dell'ultima slide, con il video che si
            # chiudeva al tempo di un ricordo verbale.
            indice_slide: int | None = None
            for k, parola in enumerate(words):
                if not _is_slide_word(parola["word"]):
                    continue
                try:
                    inizio = float(parola["start"])
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(inizio) and abs(inizio - t) <= 2.0:
                    indice_slide = k
                    break
            if indice_slide is None:
                continue
            # Non serve un verbo di transizione qui ("slide 15" da solo e'
            # il caso coperto dai test): basta escludere i richiami espliciti
            # ("come dicevo nella slide 15"), che non sono una transizione.
            indizi_richiamo = {
                "dicevo", "dicevamo", "detto", "ricordo", "richiamo",
                # Citazioni generiche: "come dice il libro nella slide 15",
                # "guarda la slide 15 del manuale" non annunciano la pagina.
                # `dice/guarda/vedi` NON bastano: "ora andiamo alla slide 15,
                # vedi il grafico" e' una transizione vera seguita da un
                # imperativo sul contenuto. Il libro/manuale restano indizi
                # di citazione (come nel batch 48).
                "libro", "manuale", "citazione", "citato",
            }
            # "dice/guarda/vedi" sono indizi di citazione SOLO se accompagnati
            # da un articolo/preposizione prima di "slide" ("dice il relatore
            # nella slide 15", "guarda la slide 15"): da soli dopo l'annuncio
            # ("andiamo alla slide 15, vedi il grafico") non lo sono.
            verbi_citazione = {
                "dice", "guarda", "vedi",
                "diceva", "dicevano", "dicevate", "guardava", "guardavano",
                "guardate", "vedeva", "vedevano", "vediamo", "mostra",
                "mostrato", "mostrata", "indica", "indicato", "indicata",
                "riferisce", "riporta", "riportato", "riportata", "riportano",
            }
            preposizioni = {"nella", "nel", "al", "alla", "la", "il", "sul", "del"}
            prima = [
                _normalize(str(words[k]["word"]))
                for k in range(max(0, indice_slide - 4), indice_slide)
            ]
            dopo = [
                _normalize(str(words[k]["word"]))
                for k in range(indice_slide + 1, min(len(words), indice_slide + 4))
            ]
            if any(parola in indizi_richiamo for parola in (*prima, *dopo)):
                continue
            finestra_prima = set(prima[-5:])
            if (
                finestra_prima & verbi_citazione
                and finestra_prima & preposizioni
                # "guarda e andiamo alla slide 15" e' una transizione vera:
                # il verbo iniziale e' un marcatore discorsivo, non un richiamo.
                and not finestra_prima & _TRANSITION_VERBS
            ):
                continue
            after.append(t)
        if after:
            return {total_slides: min(after)}
    return {}


def filter_anchor_remaps(
    anchors: Mapping[int, float],
    proposed: Mapping[int, int],
    min_run: int = 2,
) -> tuple[dict[int, int], list[tuple[int, int]]]:
    """Filtra i rimappi *slide parlata -> slide del PDF* proposti da una verifica.

    Le ancore "slide N" sono vincoli ad alta precisione: un rimappo va applicato
    solo se è una DERIVA REALE della numerazione, cioè una run contigua (in
    ordine temporale) di almeno ``min_run`` ancore sfasate dello STESSO delta
    (es. copertina esclusa: tutte +1; slide del PDF saltata a metà narrazione:
    tutte le successive +1). È la stessa regola dell'euristica deterministica
    (``semantic_sync.verify_anchor_mapping_embedding``).

    I rimappi ISOLATI, invece, sono quasi sempre falsi positivi: il contenuto
    subito dopo l'annuncio è già quello della slide SUCCESSIVA, quindi ogni
    test di contenuto (embeddings) la preferisce alla slide annunciata
    (caso tipico: copertina con OCR illeggibile, "passiamo alla slide 1" seguito
    dal tema della slide 3). Per questo un rimappo isolato viene accettato solo
    se le altre ancore NON confermano la numerazione parlata (nessuna evidenza
    di identità, caso in cui l'unico segnale disponibile è il contenuto);
    quando invece almeno 2 ancore si confermano da sole, l'isolato è un falso
    positivo e viene rifiutato.

    La 'slide 1' parlata non è MAI rimappabile: la slide 1 reale è sempre a
    0.0s, quindi il suo riferimento non è un confine di transizione.

    Args:
        anchors: ancore pronunciate ``{slide_parlata: tempo}``.
        proposed: rimappi proposti ``{slide_parlata: slide_pdf}``.
        min_run: ancore minime (contigue, stesso delta) per una deriva reale.

    Returns:
        ``(accettati, rifiutati)``: ``accettati`` è ``{slide_parlata: slide_pdf}``
        con i soli rimappi da applicare, ``rifiutati`` la lista di tuple
        ``(slide_parlata, slide_proposta)`` scartate (per il log del chiamante).
    """
    ordered = sorted(anchors.items(), key=lambda kv: kv[1])
    deltas = [(s, proposed.get(s, s) - s) for s, _ in ordered]

    accepted: dict[int, int] = {}
    for i, (s, delta) in enumerate(deltas):
        if delta == 0:
            continue
        run = [s]
        j = i + 1
        while j < len(deltas) and deltas[j][1] == delta:
            run.append(deltas[j][0])
            j += 1
        if len(run) >= min_run:
            for rs in run:
                accepted[rs] = proposed[rs]

    aligned = sum(1 for _, delta in deltas if delta == 0)
    rejected: list[tuple[int, int]] = []
    for s, delta in deltas:
        if delta == 0 or s in accepted:
            continue
        if aligned >= 2:
            # Le altre ancore confermano la numerazione parlata: il rimappo
            # isolato è il contenuto della slide successiva, non una deriva.
            rejected.append((s, proposed[s]))
        else:
            # Nessuna evidenza di identità: l'unico segnale è il contenuto,
            # già filtrato dal validatore semantico.
            accepted[s] = proposed[s]

    # La slide 1 reale è sempre a 0.0s: il suo riferimento non è un confine.
    if 1 in accepted:
        rejected.append((1, accepted.pop(1)))
    # Non rimappare UNA slide su slide PDF 1 (chiave slide!=1): 1 non è un
    # confine; rifiuta target==1 e collisioni (due parlate -> stessa PDF).
    for s in list(accepted):
        if accepted[s] == 1:
            rejected.append((s, accepted.pop(s)))
    targets = [accepted.get(s, s) for s in anchors]
    if len(set(targets)) != len(targets):
        # collisione: rimuovi i rimappi non-identità per preservare conteggio
        for s in list(accepted):
            rejected.append((s, accepted.pop(s)))
    return accepted, rejected


def _lis_anchors(refs: dict[int, float]) -> dict[int, float]:
    """Mantiene solo la più lunga sotto-sequenza di riferimenti con slide
    crescenti nel tempo (Longest Increasing Subsequence): scarta anticipazioni
    e citazioni all'indietro che romperebbero l'ordine cronologico."""
    if not refs:
        return {}
    import bisect

    # Nessuna NaN/inf: `not (nan>x)` e' sempre True, avvelenerebbe `last_t`.
    refs = {s: t for s, t in refs.items() if math.isfinite(t)}
    if not refs:
        return {}
    items = sorted(refs.items(), key=lambda kv: (kv[1], kv[0]))
    seq = [s for s, _ in items]
    n = len(seq)
    tails: list[int] = []
    tails_idx: list[int] = []
    prev = [-1] * n
    for i, s in enumerate(seq):
        pos = bisect.bisect_left(tails, s)
        if pos > 0:
            prev[i] = tails_idx[pos - 1]
        if pos == len(tails):
            tails.append(s)
            tails_idx.append(i)
        else:
            tails[pos] = s
            tails_idx[pos] = i
    ordered: list[tuple[int, float]] = []
    # `if tails_idx:` era un guard morto: sopra si esce gia' se refs e' vuoto,
    # quindi n >= 1 e tails_idx ha almeno un elemento (il primo item entra
    # sempre con pos == len(tails) == 0, cioe' in append).
    k = tails_idx[-1]
    while k != -1:
        ordered.append(items[k])
        k = prev[k]
    ordered.reverse()
    # Tempi STRITTAMENTE crescenti: due slide allo stesso istante violerebbero
    # `reconcile_timeline`. `ordered` e' per slide; filtra tempi duplicati.
    result: dict[int, float] = {}
    last_t: float | None = None
    for s, t in sorted(ordered, key=lambda kv: (kv[1], kv[0])):
        if last_t is not None and not (t > last_t):
            continue
        result[s] = t
        last_t = t
    return result


def _complete_from_anchors(
    refs: dict[int, float],
    total_slides: int,
    total_duration: float,
) -> dict[int, float] | None:
    """Costruisce una timeline completa usando le ancore reali (LIS) e
    interpolando linearmente le slide senza riferimento. La Slide 1 è sempre 0.0.
    Restituisce None se le ancore sono troppo poche per una timeline affidabile."""
    anchors = _lis_anchors(refs)
    min_anchors = max(3, (total_slides + 1) // 2)  # slide 1 + ancore richieste
    if len(anchors) + 1 < min_anchors:
        return None

    completed: dict[int, float] = dict(anchors)
    completed[1] = 0.0

    for s in range(2, total_slides + 1):
        if s in completed:
            continue
        lower = [k for k in completed if k < s]
        higher = [k for k in completed if k > s]
        if lower and higher:
            lo, hi = max(lower), min(higher)
            frac = (s - lo) / (hi - lo)
            completed[s] = completed[lo] + frac * (completed[hi] - completed[lo])
        elif higher:
            hi = min(higher)
            completed[s] = max(0.0, completed[hi] - total_duration * 0.02)
        else:
            lo = max(lower)
            step = max(5.0, total_duration * 0.005)
            non1 = sorted(k for k in completed if k != 1)
            if len(non1) >= 2:
                step = max(step, (completed[non1[-1]] - completed[non1[0]]) / max(1, non1[-1] - non1[0]))
            completed[s] = completed[lo] + step
        # Garanzia: strettamente crescente rispetto alla slide precedente
        if completed[s] <= completed[s - 1]:
            completed[s] = completed[s - 1] + max(1.0, total_duration * 0.001)

    # Clamp finale: se l'ultima slide supera la durata dell'audio, si accorcia
    # solo l'INVENTATO. Le ancore sono tempi pronunciati dallo speaker: sono
    # l'unica misura reale della timeline, e riscalarle (come faceva questo
    # codice) sposta l'intero video in silenzio — la verifica frame passerebbe
    # uguale, perché confronta i fotogrammi con una timeline dichiarata che a
    # quel punto è coerente ma sbagliata. I tempi interpolati, invece, sono
    # stime: sono gli unici che si possono accorciare.
    if completed[total_slides] > total_duration:
        for s in sorted((x for x in completed if x not in anchors), reverse=True):
            # Non si accorcia oltre l'inizio precedente, altrimenti il confine
            # si rovescia e l'interpolazione perde senso.
            prev_start = completed.get(s - 1, 0.0)
            room = total_duration - prev_start
            if room <= 0:
                return None  # nessuno spazio: lascia decidere reconcile_timeline
            if completed[s] > total_duration:
                completed[s] = max(prev_start, total_duration - min(room, 1.0))
        # Ricostruisce la crescenza stretta sui confini appena accorciati. Può
        # riportare l'ultima slide oltre la durata: in quel caso reconcile non
        # valida la timeline e la funzione rinuncia, che è la risposta giusta
        # (meglio nessuna timeline che una timeline spostata).
        for s in range(2, total_slides + 1):
            if completed[s] <= completed[s - 1]:
                completed[s] = completed[s - 1] + 1e-3
        for s in sorted(completed, reverse=True):
            if s in anchors and completed[s] > total_duration:
                # Un'ancora oltre la durata dell'audio non ha risposta corretta:
                # spostarla falserebbe la misura dello speaker, ignorarla
                # renderebbe la timeline monotona. Si rinuncia.
                return None

    try:
        reconcile_timeline(completed, total_slides, total_duration)
    except ValueError:
        return None
    return completed


# =====================================================================
# UTILITY
# =====================================================================
# Numeri cardinali italiani (per "slide tre", "slide undici", ...)
# Nota: chiavi SENZA accenti (la normalizzazione li rimuove)
_ITALIAN_NUMBERS_BASE = {
    "uno": 1,
    "due": 2,
    "tre": 3,
    "quattro": 4,
    "cinque": 5,
    "sei": 6,
    "sette": 7,
    "otto": 8,
    "nove": 9,
    "dieci": 10,
    "undici": 11,
    "dodici": 12,
    "tredici": 13,
    "quattordici": 14,
    "quindici": 15,
    "sedici": 16,
    "diciassette": 17,
    "diciotto": 18,
    "diciannove": 19,
    "venti": 20,
    "ventuno": 21,
    "ventidue": 22,
    "ventitre": 23,
    "ventiquattro": 24,
    "venticinque": 25,
    "ventisei": 26,
    "ventisette": 27,
    "ventotto": 28,
    "ventinove": 29,
    "trenta": 30,
    # Varianti di trascrizione Whisper comuni (misheard):
    "nonna": 9,  # per "nona slide" trascritto "nonna slide"
    # Numeri detti in italiano ma trascritti in inglese (run del 13/10:
    # "Passiamo alla slide set" per "sette": l'ancora della slide 7 persa,
    # confine stimato 25s prima del vero annuncio):
    "tree": 3,  # per "tre"
    "three": 3,
    "six": 6,  # per "sei"
    "set": 7,  # per "sette"
    "seven": 7,
}

# Stem di "slide" osservati nelle fusioni Whisper ("slaidotto", "slaib6"):
# per gli scheletri corti (2 consonanti) lo stem noto è il vincolo che
# evita falsi positivi su parole comuni ("sloveno" -> "veno" -> "nv" = 9).
_SLIDE_FUSED_STEMS = frozenset({"sla", "slai", "slay", "slaid", "slad"})

# Ordinali italiani, forma maschile e femminile ("terza diapositiva").
# La normale elisione dei composti vale anche qui (21° = "ventunesimo").
_ITALIAN_ORDINALS_UNITS = {
    1: ("primo", "prima"),
    2: ("secondo", "seconda"),
    3: ("terzo", "terza"),
    4: ("quarto", "quarta"),
    5: ("quinto", "quinta"),
    6: ("sesto", "sesta"),
    7: ("settimo", "settima"),
    8: ("ottavo", "ottava"),
    9: ("nono", "nona"),
    10: ("decimo", "decima"),
    11: ("undicesimo", "undicesima"),
    12: ("dodicesimo", "dodicesima"),
    13: ("tredicesimo", "tredicesima"),
    14: ("quattordicesimo", "quattordicesima"),
    15: ("quindicesimo", "quindicesima"),
    16: ("sedicesimo", "sedicesima"),
    17: ("diciassettesimo", "diciassettesima"),
    18: ("diciottesimo", "diciottesima"),
    19: ("diciannovesimo", "diciannovesima"),
}

_ITALIAN_ORDINALS_TENS = {
    20: "ventesimo",
    30: "trentesimo",
    40: "quarantesimo",
    50: "cinquantesimo",
    60: "sessantesimo",
    70: "settantesimo",
    80: "ottantesimo",
    90: "novantesimo",
}


def _generate_italian_numbers() -> dict:
    """Genera i numeri cardinali e ordinali italiani da 1 a 99.

    Estende il dizionario base con le combinazioni trentuno..novantanove,
    generando le forme corrette con elisione dell'ultima vocale del decine
    (es. 'trenta' + 'uno' -> 'trentuno'). Gli ordinali sono generati in
    entrambi i generi (es. 'terzo'/'terza' -> 3).
    """
    units = {
        1: "uno",
        2: "due",
        3: "tre",
        4: "quattro",
        5: "cinque",
        6: "sei",
        7: "sette",
        8: "otto",
        9: "nove",
    }
    tens = {
        30: "trenta",
        40: "quaranta",
        50: "cinquanta",
        60: "sessanta",
        70: "settanta",
        80: "ottanta",
        90: "novanta",
    }

    numbers = dict(_ITALIAN_NUMBERS_BASE)
    for t, tens_word in tens.items():
        for u, unit_word in units.items():
            # Regola italiana: elisione dell'ultima vocale del decine
            # solo se l'unità inizia per vocale (uno, otto)
            if unit_word[0] in "aeiou":
                tens_stem = tens_word[:-1]  # rimuovi l'ultima vocale
                numbers[tens_stem + unit_word] = t + u
            else:
                numbers[tens_word + unit_word] = t + u
        numbers[tens_word] = t  # anche la forma piena (es. "quaranta")

    # Ordinali: unità 1..19 dirette, decine piene 20..90, combinazioni 21..99
    for n, (m, f) in _ITALIAN_ORDINALS_UNITS.items():
        numbers[m] = n
        numbers[f] = n
    for d, tens_word in _ITALIAN_ORDINALS_TENS.items():
        numbers[tens_word] = d
        numbers[tens_word[:-1] + "a"] = d  # forma femminile (es. "trentesima")
        # 21° = "ventunesimo": usa la decina cardinale + suffisso ordinale
        tens_card = "venti" if d == 20 else tens[d]
        for u, (um, uf) in {
            1: ("unesimo", "unesima"),
            2: ("duesimo", "duesima"),
            3: ("treesimo", "treesima"),
            4: ("quattresimo", "quattresima"),
            5: ("cinquesimo", "cinquesima"),
            6: ("seiesimo", "seiesima"),
            7: ("settesimo", "settesima"),
            8: ("ottesimo", "ottesima"),
            9: ("novesimo", "novesima"),
        }.items():
            if um[0] in "aeiou":  # elisione: venti + unesimo -> ventunesimo
                tens_stem = tens_card[:-1]
                m_comp = tens_stem + um
                f_comp = tens_stem + uf
            else:
                m_comp = tens_card + um
                f_comp = tens_card + uf
            numbers[m_comp] = d + u
            numbers[f_comp] = d + u

    numbers["cento"] = 100
    numbers["centesimo"] = 100
    numbers["centesima"] = 100
    return numbers


_ITALIAN_NUMBERS = _generate_italian_numbers()


@lru_cache(maxsize=16384)
def _number_from_word(word: str) -> int | None:
    """
    Estrae un numero intero da una parola normalizzata:
    cifre ("3", "3,") oppure cardinali italiani ("tre", "undici").
    Restituisce None se non è un numero.

    Memoizzata: e' pura e la stessa parola ("tre", "slide", "3.") torna
    decine di volte in ogni scansione del parlato.
    """
    # "1.5" e' un decimale, "3-4" un intervallo, "2/3" una frazione:
    # buttare via i separatori li trasformava in slide 15, 34, 23 e poteva
    # creare ancore lontanissime da qualunque transizione reale.
    # Due cifre separate da QUALUNQUE non-cifra (. , ; : ! ? ... separatori
    # composti, cifre Unicode arabo-indico/fullwidth) non sono un numero:
    # prima si compattavano in slide-fantasma (es. '3;4'->34).
    # `[0-9]` non `\d`: `\d` matcha cifre Unicode (esempi U+0664, U+FF14) che
    # poi `[^0-9]` toglierebbe, fondendo due ASCII in un numero inesistente.
    if re.search(r"[0-9][^0-9]+[0-9]", word):
        return None
    # Cifre Unicode (U+0664, U+FF14, ...) non sono numeri da fondere con
    # quelle ASCII: prima `[^0-9]` le toglieva producendo slide-fantasma.
    if any(c.isdigit() and not c.isascii() for c in word):
        return None
    num_clean = re.sub(r"[^0-9]", "", word)
    if num_clean:
        # Solo parole che SONO un numero, non contengono una cifra: `x3`,`3x`,
        # `abc3`,`v3`,`slitta3` -> None. `[^\W\d_]` matcha una lettera.
        if re.search(r"[^\W\d_]", word):
            return None
        # `+`/`-`/`_` non sono cifre ne' lettere: `-3,+3,3_,_3,3-` -> None.
        if re.search(r"[+\-_]", word):
            return None
        return int(num_clean)
    return _ITALIAN_NUMBERS.get(word)


# Sostituzioni degli accenti italiani in un colpo solo: `str.translate` su una
# tabella costruita una volta al posto di un dizionario ricreato e di 7
# `.replace()` a ogni parola (erano ~290k chiamate per una run).
_ACCENTI_ITALIANI = str.maketrans({
    "à": "a",
    "è": "e",
    "é": "e",
    "ì": "i",
    "ò": "o",
    "ù": "u",
})


@lru_cache(maxsize=32768)
def _normalize(word: str) -> str:
    """Normalizza una parola: lowercase, senza accenti, senza punteggiatura.

    Memoizzata (`lru_cache`): e' pura e riceve gli stessi token decine di
    volte (le scansioni delle ancore, dei conteggi e dei cicli ripassano
    tutte sulle stesse parole). Misurato su una run reale: da 47.967
    normalizzazioni a poche migliaia di calcoli veri.
    """
    # Rimuovi punteggiatura, MA conserva cio' che sta FRAMMA DUE CIFRE:
    # "1.5"/"3-4" devono arrivare a `_number_from_word` come numeri non validi,
    # non diventare "15"/"34" gia' qui.
    w = re.sub(r"(?<!\d)[^\w\s](?!\d)", "", word.lower().strip())
    # Rimuovi accenti comuni italiani
    return w.translate(_ACCENTI_ITALIANI)


@lru_cache(maxsize=8192)
def _fine_frase(word: str) -> bool:
    """True se il token E' un separatore di frase ('.', '?', '!' o ripetuti).

    Va applicato al testo GREZZO: `_normalize` butta via la punteggiatura, quindi
    non puo' piu' dire dove finisce la frase. Un punto ATTACCATO al numero
    ("tre.") non chiude: e' la fine della parola, non una frase nuova. Le
    virgole non chiudono ("slide, come potete vedere, la numero tre").
    """
    # Token BPE di Whisper possono chiudere con parentesi/virgolette: ".)",
    # "…)", '."', ".,". Si ripuliscono QUEI residui, non le lettere.
    # Un solo regex a finalita' mista (virgole, virgolette, parentesi)
    # evita l'ordine degli `rstrip`: 'slide.",' chiude, 'slide,' no.
    w = re.sub(r"[\s)\"'\]\},;\u00bb\u201d\u2019\u00ab]+$", "", word)
    separatori = ".?!…;\u00bb\u201d\u2019"  # U+2026 ellissi; `;` separa clausa; chiusure
    # `;` autonomo o attaccato chiude come `.`, non va rimosso poi ignorato.
    if re.fullmatch(r";+", word.strip()) or word.strip().endswith(";"):
        return True
    return bool(w) and all(c in separatori for c in w)


@lru_cache(maxsize=8192)
def _termina_frase(word: str) -> bool:
    """True se la parola finisce con punteggiatura di fine frase.

    Whisper attacca spesso il punto alla parola ("la slide. il numero 4"):
    il guard sul solo token del numero non basta, bisogna chiudere anche
    quando e' la parola "slide"/"pagina" ad avere il punto attaccato.
    Un numero con punto ("3.") e' invece un numero valido: per questo il
    controllo si applica alla parola CHIAVE, non a quella del numero.
    """
    w = re.sub(r"[\s)\"'\]\},;\u00bb\u201d\u2019\u00ab]+$", "", word)
    # `;` finale chiude la clausa (come `.`), non va rimosso e ignorato.
    if word.rstrip().endswith(";"):
        return True
    return bool(w) and w[-1] in ".?!…;\u00bb\u201d\u2019"


def _preceded_by_slide_word(words: list[Word], idx: int, lookback: int = 8) -> bool:
    """True se una parola slide precede ``words[idx]`` nella STESSA frase.

    La finestra (8 parole) coincide con quella del pattern 1 ("slide N"): se un
    numero è preceduto da una parola slide entro questa distanza appartiene
    già a una frase "slide N" e non deve essere rilevato dal pattern 2
    ("N ... slide"). La ricerca pero' si ferma a una congiunzione: in
    "slide 2 e poi 3 slide" la slide della prima frase non governa il 3.
    """
    for w in reversed(words[max(0, idx - lookback) : idx]):
        parola = _normalize(w["word"])
        if not parola:
            # La punteggiatura da' fine alla frase: `_COUNT_BREAKS` contiene
            # "." e "," ma `_normalize` li rende "" prima del confronto.
            return False
        # Stessa regola di `_preceded_by_page_word`: un verbo di transizione
        # chiude la frase, altrimenti il numero precedente apparterrebbe alla
        # frase nuova ("slide 2 passiamo nove la slide" non e' "preceduto da slide").
        if parola in _TRANSITION_VERBS:
            return False
        if parola in _COUNT_BREAKS:
            # "slide 2 e 3 slide" e' un'ellissi: il 3 e' una transizione
            # nuova, con la parola "slide" subito dopo. In "slide 2 e 3,
            # passiamo alla slide 4" invece la "slide" dopo il 3 appartiene
            # alla frase successiva: li' NON si interrompe la ricerca, e il
            # 3 resta della slide 2 (nessun'ancora fantasma sulla 4).
            if any(
                _is_slide_word(words[j]["word"])
                for j in range(idx + 1, min(idx + 3, len(words)))
            ):
                return False
            continue
        if _is_slide_word(w["word"]):
            return True
    return False


@lru_cache(maxsize=8192)
def _skeleton(word: str) -> str:
    """Scheletro consonantico: vocali rimosse, doppie unite ("tridici" -> "trdc")."""
    cons = re.sub(r"[aeiou]", "", word)
    return re.sub(r"(.)\1+", r"\1", cons)


def _build_skeleton_numbers() -> dict[str, int]:
    """Mappa scheletro consonantico -> numero, solo scheletri NON ambigui.

    Whisper mangia o aggiunge vocali nelle forme fuse ("slaritridici" per
    "slide tredici"): lo scheletro resta uguale ("trdc"). Se due numeri
    diversi condividono lo scheletro ("venti"/"ventotto" -> "vnt") lo
    scheletro viene escluso: meglio perdere un'ancora che crearne una
    sbagliata (un falso numero sposta un confine di minuti).
    """
    candidati: dict[str, set[int]] = {}
    for numero, val in _ITALIAN_NUMBERS.items():
        if val is None or val < 2:
            continue
        skel = _skeleton(numero)
        # Sotto 2 consonanti tutto collide ("d", "s"): esclusi sempre. A 2
        # consonanti vale solo l'univocità ("tr" è solo 3, "nv" solo 9;
        # "st" è 7 e 6, "dc" è 10 e 12: ambigui, esclusi).
        if len(skel) < 2:
            continue
        candidati.setdefault(skel, set()).add(val)
    return {skel: next(iter(vals)) for skel, vals in candidati.items() if len(vals) == 1}


_SKELETON_NUMBERS = _build_skeleton_numbers()


@lru_cache(maxsize=16384)
def _is_slide_word(word: str) -> bool:
    """
    True se ``word`` è "slide"/"diapositiva" o una variante fonetica ASR.

    Il modello di trascrizione (faster-whisper/OpenVINO) deforma spesso "slide"
    in base alla pronuncia italiana: "sla", "asl", "sallay", "slaib",
    "slayd", "slade", ... Oltre al match esatto in ``_SLIDE_WORDS``,
    riconosce le varianti che iniziano letteralmente per "sl" (la grafia
    della pronuncia all'italiana di "slide" è sempre "sl..."): questo
    esclude le parole comuni tipo "solo"/"salvo"/"sale" che contengono la
    sottosequenza consonantica "sl" ma non iniziano con essa, e
    ``_NOT_SLIDE_WORDS`` esclude le parole che iniziano davvero per "sl"
    ("slitta", "slogan", ...). Il falso positivo residuo è mitigato dal
    chiamante, che richiede sempre un numero di slide adiacente (o incorporato,
    es. "slaib6").

    Riconosce anche le varianti FUSE con numero italiano: "Slaidotto"
    ("slide otto"), "Slaidue", "Slaitre", ... (Whisper fonde numero e
    "slide" nella stessa parola). La digit-check è già coperta da
    ``_embedded_slide_number`` ("slaib6").
    """
    w = _normalize(word)
    if not w:
        return False
    if w in _NOT_SLIDE_WORDS or re.sub(r"[0-9]+$", "", w) in _NOT_SLIDE_WORDS:
        return False
    if w in _SLIDE_WORDS:
        return True
    if _embedded_slide_number(w) is not None:
        return True
    if not (3 <= len(w) <= 7):
        return False
    if not w.startswith("sl"):
        return False
    return _skeleton(w).startswith("sl") and len(_skeleton(w)) <= 4


@lru_cache(maxsize=8192)
def _embedded_slide_number(w_norm: str) -> int | None:
    """Numero di slide incorporato in una variante fusa, o None.

    Estrae il numero da una parola "sl..." senza separatore:
    - forma digitale: "slaib6" -> 6 (via ``_number_from_word``);
    - forma fusa italiana: "slaidotto" -> 8, "slaitre" -> 3.

    Lo stem "sl..." deve restare di almeno 3 caratteri e il suffisso deve
    essere un numero italiano valido >= 2 (evita falsi positivi tipo "una",
    "sei" dentro parole comuni). Il chiamante verifica comunque che il
    numero sia nel range delle slide del PDF.
    """
    if not w_norm.startswith("sl"):
        return None
    # Forma digitale FUSA dopo uno stem slide: "slaib6"->6. NON una cifra su
    # parola estranea ("slitta3"->None): stem escluso / non-slide. `_number_from_word`
    # puro non basta (rifiuta lettere+cifra).
    m = re.search(r"[0-9]+$", w_norm)
    if m:
        stem = w_norm[: m.start()]
        if stem in _NOT_SLIDE_WORDS:
            return None
        if len(stem) >= 3 and stem.startswith("sl") and _skeleton(stem).startswith("sl"):
            return int(m.group())
    for stem_len in range(3, len(w_norm)):
        suffix = w_norm[stem_len:]
        val = _ITALIAN_NUMBERS.get(suffix)
        if val is not None and val >= 2 and w_norm[:stem_len].startswith("sl"):
            return cast(int, val)
    # Fallback tollerante: Whisper mangia o aggiunge vocali nelle forme fuse
    # ("slaritridici" per "slide tredici", run del 13/10: ancora della slide
    # 13 persa, confine stimato con la slide mostrata in anticipo). Si
    # confrontano gli scheletri consonantici: "tridici" e "tredici" hanno
    # entrambi scheletro "trdc". Solo scheletri non ambigui
    # (``_SKELETON_NUMBERS``): se lo scheletro vale per due numeri diversi,
    # non si indovina. I vincoli (suffisso lungo, stem "sl", range verificato
    # dal chiamante) evitano che parole comuni diventino ancore.
    for stem_len in range(3, len(w_norm)):
        suffix = w_norm[stem_len:]
        if len(suffix) < 3 or not w_norm[:stem_len].startswith("sl"):
            continue
        skel = _skeleton(suffix)
        val = _SKELETON_NUMBERS.get(skel)
        # Scheletri corti (2 consonanti: "tr", "nv"): solo con stem noto da
        # mishearing ("slai", non "slo" di "sloveno"), altrimenti parole
        # comuni diventerebbero ancore.
        if val is not None and (len(skel) >= 3 or w_norm[:stem_len] in _SLIDE_FUSED_STEMS):
            return val
    return None


def repetition_loops(
    words: list[Word], min_repeats: int = 6, max_cycle: int = DEFAULT_MAX_LOOP_CYCLE_WORDS
) -> list[tuple[float, float]]:
    """Zone di testo inaffidabile: ciclo ripetuto identico (allucinazioni ASR).

    Il beam greedy in zone difficili ripete lo stesso ciclo ("la c' la c'..."
    per 15s invece di "Passiamo alla slide 3", run del 13/10): le parole lì
    non descrivono l'audio e vanno ritrascritte col beam accurato. Nel parlato
    naturale 6+ ripetizioni dello stesso ciclo non succedono ("molto molto"
    si ferma a 1): sopra soglia è quasi sempre il decoder, non l'oratore.

    Il ciclo non è solo di 1-3 parole: il greedy ripete anche frasi intere, e
    per questo ``max_cycle`` arriva a ``DEFAULT_MAX_LOOP_CYCLE_WORDS``. Nella
    run del 14/10 la frase di 11 parole "la tecnologia è un semplice strumento
    al nostro servizio o finisce" è comparsa 6 volte in 15.8s, cancellando
    l'annuncio "Passiamo alla slide 10" (16:56): con il limite a 3 parole la
    zona non veniva ritrascritta e la slide 10 restava l'unico confine stimato
    dal contenuto, 40s in ritardo. La soglia delle ripetizioni resta 6, quindi
    estendere il ciclo non rende il rilevatore più aggressivo sulle parole
    singole.
    """
    norm = [_normalize(str(w.get("word", ""))) for w in words]
    # Le parole arrivano anche dalla cache: un tempo scritto come stringa o
    # corrotto faceva sollevare ValueError qui, durante la ricerca delle zone
    # da ritrascrivere, interrompendo la pipeline prima di qualsiasi avviso.
    # La lista deve restare allineata a `norm`, quindi si usa 0.0 per la voce
    # non databile invece di saltarla.
    times: list[float] = []
    for w in words:
        try:
            istante = float(w.get("start", 0.0))
        except (KeyError, TypeError, ValueError, OverflowError):
            istante = 0.0
        times.append(istante if math.isfinite(istante) else 0.0)
    n = len(norm)
    zone: list[tuple[float, float]] = []
    for size in range(1, max_cycle + 1):
        i = 0
        while i + size <= n:
            ciclo = norm[i:i + size]
            if not all(ciclo):
                i += 1
                continue
            j = i + size
            while j + size <= n and norm[j:j + size] == ciclo:
                j += size
            ripetizioni = (j - i) // size
            if ripetizioni >= min_repeats:
                zone.append((times[i], times[j - 1]))
                i = j
            else:
                i += 1
    if not zone:
        return []
    zone.sort()
    fuse: list[list[float]] = [[zone[0][0], zone[0][1]]]
    for lo, hi in zone[1:]:
        if lo <= fuse[-1][1] + 1.0:
            fuse[-1][1] = max(fuse[-1][1], hi)
        else:
            fuse.append([lo, hi])
    return [(lo, hi) for lo, hi in fuse]


def anchor_gaps(
    anchors: Mapping[int, float], total_slides: int
) -> list[tuple[list[int], float, float]]:
    """Buchi sequenziali localizzabili: ``[(slide_mancanti, inizio_zona, fine_zona)]``.

    Una slide mancante è un buco solo se ha ancore su ENTRAMBI i lati (la 1
    parte sempre da 0.0): la zona da ritrascrivere va dall'ancora precedente
    alla successiva. Buchi consecutivi condividono la stessa zona (una sola
    ritrascrizione per zona). In coda senza ancora a destra non si localizza
    nulla e il comportamento resta quello attuale (stima per contenuto).
    """
    known: dict[int, float] = {1: 0.0}
    for s, t in anchors.items():
        if 1 <= s <= total_slides:
            known[s] = float(t)
    zone: dict[tuple[float, float], list[int]] = {}
    for n in range(2, total_slides + 1):
        if n in known:
            continue
        prev = [s for s in known if s < n]
        nxt = [s for s in known if s > n]
        if not prev or not nxt:
            continue
        lo, hi = known[max(prev)], known[min(nxt)]
        if hi > lo:
            zone.setdefault((lo, hi), []).append(n)
    return [(missing, lo, hi) for (lo, hi), missing in sorted(zone.items())]


def _median(values: list[float]) -> float:
    """Mediana di una lista non vuota (la media dei due centrali se pari)."""
    ordered = sorted(values)
    n = len(ordered)
    if not n:
        return 0.0
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def tail_recovery_zone(
    anchors: Mapping[int, float],
    total_slides: int,
    total_duration: float,
    ratio: float = DEFAULT_TAIL_RECOVERY_RATIO,
    min_seconds: float = 5.0,
) -> tuple[list[int], float, float] | None:
    """Zona di coda da ritrascrivere: l'annuncio distrutto dell'ultima slide.

    ``anchor_gaps`` localizza i buchi INTERNI (ancora a sinistra **e** a
    destra). La transizione finale non ha un'ancora a destra — a destra c'è solo
    la fine dell'audio — quindi non veniva mai ritrascritta: se il beam greedy
    distruggeva l'annuncio dell'ultima slide **senza** produrre un ciclo
    ripetuto (l'unico altro modo di aprire una zona), quell'ancora era perduta e
    la slide restava stimata dal contenuto. Il caso del 14/10 lo mostra: la
    transizione finale è stata recuperata solo perché il decoder aveva ripetuto
    una frase sei volte nella stessa zona, e quel recupero dipende da un difetto
    del decoder, non da una regola.

    La zona si limita con la CADENZA degli annunci già noti (mediana degli
    intervalli fra ancore): l'annuncio della slide successiva cade dopo la
    sezione precedente, che è lunga circa come le altre, per ``ratio`` volte.
    Una cadenza non misurabile (una sola ancora, o tutte le ancore nello stesso
    istante) significa che non si sa dove cercare: in quel caso la zona non si
    apre, invece di aprirne una a caso su tutta la coda. La zona copre la PRIMA
    slide senza ancora della coda, che è la più utile (chiude anche la durata
    della slide precedente); con più slide mancanti le altre restano stimate e
    il log lo dice.

    Cosa NON promette: che l'annuncio ci sia. La zona è un'IPOTESI su dove può
    stare — il chiamante la dichiara nel log — e se dentro non c'è nessuna
    menzione non si inventa niente: si è speso tempo, non credibilità.

    Args:
        anchors: ``{slide: tempo}`` delle ancore già trovate (la slide 1 non è
            un'ancora: se c'è vale il suo 0.0 come riferimento di cadenza).
        total_slides: slide del deck, per delimitare l'insieme delle mancanti.
        total_duration: durata dell'audio: la zona non esce mai da lì.
        ratio: quante cadenze dopo l'ultima ancora si va a cercare.
        min_seconds: sotto questa larghezza la zona non si apre: un annuncio
            non sta in due secondi di parlato.

    Returns:
        ``(slide_senza_ancora, inizio_secondi, fine_secondi)`` oppure None.
    """
    known: dict[int, float] = {
        int(s): float(t) for s, t in anchors.items() if 1 <= int(s) <= total_slides
    }
    if not known or total_duration <= 0:
        return None
    last_slide = max(known)
    missing = [s for s in range(last_slide + 1, total_slides + 1)]
    if not missing:
        return None  # la coda è ancorata: non c'è nessun annuncio da cercare
    times = sorted(known.values())
    gaps = [b - a for a, b in pairwise(times) if b > a]
    if not gaps:
        return None  # cadenza non misurabile: non si sa dove cercare
    lo = known[last_slide]
    hi = min(float(total_duration), lo + ratio * _median(gaps))
    if hi - lo < min_seconds:
        return None
    return missing, lo, hi


# =====================================================================
# AUTO-DETECTION FLUSSO (word-level)
# =====================================================================
def detect_flow_from_words(
    words: list[Word],
    window_seconds: float = 2.0,
) -> str | None:
    """
    Determina il flusso di sincronizzazione analizzando le parole raw:

    - ``"slide-audio"`` se appare "slide N" (N in cifre o in parole italiane,
      es. "slide tre") oppure un numero seguito da "slide"/"diapositiva"
    - ``"audio-slide"`` se appare "passiamo/procediamo/andiamo ... blocco
      successivo/prossimo"
    - ``None`` se nessun pattern chiaro (il chiamante applica il fallback)

    Sostituisce la regex su ``slide\\s*\\d+`` che non riconosceva i numeri
    in parole ("slide tre").
    """
    triggers = {"passiamo", "procediamo", "andiamo"}

    for i, w in enumerate(words):
        w_norm = _normalize(w["word"])

        # slide-audio: "slide N" (cifre, parole o forma fusa "slaidotto")
        if (
            _is_slide_word(w["word"])
            and not _is_closing_recap(words, i)
        ):
            if _embedded_slide_number(w_norm) is not None:
                return "slide-audio"  # numero fuso: il punto finale e' parte del token
            if _termina_frase(w["word"]):
                continue
            # Finestra di 8 parole, non 4: `_collect_slide_mentions` guarda
            # finche' 8 per riconoscere "slide, come potete vedere, la numero
            # tre" (cfr. il commento di quel punto). Con 4 la detection non
            # riconosceva la stessa frase, il flusso restava "auto" e la
            # regex sulla trascrizione compatta — che conosce solo le cifre —
            # non trovava "numero tre": si restava senza ancore, e le ancore
            # deterministiche, che erano li', non venivano mai usate.
            for j in range(i + 1, min(i + 8, len(words))):
                if _fine_frase(words[j]["word"]):
                    break
                # "la numero tre" e' un annuncio, non un conteggio: il
                # determinante e' separato dal numero dalla parola "numero".
                prima_del_numero = _normalize(words[j - 1]["word"]) if j > 0 else ""
                if _preceded_by_determiner(words, j) and prima_del_numero != "numero":
                    continue  # "le 13 slide del documento" e' un conteggio
                if _number_from_word(_normalize(words[j]["word"])) is not None:
                    return "slide-audio"

        # slide-audio: numero prima di "slide" (es. "nove ... la slide")
        # `pagina 3 del libro ... la slide` e' una citazione, non un annuncio:
        # senza questo controllo il flusso restava slide-audio e le vere
        # transizioni "passiamo al blocco successivo" non venivano cercate.
        if (
            _number_from_word(w_norm) is not None
            and not _preceded_by_determiner(words, i)
            and not _preceded_by_page_word(words, i)
            and not _preceded_by_slide_word(words, i)
        ):
            for j in range(i + 1, min(i + 7, len(words))):
                if _fine_frase(words[j]["word"]):
                    break
                if _is_slide_word(words[j]["word"]) and not _is_closing_recap(words, j):
                    return "slide-audio"

        # audio-slide: "passiamo ... blocco successivo"
        if w_norm in triggers and _find_block_transition(words, i, window_seconds) is not None:
            return "audio-slide"

    return None


# =====================================================================
# GARANZIA DI DURATA MINIMA (anti-flicker sulla timeline ordinata)
# =====================================================================
# Spostamento minimo che vale la pena applicare: sotto questa soglia è rumore
# numerico (i confini arrivano da medie di similarità, non da misure esatte).
# Senza questa soglia il ciclo registrava spostamenti nulli o all'indietro di
# 1e-13s ("slide 14: 544.1->544.1s") e consumava le passate senza cambiare
# nulla.
_MIN_BOUNDARY_MOVE_SECONDS = 0.05


def anti_flicker_floor(semantic_min_duration: float) -> float:
    """Soglia unica dell'anti-flicker per tutti i flussi.

    Il fondo di leggibilità non basta da solo: se l'utente alza la durata
    minima semantica, il pavimento segue (2x), altrimenti una slide al fondo
    resterebbe comunque sotto la granularità del posizionamento.
    """
    return max(DEFAULT_MIN_SEGMENT_SECONDS, 2 * semantic_min_duration)


def enforce_min_durations(
    timeline: dict[int, float],
    total_duration: float,
    min_seconds: float,
    anchors: Mapping[int, float] | None = None,
    max_passes: int = 3,
) -> tuple[dict[int, float], list[tuple[int, float, float]]]:
    """Garanzia di durata minima: nessuna slide mostrata per un lampo.

    Una slide che resta a video 1-4 secondi è illeggibile. Qui le slide troppo
    corte vengono allungate spostando SOLO i confini NON ancorati, cioè gli
    start delle slide senza un'ancora "slide N" pronunciata (vincolo a
    precisione assoluta: mai toccato). Ogni spostamento rispetta due regole:

      - lo start resta strettamente dopo la slide precedente;
      - nessuna slide vicina scende sotto ``min_seconds`` (lo spazio si prende
        solo da chi ne ha in abbondanza).

    Se nessun confine è spostabile (slide incastrata tra due ancore pronunciate)
    la slide resta corta e NON viene inventata una posizione: il chiamante la
    segnala con l'avviso sulle durate minime.

    Attenzione: la durata garantita NON è una durata misurata. Il tempo dato a
    una slide corta viene preso alle vicine, quindi vale per leggibilità, non
    perché il parlato lo sostenga: chi chiama deve poterlo dire (vedi
    ``main._floor_report``).

    Args:
        timeline: ``{slide: start}`` completo 1..N, strettamente crescente.
        total_duration: durata dell'audio (fine dell'ultima slide).
        min_seconds: durata minima desiderata per ogni slide.
        anchors: ancore pronunciate ``{slide: tempo}``: start NON spostabili.
        max_passes: passate massime (uno spostamento può creare un nuovo corto).

    Returns:
        ``(timeline aggiornata, spostamenti)`` dove ``spostamenti`` è la lista
        di ``(slide, vecchio_start, nuovo_start)`` per i soli confini spostati
        DAVVERO (oltre ``_MIN_BOUNDARY_MOVE_SECONDS``): un confine fermo al
        decimillesimo di secondo non è uno spostamento e non viene registrato.
    """
    anchor_set = set(anchors or {})
    work = {s: float(t) for s, t in timeline.items()}
    ordered = sorted(work)
    moved: list[tuple[int, float, float]] = []

    for _ in range(max_passes):
        changed = False
        for i, s in enumerate(ordered):
            nxt = ordered[i + 1] if i + 1 < len(ordered) else None
            end = work[nxt] if nxt is not None else total_duration
            if end - work[s] >= min_seconds:
                continue

            # 1) Allunga all'indietro: sposta lo start di QUESTA slide,
            #    prendendo spazio dalla precedente (che resta >= min_seconds).
            if i > 0 and s not in anchor_set:
                prev = ordered[i - 1]
                candidate = min(work[s], end - min_seconds)
                candidate = max(candidate, work[prev] + min_seconds)
                # Il `max` puo' spingere lo start oltre `end - min_seconds`: in
                # quel caso la slide resterebbe corta. Non applicare (ne'
                # dichiarare come "garantito") uno spostamento che non raggiunge
                # la durata minima: il confine resta fermo qui e si prova l'altro
                # ramo; se nessuno allunga, e' il chiamante a segnalare la slide.
                if (
                    end - candidate >= min_seconds - 1e-3
                    and work[s] - candidate > _MIN_BOUNDARY_MOVE_SECONDS
                ):
                    moved.append((s, work[s], candidate))
                    work[s] = candidate
                    changed = True
                    continue

            # 2) Allunga in avanti: ritarda lo start della slide SUCCESSIVA,
            #    se non è un'ancora e se le resta spazio sufficiente.
            if nxt is not None and nxt not in anchor_set:
                candidate = work[s] + min_seconds
                nnext = ordered[i + 2] if i + 2 < len(ordered) else None
                next_end = work[nnext] if nnext is not None else total_duration
                if (
                    next_end - candidate >= min_seconds
                    and candidate - work[nxt] > _MIN_BOUNDARY_MOVE_SECONDS
                ):
                    moved.append((nxt, work[nxt], candidate))
                    work[nxt] = candidate
                    changed = True
                    continue
        if not changed:
            break

    return work, moved


# =====================================================================
# RICONCILIAZIONE TIMELINE (spostata da video.py per disaccoppiamento)
# =====================================================================
def reconcile_timeline(
    timeline_raw: dict[int, float],
    total_slides: int,
    total_duration: float,
) -> list[float]:
    """
    Riconcilia la timeline:
    - clampa i tempi negativi a 0.0
    - esige tempi strettamente crescenti
    - calcola le durate esatte (ultima slide fino alla fine dell'audio)

    Nessun fallback inventato: se la timeline non è valida (tempi non crescenti
    o durate non positive), alza ValueError per interrompere l'esecuzione.

    Returns:
        Lista di durate (una per slide, ordinate).
    """
    # `total_duration` non e' validata sui tempi di slide: `nan <= 0` e'
    # False e la durata non finita finirebbe nell'ultima slide.
    if (
        isinstance(total_duration, bool)
        or not isinstance(total_duration, (int, float))
        or not math.isfinite(float(total_duration))
        or float(total_duration) <= 0
    ):
        raise ValueError(f"Durata audio non finita o non positiva ({total_duration!r}). Timeline non valida.")

    starts = [0.0] * (total_slides + 1)  # indice 0 inutilizzato

    for s_num in range(1, total_slides + 1):
        if s_num not in timeline_raw:
            raise ValueError(
                f"Slide {s_num} mancante dalla timeline. Impossibile sincronizzare senza tutti i timestamp."
            )
        valore = timeline_raw[s_num]
        if isinstance(valore, bool) or not isinstance(valore, (int, float)) or not math.isfinite(float(valore)):
            raise ValueError(
                f"Slide {s_num}: timestamp non finito o non numerico ({valore!r}). "
                "Controlla la trascrizione e la timeline prima di rigenerare il video."
            )
        starts[s_num] = max(0.0, float(valore))

    # Precisione assoluta: ordine strettamente crescente obbligatorio.
    # Se violato la sincronizzazione è impossibile → interrompi.
    for i in range(2, total_slides + 1):
        if starts[i] <= starts[i - 1]:
            raise ValueError(
                f"Sincronizzazione impossibile: la slide {i} a {starts[i]:.1f}s "
                f"non è strettamente dopo la slide {i - 1} a {starts[i - 1]:.1f}s. "
                "Timeline non valida (niente fallback inventati)."
            )

    # Calcola durate esatte
    durations: list[float] = []
    for i in range(1, total_slides + 1):
        dur = starts[i + 1] - starts[i] if i < total_slides else total_duration - starts[i]
        if dur <= 0:
            raise ValueError(
                f"Sincronizzazione impossibile: durata non positiva per la slide {i} ({dur:.1f}s). Timeline non valida."
            )
        durations.append(dur)
        log.info(
            "   -> Slide %d: da %.1fs a %.1fs (durata: %.1fs)",
            i,
            starts[i],
            starts[i] + dur,
            dur,
        )

    return durations
