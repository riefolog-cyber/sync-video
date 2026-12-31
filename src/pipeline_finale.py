#!/usr/bin/env python3
"""Chiusura della run: anteprima, dry-run e riepilogo finale.

Estratto da main.py (P2). Le funzioni qui non conoscono lo stato locale della
pipeline: ricevono i valori e i callback necessari. main.py passa i propri
shim, così i test che fanno ``mock.patch.object(main, ...)`` continuano a
vedere le chiamate.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from config import log


def esegui_preview(
    args: Any,
    *,
    durations: Sequence[float],
    slide_ids: Sequence[int],
    total_duration: float,
    sync_report: dict[str, object],
    sync_notes: dict[str, object],
    anteprime: Any,
    dubbi_annunci: Callable[[], list[dict[str, object]]],
    cache_dir: Path,
    salva_report: Callable[[dict[str, object]], bool],
    scrivi_riepilogo: Callable[..., object],
    pulisci_anteprime: Callable[[Any, Sequence[dict[str, object]], Path], Any],
    avvisa_verifica: Callable[[Any, str], None],
    rimuovi_timeline: Callable[[], None],
    segna_completata: Callable[[Path], None],
) -> None:
    """Anteprima timeline (--preview): stampa i tempi, salva report e riepilogo."""
    log.info("\n" + "=" * 70)
    log.info(" [ANTEPRIMA TIMELINE]")
    log.info("=" * 70)
    start = 0.0
    for i, dur in enumerate(durations):
        end = start + dur
        bar_len = 40
        filled = int(bar_len * dur / total_duration)
        bar = "█" * filled + "░" * (bar_len - filled)
        log.info("   Slide %2d: %6.1fs ─ %6.1fs (%6.1fs) %s", slide_ids[i], start, end, dur, bar)
        start = end
    log.info("=" * 70)
    log.info("   Durata totale: %.1fs", total_duration)
    log.info(
        "   --preview esegue OCR, trascrizione e sincronizzazione completi e "
        "mostra solo la timeline: nessun video viene generato. "
        "Rimuovi --preview per creare il video (--dry-run, invece, "
        "si ferma prima di questa anteprima)."
    )
    # Anche --preview e' una run completa (OCR+trascrizione+sync): il
    # report e il riepilogo devono descrivere la sequenza MOSTRATA,
    # non quella di una run vecchia. Prima il return arrivava prima di
    # ogni scrittura, quindi --skip-slides e i dubbi restavano solo in
    # memoria e il giorno dopo --review ricalcolava su dati stale.
    if isinstance(sync_notes.get("anchors"), dict):
        cast("dict[str, object]", sync_notes["anchors"])["mentions_off"] = dubbi_annunci()
    # `--review` considera `mentions_off` salvato come autoritativo:
    # senza questo marchio farebbe estrarre i frame di T2 da un video
    # che invece segue la timeline vecchia T1.
    sync_report["anteprima"] = True
    salva_report(sync_report)

    # `--preview` e `--dry-run` sono mutualmente esclusivi, quindi
    # args.dry_run e' False: passarlo al riepilogo faceva scrivere
    # "Video: lezione.mp4" mentre il video NON viene generato, e la
    # data veniva presa dal mtime di un vecchio file. Si dichiara
    # esplicitamente "non creato".
    scrivi_riepilogo(
        sync_report,
        Path(args.output_video),
        data=time.strftime("%d/%m/%Y"),
        cache_dir=cache_dir,
        dry_run=True,
        anteprime=anteprime,
    )
    # Con zero dubbi si puliscono comunque le anteprime della run
    # precedente: il return non deve saltare la pulizia come fa la
    # strada normale.
    pulisci_anteprime(args.output_video, [], cache_dir / "review")
    avvisa_verifica(args, "--preview")
    # La timeline appena calcolata non descrive nessun video: senza
    # questa rimozione analysis_sync la confronterebbe col video della
    # run precedente, segnalando mismatch inventati.
    rimuovi_timeline()
    segna_completata(cache_dir)


def chiudi_dry_run(
    args: Any,
    *,
    durations: Sequence[float],
    slide_ids: Sequence[int],
    total_duration: float,
    verdicts: Mapping[int, str] | None,
    quality: Any,
    floor_report: Any,
    anchors: Mapping[str, object] | None,
    refine: Sequence[dict[str, object]],
    never_discussed: Any,
    coda_senza_parole: Any,
    cache_dir: Path,
    stampa_timing: Callable[[], None],
    avvisa_incertezza: Callable[[], None],
    log_plain_summary: Callable[..., None],
    pulisci_anteprime: Callable[[Any, Sequence[dict[str, object]], Path], Any],
    avvisa_verifica: Callable[[Any, str], None],
    rimuovi_timeline: Callable[[], None],
    segna_completata: Callable[[Path], None],
) -> None:
    """Chiusura del --dry-run: pulizia, timing, riepilogo e uscita senza video."""
    # Anche il dry-run pulisce le anteprime della run precedente:
    # altrimenti restano PNG di dubbi che il report dice non esistere.
    pulisci_anteprime(args.output_video, [], cache_dir / "review")
    avvisa_verifica(args, "--dry-run")
    stampa_timing()
    avvisa_incertezza()
    log_plain_summary(
        durations,
        slide_ids,
        total_duration,
        verdicts=verdicts,
        quality=quality,
        floor_report=floor_report,
        anchors=anchors,
        refine=refine,
        never_discussed=never_discussed,
        coda_senza_parole=coda_senza_parole,
        title="TIMELINE PRONTA — COSA CONTERRÀ IL VIDEO",
    )
    log.info("\n" + "=" * 70)
    log.info(" [DRY-RUN] Timeline generata con successo.")
    log.info(" Il video NON è stato creato (--dry-run attivo).")
    log.info("=" * 70)
    # Come per --preview: la timeline salvata in questa run non ha un
    # video che la corrisponda. analysis_sync deve fermarsi (exit 2)
    # invece di confrontarla col video vecchio.
    rimuovi_timeline()
    segna_completata(cache_dir)


def finalizza_run(
    args: Any,
    *,
    durations: Sequence[float],
    slide_ids: Sequence[int],
    total_duration: float,
    sync_report: dict[str, object],
    sync_notes: Mapping[str, object],
    anteprime: Any,
    cache_dir: Path,
    active_cache_keys: set[str],
    verdicts: Mapping[int, str] | None,
    quality: Any,
    repairs: Any,
    floor_report: Any,
    never_discussed: Any,
    coda_senza_parole: Any,
    salva_report: Callable[[dict[str, object]], bool],
    scrivi_riepilogo: Callable[..., object],
    scrivi_anteprime: Callable[[Any, Sequence[dict[str, object]], Path], Any],
    salva_timeline: Callable[..., object],
    pulisci_cache: Callable[[set[str]], int],
    log_plain_summary: Callable[..., None],
    segna_completata: Callable[[Path], None],
) -> None:
    """Report finale, anteprime dei dubbi, timeline e riepilogo in parole."""
    # Anteprima dei confini dubbi: il dubbio nomina DUE istanti e senza il
    # foglio di controllo la verifica a mano costa trovare quei due punti in
    # un video da 13 minuti. Si genera dal video FINALE, quindi qui, dopo
    # l'eventuale riparazione e il controllo frame.
    review_items = cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", sync_notes.get("anchors") or {}).get("mentions_off")
        or [],
    )
    if review_items:
        scrivi_anteprime(args.output_video, review_items, cache_dir / "review")
        # _write_boundary_previews aggiunge la chiave "preview" agli stessi
        # dict che sono nel report: il report viene riscritto subito dopo
        # questo blocco, mentre il riepilogo va riscritto qui, altrimenti
        # --review e la pagina leggibile non vedrebbero le anteprime.
        # La data NON puo' venire dall'mtime del video: su un rilancio il
        # vecchio e' ancora li' quando si scrive il riepilogo.
        scrivi_riepilogo(
            sync_report,
            Path(args.output_video),
            data=time.strftime("%d/%m/%Y"),
            cache_dir=cache_dir,
            dry_run=args.dry_run,
            anteprime=anteprime,
        )
    else:
        # Nessun dubbio: le anteprime della run precedente non hanno piu'
        # senso e il report non le cita. Senza questa chiamata restavano
        # sul disco per sempre (lo stesso accumulo che il batch 19 aveva
        # coperto solo nel caso "dubbi piu' numerosi").
        scrivi_anteprime(args.output_video, [], cache_dir / "review")

    # Il report in memoria e' stato ricostruito piu' volte (skip-slides,
    # dubbi, offset effettivo, riparazioni). Senza questa scrittura
    # incondizionata, nei run normali senza dubbi quello su disco restava
    # quello del deck intero scritto a inizio pipeline: il riepilogo
    # parlava della sequenza mostrata, il JSON no.
    salva_report(sync_report)
    # La timeline su disco deve descrivere la sequenza MOSTRATA, non il
    # deck iniziale: --skip-slides e le riparazioni frame cambiano sia i
    # tempi sia il numero di slide visualizzato.
    starts: list[float] = []
    cursore = 0.0
    for dur in durations:
        starts.append(cursore)
        cursore += float(dur)
    try:
        salva_timeline(
            {},
            total_duration,
            sequence=list(zip(slide_ids, starts, strict=True)),
        )
    except OSError as e:
        log.warning("   Timeline finale non aggiornata (%s).", e)

    # Pulizia cache orfana
    cleaned = pulisci_cache(active_cache_keys)
    if cleaned:
        log.info("🧹 Puliti %d file cache orfani.", cleaned)

    # Riepilogo in parole semplici: è l'ULTIMA cosa che l'utente legge,
    # così le informazioni pratiche (cosa c'è nel video, cosa dubitare) non
    # vanno cercate dentro i log tecnici.
    log_plain_summary(
        durations,
        slide_ids,
        total_duration,
        verdicts=verdicts,
        frame_check=cast("dict[str, object] | None", sync_report.get("frame_check")),
        quality=quality,
        repairs=repairs,
        floor_report=floor_report,
        anchors=cast("dict[str, object] | None", sync_notes.get("anchors")),
        refine=cast("Sequence[dict[str, object]]", sync_notes.get("refine") or ()),
        never_discussed=never_discussed,
        coda_senza_parole=coda_senza_parole,
    )
    segna_completata(cache_dir)
