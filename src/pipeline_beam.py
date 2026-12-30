#!/usr/bin/env python3
"""Scelta del beam automatico e decisione A/B fra le trascrizioni
(P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

from typing import Any

from chunks import Word
from config import (
    AUTO_BEAM_AB_MARGIN,
    AUTO_BEAM_CONFUSABILITY_MAX,
    AUTO_BEAM_PINNED_RATIO,
)
from numeri_json import float_sicuro, numero_finito


def _beam_auto_enabled(args: Any) -> bool:
    """True se la pipeline può scegliere da sola il beam.

    Solo con la decodifica veloce (beam <= 1) e con la scelta automatica
    attiva: se l'utente chiede beam 2-5 ha già scelto l'accuratezza, e non c'è
    nulla da rifare.
    """
    return bool(getattr(args, "auto_beam", True)) and int(args.whisper_beam) <= 1


def _needs_accurate_beam(pinned_slides: int, total_slides: int) -> bool:
    """True quando è il CONTENUTO a decidere la timeline, non le ancore.

    Con la timeline fissata dalle ancore 'slide N' il testo serve solo a
    rifinire confini già decisi, quindi la decodifica greedy è sufficiente.
    Quando le slide vincolate sono poche (o nessuna: senza ancore), i confini
    sono stimati dal testo: lì vale la decodifica di massima accuratezza.

    Args:
        pinned_slides: slide con un'ancora esplicita (la slide 1 non ha ancora)
        total_slides: slide totali
    """
    if total_slides <= 1:
        return False
    pinned_ratio = pinned_slides / (total_slides - 1)
    return pinned_ratio < AUTO_BEAM_PINNED_RATIO


def _beam_escalation_threshold(min_coverage: float) -> float:
    """Copertura sotto la quale si paga la decodifica accurata dell'audio intero.

    Due criteri si sovrappongono e vale il più severo: il criterio qualitativo
    (``AUTO_BEAM_PINNED_RATIO``: sotto quella frazione di slide vincolate sono i
    contenuti a decidere la timeline) e la soglia dichiarata dall'utente con
    ``--min-anchor-coverage``. Serve al log, che deve dire con quale metro si è
    deciso: senza, una run forzata (``AUTO_BEAM_PINNED_RATIO=1.1``) stampa "le
    ancore non bastano" con la copertura piena, e sembra un bug invece di una
    soglia scelta.
    """
    declared = float(min_coverage or 0.0)
    if declared <= 0:
        return AUTO_BEAM_PINNED_RATIO
    return max(AUTO_BEAM_PINNED_RATIO, declared)


def _accurate_beam_worth_it(pinned_slides: int, total_slides: int, min_coverage: float) -> bool:
    """True se vale la pena rifare l'audio INTERO col beam accurato.

    Si chiama DOPO il recupero delle zone cieche, quindi la domanda non è più
    "il testo decide la timeline?" (``_needs_accurate_beam``, che resta il
    criterio qualitativo) ma "il testo che ho adesso basta a vincolarla?".

    Due regole, in OR:

    1. il criterio qualitativo: sotto ``AUTO_BEAM_PINNED_RATIO`` delle slide
       vincolate i confini sono STIMATI dal testo, e lì vale il testo migliore;
    2. la soglia DICHIARATA dall'utente con ``--min-anchor-coverage``: chi
       chiede l'80% di copertura sta dicendo che sotto l'80% il risultato non lo
       accetta. Da quando il recupero arriva prima, quella soglia non decide più
       solo SE fermarsi: decide prima se tentare. Fermare la run senza aver
       provato la decodifica accurata era l'unico esito possibile del caso in cui
       il decoder aveva distrutto metà degli annunci.

    Con ``--min-anchor-coverage 0`` la soglia dichiarata tace e resta il criterio
    qualitativo (la copertura non è una richiesta dell'utente, ma il contenuto
    resta il contenuto). Un deck di una slide sola non ha transizioni: nessuno
    dei due rami scatta.

    Args:
        pinned_slides: slide con un'ancora esplicita (la slide 1 non ha ancora).
        total_slides: slide totali.
        min_coverage: soglia dichiarata (``--min-anchor-coverage``), 0 = tacita.
    """
    if _needs_accurate_beam(pinned_slides, total_slides):
        return True
    transitions = max(total_slides - 1, 0)
    if transitions <= 0:
        return False
    # Stesso verdetto di `_beam_escalation_threshold` (un test lo tiene fermo):
    # scritto così, però, il criterio qualitativo resta quello di
    # `_needs_accurate_beam` invece di essere riscritto qui una seconda volta.
    return pinned_slides / transitions < _beam_escalation_threshold(min_coverage)


def _same_words(a: list[Word], b: list[Word]) -> bool:
    """True se due trascrizioni hanno le stesse parole negli stessi tempi.

    Serve a non pagare il confronto A/B quando non c'e' niente da confrontare:
    con alcuni backend il beam non cambia il testo (misurato: OpenVINO su iGPU,
    run del 01/11, 186 blocchi su 186 con picco medio identico a 4 decimali),
    e la misura costerebbe ~18s per decretare "pari" per costruzione.
    I tempi si confrontano a 10ms, non come stringhe: due trascrizioni identiche
    possono differire per rumore di floating point nei timestamp.
    """
    if len(a) != len(b):
        return False
    for x, y in zip(a, b, strict=False):
        if str(x.get("word", "")).strip() != str(y.get("word", "")).strip():
            return False
        if abs(float(x.get("start", 0.0) or 0.0) - float(y.get("start", 0.0) or 0.0)) > 0.01:
            return False
    return True


def _ab_confusability(ab: dict[str, object]) -> float | None:
    """Confondibilità del deck nella misura A/B (``None`` se non disponibile).

    Dipende dalle slide, non dalla trascrizione, ma la misura è per-trascrizione:
    se ne prende la peggiore. Sopra ``AUTO_BEAM_CONFUSABILITY_MAX`` il confronto
    è rumore e non deve decidere (stessa soglia di ``semantic_sync.weak_signal``).
    """
    values: list[float] = []
    for side in ("greedy", "accurate"):
        block = ab.get(side)
        if not isinstance(block, dict) or "confusability" not in block:
            continue
        valore = numero_finito(block["confusability"])
        if valore is not None:
            values.append(valore)
    return max(values) if values else None


def _use_accurate_transcript(
    ab: dict[str, object],
    accurate_anchors: int,
    greedy_anchors: int,
) -> tuple[bool, str]:
    """Decide quale delle due trascrizioni usare, in base alla misura.

    Regola (in ordine), dai segnali espliciti ai proxy:

    1. l'accurata ha PIÙ ancore della veloce -> resta l'accurata: le ancore sono
       riferimenti espliciti nel parlato, più affidabili di una somiglianza;
    2. l'accurata ne ha MENO -> si usa la VELOCE. La perdita di un'ancora è un
       segnale forte e verificabile, il punteggio è un proxy che non può mai
       compensarla (la decodifica più accurata può saltare una frase intera);
    3. confronto non calcolabile -> resta l'accurata (scelta prudente);
    4. confronto non AFFIDABILE (deck confondibile: slide quasi-duplicate) -> il
       punteggio non vota e vale la scelta prudente (accurata): è il caso in cui
       la timeline è decisa dal contenuto, quindi l'accuratezza del testo conta;
    5. l'accurata vince di almeno ``AUTO_BEAM_AB_MARGIN`` -> resta l'accurata;
    6. altrimenti si usa la VELOCE: se il testo migliore ce l'ha lei, pagare
       (e usare) la decodifica accurata non ha senso.

    Returns:
        ``(usa_accurata, motivo)``
    """
    if accurate_anchors > greedy_anchors:
        return True, (
            f"ha trovato ancore che la decodifica veloce non aveva "
            f"({accurate_anchors} contro {greedy_anchors})"
        )
    if accurate_anchors < greedy_anchors:
        return False, (
            f"ha PERSO ancore che la decodifica veloce aveva "
            f"({accurate_anchors} contro {greedy_anchors})"
        )
    if "error" in ab:
        return True, "confronto non calcolabile, tengo la scelta prudente"
    confusability = _ab_confusability(ab)
    if confusability is not None and confusability > AUTO_BEAM_CONFUSABILITY_MAX:
        return True, (
            f"confronto non affidabile (deck confondibile: {confusability:.0%} di slide "
            "quasi-duplicate), il punteggio non decide: tengo la scelta prudente"
        )
    delta = float_sicuro(ab.get("delta_avg_z", 0.0) or 0.0, 0.0)
    if delta >= AUTO_BEAM_AB_MARGIN:
        return True, f"l'accurata ha il segnale migliore (Δ {delta:+.3f})"
    return False, f"la veloce ha il segnale migliore (Δ {delta:+.3f})"
