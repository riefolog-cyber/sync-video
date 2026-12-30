#!/usr/bin/env python3
"""Fase 2: caricamento della trascrizione dalla cache o decodifica.

Estratto da main.py (P2). Le funzioni che i test sostituiscono (lettura e
scrittura della cache, transcribe_audio, avvisi) arrivano come parametri:
main.py passa i propri riferimenti, cosi' i patch su main.* restano validi.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from chunks import Word
from config import log


@dataclass
class EsitoTrascrizione:
    """Risultato della fase 2 (prima della correzione dei nomi)."""

    transcript: str
    words_raw: list[Word] | None
    zones_tentate: list[str]
    da_cache: bool
    da_cache_zone: bool
    chiave_parole_effettiva: str


def carica_o_trascrivi(
    args: Any,
    *,
    audio_path: Path,
    audio_hash: str,
    num_slides: int,
    total_duration: float,
    cache_key_transcript: str,
    cache_key_transcript_gap: str,
    chiave_trascrizione_equivalente: str | None,
    chiave_parole_effettiva: str,
    load_cache: Callable[[str], dict | None],
    save_cache: Callable[[str, dict], None],
    transcribe_audio: Callable[..., tuple[str, list[Word]]],
    spiega_rifatta: Callable[[str, str], str],
    avviso_materiale_poco_denso: Callable[[int, float], None],
    transcript_params: Callable[[str, Any], dict[str, str]],
) -> EsitoTrascrizione:
    """Legge la trascrizione dalla cache (anche ricucita) o la decodifica."""
    transcript: str | None = None
    words_raw: list[Word] | None = None
    zones_tentate: list[str] = []
    da_cache = False
    da_cache_zone = False

    if not args.no_cache:
        # La versione con le zone ricucite è strettamente migliore della
        # grezza (stesse parole tranne le zone ritrascritte): se c'è, si
        # usa quella. Senza, ogni run ripagherebbe ffmpeg + Whisper sulle
        # stesse zone cieche.
        cached_gap = load_cache(cache_key_transcript_gap)
        _from_gap_cache = bool(cached_gap and "transcript" in cached_gap)
        if cached_gap:
            _tentate = cached_gap.get("zones_tentate")
            if isinstance(_tentate, list):
                zones_tentate = [str(x) for x in _tentate]
        cached = cached_gap if _from_gap_cache else load_cache(cache_key_transcript)
        if _from_gap_cache:
            chiave_parole_effettiva = cache_key_transcript_gap
        if cached is None and chiave_trascrizione_equivalente:
            # Stessi parametri, nome diverso: la cache vale lo stesso (il
            # testo e' quello che conta, non il nome del file).
            cached = load_cache(chiave_trascrizione_equivalente)
            if cached:
                # Il referto deve citare IL FILE letto: altrimenti --review
                # cerca una chiave inesistente e ricade sulla trascrizione
                # piu' recente, che puo' essere un altro beam.
                chiave_parole_effettiva = chiave_trascrizione_equivalente
                log.info(
                    "2. [CACHE] Trascrizione recuperata dalla cache con un nome "
                    "diverso ma gli stessi parametri: nessuna decodifica."
                )
        if cached and "transcript" in cached:
            transcript = cached["transcript"]
            # Fix A: recupera anche le parole raw dalla cache se presenti
            if "words_raw" in cached:
                words_raw = cached["words_raw"]
            da_cache = True
            da_cache_zone = bool(_from_gap_cache)
            if _from_gap_cache:
                log.info(
                    "2. [CACHE] Trascrizione con zone ricucite recuperata dalla cache: "
                    "nessuna decodifica né ritrascrizione mirata."
                )
            else:
                log.info(
                    "2. [CACHE] Trascrizione recuperata dalla cache: nessuna decodifica "
                    "(stesso audio, stesso modello, stessi parametri)."
                )

    # Avviso a costo zero PRIMA di trascrivere: se le pagine sono tante
    # per la durata del parlato, il problema si vede gratis qui e non
    # dopo tre minuti di Whisper.
    avviso_materiale_poco_denso(num_slides, total_duration)

    if transcript is None:
        # Perché si rifà: senza questa riga un parametro cambiato (o un audio
        # riscaricato) costa minuti e non lascia traccia del motivo.
        if args.no_cache:
            log.info("2. [CACHE] --no-cache: decodifico la trascrizione.")
        else:
            log.info(
                "2. [CACHE] Trascrizione da rifare: %s.",
                spiega_rifatta(cache_key_transcript, audio_hash),
            )
        transcript, words_raw = transcribe_audio(
            audio_path,
            language=args.lang,
            model_size=args.whisper_model,
            transcriber=args.transcriber,
            openvino_model_dir=Path(args.openvino_model_dir),
            openvino_device=args.openvino_device,
            whisper_device=args.whisper_device,
            whisper_compute_type=args.whisper_compute_type,
            whisper_beam=args.whisper_beam,
            whisper_batch=args.whisper_batch,
            whisper_device_explicit=getattr(args, "whisper_device_explicit", False),
            no_ripresa=getattr(args, "no_ripresa", False),
        )
        if not args.no_cache:
            # Fix A: salva anche le parole raw per estrazione deterministica.
            # I PARAMETRI dentro la cache: permettono di riconoscere una
            # cache con gli stessi parametri ma un nome diverso (e quindi
            # di non rifare minuti di Whisper quando il formato della
            # chiave cambia).
            save_cache(
                cache_key_transcript,
                {
                    "transcript": transcript,
                    "words_raw": words_raw,
                    "params": transcript_params(audio_hash, args),
                },
            )
        chiave_parole_effettiva = cache_key_transcript

    return EsitoTrascrizione(
        transcript=cast(str, transcript),
        words_raw=words_raw,
        zones_tentate=zones_tentate,
        da_cache=da_cache,
        da_cache_zone=da_cache_zone,
        chiave_parole_effettiva=chiave_parole_effettiva,
    )


def recupera_parole_raw(
    args: Any,
    audio_path: Path,
    words_raw: list[Word] | None,
    *,
    raw_transcript_path: Callable[[Path], Path],
    parse_transcript_raw: Callable[[Path], list[Word] | None],
) -> list[Word] | None:
    """Fallback: legge le parole dal transcript RAW, se esiste e non è vecchio."""
    if not words_raw and not args.no_cache:
        raw_txt = raw_transcript_path(audio_path)
        if raw_txt.exists() and raw_txt.stat().st_mtime >= audio_path.stat().st_mtime:
            log.debug("   Leggo parole raw da %s", raw_txt.name)
            words_raw = parse_transcript_raw(raw_txt)
        elif raw_txt.exists():
            log.warning(
                "   [Avviso] Ignoro il transcript RAW obsoleto (più vecchio dell'audio): "
                "appartiene a un podcast precedente, non lo uso come fallback."
            )
    return words_raw
