#!/usr/bin/env python3
"""Preparazione degli input: validazione, conversione PPT, hash e chiavi cache.

Fase estratta da main.py (P2). Le funzioni che i test possono sostituire
(ricerca dei file, conversione, hash) arrivano come parametri: main.py passa i
propri riferimenti, cosi' i patch su main.* continuano a valere.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import DEFAULT_PDF, DEFAULT_WHISPER_BEAM_ACCURATE, log
from ocr import PRESENTATION_SUFFIXES
from pipeline_prefetch import _cache_key_slides
from pipeline_trascrizione import (
    _beam_ab_cache_key,
    _transcript_cache_key,
    _transcript_params,
)
from semantic_sync import set_embed_cache_enabled


@dataclass
class PreparazioneInput:
    """Tutto ciò che serve alle fasi successive sugli input della run."""

    pdf_path: Path
    audio_path: Path
    pdf_hash: str
    audio_hash: str
    cache_key_slides: str
    cache_key_transcript: str
    cache_key_transcript_gap: str
    cache_key_transcript_accurate: str
    chiave_parole_effettiva: str
    cache_key_beam_ab: str
    chiave_trascrizione_equivalente: str | None
    active_cache_keys: set[str]


def prepara_input(
    args: Any,
    *,
    base_dir: Path,
    cache_dir: Path,
    find_presentation_file: Callable[[Path], Path | None],
    find_audio_file: Callable[[Path], Path | None],
    convert_presentation_to_pdf: Callable[..., Path],
    primo_avvio_senza_materiali: Callable[..., None],
    file_hash: Callable[[Path], str],
    trascrizione_equivalente: Callable[[str, dict[str, str]], str | None],
    clean_orphan_cache: Callable[[set[str]], int],
) -> PreparazioneInput | None:
    """Valida presentazione e audio, converte i PPT, calcola hash e chiavi.

    Restituisce None quando manca il materiale: in quel caso ha già mostrato
    il messaggio di primo avvio e la run deve uscire senza errore.
    """
    # --- Validazione input ---
    pdf_path = args.pdf_path
    if not pdf_path.exists():
        # Il file indicato non esiste: prova il .ppt/.pptx con lo stesso nome.
        # `rsplit(".")` sull'intera stringa tagliava al primo punto della
        # CARTELLA (C:\Users\m.rossi\presentazione -> C:\Users\m.pptx): la
        # ricerca guardava nel posto sbagliato e diceva "materiale mancante".
        ppt_tries = [pdf_path.with_suffix(ext) for ext in (".pptx", ".ppt")]
        found = next((p for p in ppt_tries if p.exists()), None)
        if found:
            pdf_path = found
        elif args.pdf == DEFAULT_PDF:
            # Nome esatto assente e nessun percorso indicato a mano: prima la
            # ricerca libera ("presentazione (1).pptx" da doppio download, nome
            # personalizzato, doppia estensione), che avvisa e procede.
            libero = find_presentation_file(base_dir)
            if libero is not None:
                log.warning(
                    "   [Nome file] Uso %s: nessun file col nome esatto\n"
                    "   presentazione.pdf/.pptx/.ppt. Per il nome standard,\n"
                    '   rinominalo in presentazione%s (oppure --pdf "%s").',
                    libero.name,
                    libero.suffix.lower(),
                    libero.name,
                )
                pdf_path = libero
    if not pdf_path.exists() and args.pdf != DEFAULT_PDF:
        # Percorso indicato a mano che non esiste: quasi sempre un refuso, e
        # trasformarlo in GB di download sarebbe una sorpresa costosissima.
        log.error(
            "[ERRORE] File presentazione non trovato: %s\n"
            "   Cercati anche: %s (conversione automatica PPT/PPTX -> PDF).\n"
            "   Specifica con: --pdf presentazione.pdf",
            pdf_path,
            "', '".join(str(p) for p in ppt_tries),
        )
        sys.exit(1)

    # Conversione PPT/PPTX -> PDF (temporaneo) per il resto della pipeline
    if pdf_path.suffix.lower() in PRESENTATION_SUFFIXES:
        try:
            converted_dir = cache_dir / "ppt_pdf"
            pdf_path = convert_presentation_to_pdf(
                pdf_path, converted_dir, fallback_senza_grafica=args.fallback_senza_grafica
            )
        except RuntimeError as e:
            log.error("[ERRORE] %s", e)
            sys.exit(1)

    audio_path: Path | None
    if args.audio:
        audio_path = Path(args.audio)
        if not audio_path.is_absolute():
            audio_path = base_dir / audio_path
        if not audio_path.exists():
            log.error(
                "\n[ERRORE CRITICO] Manca il file audio.\n"
                "   Cercato: qualsiasi file .mp3/.m4a/.wav/.aac/.ogg/.flac nella cartella\n"
                "   Oppure specifica con: --audio percorso/file.mp3\n"
                "   Esempio: python src/main.py --audio registrazione.m4a"
            )
            sys.exit(1)
    else:
        audio_path = find_audio_file(getattr(args, "lezione_dir", None) or base_dir)

    # Primo avvio senza materiali: si arriva qui solo coi default per il lato
    # mancante (i percorsi espliciti sbagliati escono qui sopra con un errore
    # secco). Il messaggio dice QUALE manca e cosa c'e' nella cartella.
    if not pdf_path.exists() or not audio_path or not audio_path.exists():
        primo_avvio_senza_materiali(
            args,
            manca_presentazione=not pdf_path.exists(),
            manca_audio=not audio_path or not audio_path.exists(),
        )
        return None

    # --- Hash per cache ---
    pdf_hash = file_hash(pdf_path)
    audio_hash = file_hash(audio_path)
    # ``--no-cache`` ignora anche i vettori embedding (content-addressed):
    # senza questo il flag mentirebbe, perché quella cache non viene toccata
    # dalla pulizia orfana (che guarda solo i .json).
    set_embed_cache_enabled(not args.no_cache)

    cache_key_slides = _cache_key_slides(pdf_hash, args.dpi, args.lang)
    # Il modello E il motore fanno parte della chiave: cambiando motore o
    # --whisper-model non deve riusarsi la cache di un altro, che produce
    # timestamp/token diversi.
    cache_key_transcript = _transcript_cache_key(audio_hash, args)
    # La trascrizione "ricucita" dal recupero delle zone cieche è una variante
    # della stessa decodifica: chiave derivata, così non si confonde con il
    # testo grezzo (che resta la base per il confronto A/B) e non si paga due
    # volte la ritrascrizione mirata a ogni run.
    cache_key_transcript_gap = cache_key_transcript + "_gap"
    # Entrambe le trascrizioni possibili dell'audio corrente (veloce e accurata)
    # sono cache ATTIVE: la scelta automatica del beam può produrle tutte e due,
    # e cancellare la seconda a fine run farebbe ripagare la trascrizione
    # accurata a ogni esecuzione (la decisione si prende solo dopo aver letto il
    # testo, quindi all'avvio non si sa quale servirà).
    cache_key_transcript_accurate = _transcript_cache_key(
        audio_hash, args, beam=DEFAULT_WHISPER_BEAM_ACCURATE
    )
    # Chiave EFFETTIVA delle parole usate dalla timeline. `--review` la rilegge
    # per ricalcolare i dubbi: se l'escalation beam vince (o le parole vengono
    # dalle zone ricucite) salvare sempre `cache_key_transcript` faceva leggere
    # la trascrizione sbagliata. Aggiornata a ogni cambio di sorgente qui sotto.
    chiave_parole_effettiva = cache_key_transcript
    # Anche la misura di confronto fra le due trascrizioni è una cache attiva:
    # rifarla a ogni run costerebbe due embedding completi per una decisione che
    # non cambia.
    cache_key_beam_ab = _beam_ab_cache_key(cache_key_slides, audio_hash, args)
    # Una cache della trascrizione con gli STESSI parametri ma nome diverso
    # (perche' il formato della chiave e' cambiato) vale quanto quella con il
    # nome giusto: si riusa. Senza questo, un aggiornamento del programma
    # costava minuti di Whisper per un cambio di nome.
    _params_trascrizione = _transcript_params(audio_hash, args)
    _chiave_trascrizione_equivalente = (
        None if args.no_cache else trascrizione_equivalente(cache_key_transcript, _params_trascrizione)
    )
    active_cache_keys: set[str] = {
        cache_key_slides,
        cache_key_transcript,
        cache_key_transcript_gap,
        cache_key_transcript_accurate,
        cache_key_beam_ab,
    }
    if _chiave_trascrizione_equivalente:
        # La cache equivalente resta: la pulizia degli orfani non deve
        # cancellarla mentre la run la riusa.
        active_cache_keys.add(_chiave_trascrizione_equivalente)

    # --- Pulizia cache ALL'AVVIO ---
    # A ogni nuova run rimuove subito le cache di slide/trascrizione di
    # PDF/audio precedenti (le chiavi sono hash del contenuto: con input nuovi
    # le vecchie cache non servono).
    _startup_cleaned = clean_orphan_cache(active_cache_keys)
    if _startup_cleaned:
        log.info("   🧹 Rimosse %d cache orfane di run precedenti (slide/trascrizione).", _startup_cleaned)

    return PreparazioneInput(
        pdf_path=pdf_path,
        audio_path=audio_path,
        pdf_hash=pdf_hash,
        audio_hash=audio_hash,
        cache_key_slides=cache_key_slides,
        cache_key_transcript=cache_key_transcript,
        cache_key_transcript_gap=cache_key_transcript_gap,
        cache_key_transcript_accurate=cache_key_transcript_accurate,
        chiave_parole_effettiva=chiave_parole_effettiva,
        cache_key_beam_ab=cache_key_beam_ab,
        chiave_trascrizione_equivalente=_chiave_trascrizione_equivalente,
        active_cache_keys=active_cache_keys,
    )
