#!/usr/bin/env python3
"""Pavimento anti-flicker: durate minime, referto del pavimento e numerazione stampata
(P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from contextlib import suppress
from typing import cast

# Tolleranza nel confronto con il pavimento anti-flicker: i confini arrivano
# da medie di similarità, quindi "esattamente 8s" significa "8s ± rumore".
_FLOOR_TOLERANCE_SECONDS = 0.05


def _timeline_durations(
    timeline: dict[int, float], total_duration: float
) -> dict[int, float]:
    """Durate per slide da una timeline ``{slide: start}`` (l'ultima fino in fondo)."""
    ordered = sorted(timeline)
    return {
        s: (timeline[ordered[i + 1]] if i + 1 < len(ordered) else total_duration) - timeline[s]
        for i, s in enumerate(ordered)
    }


def _floor_report(
    before: dict[int, float],
    after: dict[int, float],
    total_duration: float,
    min_seconds: float,
) -> dict[str, object]:
    """Quali durate esistono per il PAVIMENTO anti-flicker, non per misura.

    Confronta la timeline prima e dopo ``enforce_min_durations``: una slide che
    era sotto ``min_seconds`` e che il pavimento ha allungato non è stata
    "misurata dal parlato", è stata COSTRUITA per leggibilità, prendendo tempo
    alle vicine. Senza questo dato la differenza fra le due cose finiva solo nel
    log e il riepilogo finale chiedeva all'utente di "controllare a mano"
    durate che sono per costruzione, non per allineamento.

    Distingue il caso in cui il pavimento NON è riuscito a salvare la slide
    (incastrata tra due ancore pronunciate): lì sì che serve un intervento.

    Registra anche le VITTIME del pavimento (``shortened``): il pavimento è a
    risorse nulle, allunga una slide STACCANDO tempo dalla vicina. Una slide
    che ha perso 4.8s per farne respirare un'altra ha una durata influenzata
    dall'anti-flicker quanto quella allungata, quindi va dichiarata per quello
    che è. Senza questo, una slide che finiva a 8.1s non compariva né fra le
    garantite né fra le anomale né fra le "thin": alterata ma non dichiarata.

    Returns:
        ``{"min_seconds", "guaranteed": [{slide, before, duration}],
        "shortened": [{slide, before, duration}], "unguaranteed": [{slide, duration}]}``
    """
    before_durations = _timeline_durations(before, total_duration)
    after_durations = _timeline_durations(after, total_duration)
    guaranteed: list[dict[str, object]] = []
    shortened: list[dict[str, object]] = []
    unguaranteed: list[dict[str, object]] = []
    for s in sorted(after_durations):
        was = before_durations.get(s, 0.0)
        now = after_durations[s]
        if was >= min_seconds - _FLOOR_TOLERANCE_SECONDS:
            # Il pavimento non l'ha allungata, ma può averle SCAVATO tempo: una
            # durata che diminuisce è comunque frutto del pavimento, non una
            # misura del parlato. Solo il caso in cui la perdita è apprezzabile
            # (oltre la tolleranza sul confronto numerico) viene dichiarato.
            if was - now > max(_FLOOR_TOLERANCE_SECONDS, 0.01) * 2:
                shortened.append(
                    {"slide": s, "before": round(was, 1), "duration": round(now, 1)}
                )
            continue  # lunga di suo: il pavimento non l'ha allungata
        if now < min_seconds - _FLOOR_TOLERANCE_SECONDS:
            unguaranteed.append({"slide": s, "duration": round(now, 1)})
        else:
            guaranteed.append({"slide": s, "before": round(was, 1), "duration": round(now, 1)})
    return {
        "min_seconds": round(min_seconds, 1),
        "guaranteed": guaranteed,
        "shortened": shortened,
        "unguaranteed": unguaranteed,
    }


def _floor_map(
    floor_report: dict[str, object] | None, chiave: str, campo: str
) -> dict[int, float]:
    """Legge una mappa slide -> durata dal referto del pavimento.

    Il referto arriva da un JSON scritto da un'altra fase: ogni livello puo'
    essere assente o del tipo sbagliato, e una slide o una durata illeggibili
    si saltano invece di far fallire il referto. ``chiave`` e' la sezione
    ("guaranteed"/"shortened"), ``campo`` la durata da leggere
    ("before"/"duration").
    """
    mappa: dict[int, float] = {}
    if not isinstance(floor_report, dict):
        return mappa
    entries = floor_report.get(chiave)
    if not isinstance(entries, list):
        return mappa
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        with suppress(TypeError, ValueError, OverflowError):
            mappa[int(cast(int, entry.get("slide")))] = float(
                cast(float, entry.get(campo) or 0.0)
            )
    return mappa


def _floor_before(floor_report: dict[str, object] | None) -> dict[int, float]:
    """Durata NATURALE delle slide che il pavimento ha allungato.

    ``_floor_split`` restituisce solo la durata finale, cioè quella DOPO il
    pavimento. Il dato che distingue "una slide un po' corta" da "una slide che
    il podcast non ha trattato" è invece la durata di partenza: una a 7.8s su
    un minimo di 8s il pavimento l'ha solo arrotondata, una a 3.7s non la
    nasconde, la copre.
    """
    return _floor_map(floor_report, "guaranteed", "before")


def _starved_slides(floor_report: dict[str, object] | None, min_seconds: float) -> list[int]:
    """Slide che il pavimento ha portato al minimo partendo da quasi nulla.

    È il sintomo osservabile della differenza fra le pagine del deck e le
    sezioni realmente sviluppate nel podcast: queste slide non hanno tempo
    proprio, quello serve a leggerle è stato preso alle vicine. Quando l'audio
    non annuncia le slide ('slide N') non c'è nulla da contare, quindi questo
    resta l'unico controllo sulle sezioni.

    Soglia: sotto metà del minimo. Una slide trattata per 7.8s su un minimo di
    8s sta sopra e non viene segnalata — il pavimento ha corretto un
    arrotondamento, ed è tutto. Una a 3.7s su 8s sta sotto: il contenuto non
    c'era, e segnalarlo evita di scambiare il pavimento per una misura.
    """
    if min_seconds <= 0:
        return []
    return sorted(s for s, was in _floor_before(floor_report).items() if was < min_seconds * 0.5)


def _floor_split(
    floor_report: dict[str, object] | None,
) -> tuple[dict[int, float], dict[int, float], float]:
    """Estrae ``(slide garantite, slide rimaste corte, minimo)`` dal report.

    Tollerante per costruzione: il report arriva da un dict JSON, quindi ogni
    voce può mancare o essere del tipo sbagliato senza dover far fallire la run.
    """
    guaranteed: dict[int, float] = {}
    unguaranteed: dict[int, float] = {}
    min_seconds = 0.0
    if not isinstance(floor_report, dict):
        return guaranteed, unguaranteed, min_seconds
    with suppress(TypeError, ValueError, OverflowError):
        min_seconds = float(cast(float, floor_report.get("min_seconds") or 0.0))
    for key, target in (("guaranteed", guaranteed), ("unguaranteed", unguaranteed)):
        entries = floor_report.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            with suppress(TypeError, ValueError, OverflowError):
                target[int(cast(int, entry.get("slide")))] = float(
                    cast(float, entry.get("duration") or 0.0)
                )
    return guaranteed, unguaranteed, min_seconds


def _floor_shortened(floor_report: dict[str, object] | None) -> dict[int, float]:
    """Slide che hanno PERSO tempo per il pavimento anti-flicker delle vicine.

    Il pavimento è a risorse nulle: allunga una slide staccando tempo dalla
    vicina, quindi anche la durata della vittima è influenzata dall'anti-flicker
    e va dichiarata come tale. Tollerante per costruzione come ``_floor_split``.
    """
    return _floor_map(floor_report, "shortened", "duration")


# Numero STAMPATO in cima alla pagina: "3. Titolo", "3) Titolo", "3 - Titolo".
# Solo se è plausibile come indice di slide: un anno ("2024. Lezioni") o
# qualsiasi numero più grande del numero di pagine non è un'etichetta.
_NUMERO_STAMPATO = re.compile(r"^\s*(\d{1,3})\s*[.):\-]\s")
# Il prompt del progetto mette il numero in basso a sinistra: dopo la
# normalizzazione finisce in CODA al testo, non in testa.
_NUMERO_STAMPATO_FINE = re.compile(r"\s(\d{1,3})\s*[.):\-]\s*$")


def _numeri_stampati(slide_texts: Sequence[str]) -> list[int | None]:
    """Numero stampato in cima a ogni pagina, ``None`` se non c'è.

    L'OCR mette per primo il testo in alto a sinistra, che nel deck generato da
    NotebookLM è l'etichetta della sezione. È una lettura fragile (dipende dal
    layout), quindi chi non ha un numero non viene contato come errore.
    """
    trovati: list[int | None] = []
    for testo_slide in slide_texts:
        m = _NUMERO_STAMPATO.match(testo_slide) or _NUMERO_STAMPATO_FINE.search(testo_slide)
        n = int(m.group(1)) if m else None
        trovati.append(n if n is not None and 1 <= n <= len(slide_texts) else None)
    return trovati


def _check_numerazione_stampata(slide_texts: Sequence[str]) -> str | None:
    """Avvisa se i numeri stampati sulle slide sono sfasiati dalla posizione.

    Un deck con una copertina non numerata in testa numera le sezioni 1..N-1 sulle
    pagine fisiche 2..N: l'etichetta che si vede sul video è allora diversa dal
    numero che il speaker annuncia, anche quando la sincronizzazione è perfetta.
    Il video resta giusto — i tempi di taglio vengono dal numero pronunciato
    applicato alla posizione della pagina, non dall'etichetta — ma chi guarda vede
    due numeri diversi e crede a un bug. Prima che succeda lo dice il programma.

    Avvisa solo se lo scarto è SISTEMATICO: una numerazione irregolare non è uno
    sfasamento, è un'altra cosa, e non va descritta come un offset.
    """
    numeri = _numeri_stampati(slide_texts)
    scarti = [n - pos for pos, n in enumerate(numeri, start=1) if n is not None]
    if len(scarti) < 2 or len(set(scarti)) != 1:
        return None
    scarto = scarti[0]
    if scarto == 0:
        return None

    # Tre esempi e il conteggio: elencare tutte le pagine renderebbe l'avviso
    # illeggibile proprio nel caso in cui il deck è più grande.
    esempi = [
        (pos, n)
        for pos, n in enumerate(numeri, start=1)
        if n is not None and n - pos == scarto
    ]
    campione = ", ".join(f"la pagina {pos} mostra '{n}.'" for pos, n in esempi[:3])
    if len(esempi) > 3:
        campione += f", ... ({len(esempi)} pagine in tutto)"
    return (
        f"[Numerazione] I numeri stampati sulle slide sono sfasiati di {scarto:+d} "
        f"rispetto alla posizione della pagina ({campione}). I tempi di taglio non "
        "cambiano: vengono dal numero pronunciato applicato alla posizione della "
        "pagina, quindi il video resta sincronizzato, ma sullo schermo si legge un "
        "numero diverso da quello annunciato dal podcast. Causa tipica: una "
        "copertina non numerata all'inizio del deck, che sposta la numerazione di "
        "uno. Perche' etichetta e numero annunciato coincidano, il deck deve "
        "numerare dalla 1 anche la prima pagina, oppure non avere la copertina."
    )
