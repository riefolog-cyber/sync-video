#!/usr/bin/env python3
"""Accessori del video: sottotitoli, capitoli incorporati e foglio anteprime
(P2: estrazione da main.py, shim-compatibile).

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import ui
from config import atomic_write_text, log
from pipeline_slides import _short_title


def _lingua_sottotitoli(lang: object) -> str:
    """Tag ISO 639-2 della traccia sottotitoli (``ita`` se non riconosciuto)."""
    from sottotitoli import codice_lingua_sottotitoli

    return codice_lingua_sottotitoli(str(lang or "ita"))


def _sottotitoli_dal_video(
    words: Sequence[Mapping[str, Any]], durations: Sequence[float]
) -> str:
    """Il testo ``.srt`` della sequenza mostrata: una fonte per file e MP4."""
    from sottotitoli import srt_da_parole

    inizio = 0.0
    for durata in durations:
        inizio += float(durata)
    return srt_da_parole(list(words), durata=inizio)


def _vtt_dal_video(
    words: Sequence[Mapping[str, Any]], durations: Sequence[float]
) -> str:
    """Il testo ``.vtt`` della sequenza mostrata: stesse didascalie dell'SRT."""
    from sottotitoli import vtt_da_parole

    inizio = 0.0
    for durata in durations:
        inizio += float(durata)
    return vtt_da_parole(list(words), durata=inizio)


def _scrivi_foglio_anteprime(
    output_path: str | Path,
    slide_ids: Sequence[int],
    durations: Sequence[float],
    slide_files: Sequence[str],
) -> None:
    """Scrive ``<video>.anteprime.png``: tutte le slide in una griglia.

    Best-effort come gli altri accessori: un foglio mancante non deve mai
    fermare la run. Il file porta il numero di slide e il minuto di inizio,
    cosi' si controlla l'ordine del video senza aprirlo.
    """
    from anteprime import foglio_anteprime

    out = Path(output_path)
    destinazione = out.with_name(out.stem + ".anteprime.png")
    try:
        scritto = foglio_anteprime(
            list(slide_files),
            destinazione,
            slide_ids=list(slide_ids),
            durations=list(durations),
        )
    except Exception as e:  # noqa: BLE001 - accessorio: mai fatale
        log.warning("   Foglio anteprime non scritto: %s", e)
        return
    if scritto is not None:
        log.info("   Foglio anteprime: %s", ui.link(str(scritto), scritto))


def _capitoli_dal_video(
    slide_ids: Sequence[int],
    durations: Sequence[float],
    slide_texts: Sequence[str],
) -> list[tuple[float, str]]:
    """Capitoli (inizio, titolo) della sequenza mostrata, con i titoli OCR.

    Una sola derivazione per due destinazioni: ``<video>.capitoli.txt`` e i
    capitoli incorporati nell'MP4 (ffmetadata). Inizi e titoli devono essere
    gli stessi nei due posti, altrimenti il file e il video si contraddicono.
    """
    from sottotitoli import capitoli_da_sequenza

    titoli: dict[int, str] = {}
    for slide in slide_ids:
        numero = int(slide)
        if 1 <= numero <= len(slide_texts):
            titoli.setdefault(numero, _short_title(slide_texts[numero - 1]))
    return capitoli_da_sequenza(list(slide_ids), list(durations), titoli)


def _scrivi_file_accessori(
    output_path: str | Path,
    words: Sequence[Mapping[str, Any]],
    slide_ids: Sequence[int],
    durations: Sequence[float],
    slide_texts: Sequence[str],
) -> None:
    """Scrive ``<video>.srt``, ``<video>.vtt`` e ``<video>.capitoli.txt`` accanto al video."""
    from numeri_json import float_sicuro
    from sottotitoli import (
        formatta_capitoli,
        nomi_file_accessori,
        percorso_vtt,
        problemi_capitoli_youtube,
    )

    out = Path(output_path)
    capitoli = _capitoli_dal_video(slide_ids, durations, slide_texts)
    # Diagnosi, non correzione: il formato dei capitoli e' una scelta della
    # timeline, ma se YouTube non li accettera' l'utente lo deve sapere qui e
    # non dopo l'upload.
    durata_video = sum(float_sicuro(d) for d in durations)
    for problema in problemi_capitoli_youtube(capitoli, durata_video):
        log.warning("   Capitoli (YouTube): %s", problema)
    percorso_srt, percorso_capitoli = nomi_file_accessori(out)
    try:
        srt = _sottotitoli_dal_video(words, durations)
        if srt:
            atomic_write_text(percorso_srt, srt)
            log.info("   Sottotitoli: %s", percorso_srt.name)
            # Lo stesso testo in WebVTT: i browser lo leggono con <track>, e il
            # file costa niente (e' lo stesso giro di didascalie dell'SRT).
            vtt = _vtt_dal_video(words, durations)
            if vtt:
                destinazione_vtt = percorso_vtt(out)
                atomic_write_text(destinazione_vtt, vtt)
                log.info("   Sottotitoli WebVTT: %s", destinazione_vtt.name)
        testo_capitoli = formatta_capitoli(capitoli)
        if testo_capitoli:
            atomic_write_text(percorso_capitoli, testo_capitoli)
            log.info("   Capitoli: %s", percorso_capitoli.name)
    except Exception as e:  # noqa: BLE001 - accessori: non rovinano la run
        log.warning("   File accessori (sottotitoli/capitoli) non scritti: %s", e)
