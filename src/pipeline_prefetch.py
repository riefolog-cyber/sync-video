#!/usr/bin/env python3
"""Download anticipato dei modelli, primo avvio senza materiali, chiave della
cache slide e risoluzione dell'encoder video (P2: estrazione da main.py,
shim-compatibile).

``main.py`` re-esporta queste funzioni: ``from main import X`` continua a
funzionare per tutti i test. ``_primo_avvio_senza_materiali`` riceve
``base_dir`` e ``prefetch`` come parametri, cosi' il modulo non dipende da
``main.py``.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from config import (
    DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    DEFAULT_OPENVINO_MODEL_ID,
    IS_ARM,
    WHISPER_REVISIONI,
    _cache_hub_huggingface,
    log,
    openvino_model_complete,
    whisper_repo,
)
from hardware import choose_video_encoder, encoder_valido, ffmpeg_encoders
from machine_setup import _video_vendor, detect_gpus
from pipeline_inputs import (
    _materiali_nei_sottocartelle,
    _nomi_file_visti,
    find_audio_file,
    find_presentation_file,
)
from transcription import resolved_transcriber


def _prefetch_models(args: Any) -> bool:
    """Scarica tutti i modelli ML che la pipeline puo' usare, poi esce.

    Senza questo, i modelli (~3 GB: e5-large 2.2 GB, Whisper, OpenVINO IR
    930 MB) vengono scaricati dentro la prima run reale, mescolati al lavoro
    vero. Un timeout di rete tronca tutto a meta' e il log non distingue "modello
    mancante" da "download fallito": la prima run utile arriva dopo un'attesa
    di cui non si capisce la causa. Cosi la prima run parte con tutto in locale,
    e un eventuale fallimento e' netto e isolato.

    Ogni modello e' indipendente: quello che non e' installabile su questa CPU
    (faster-whisper su Windows ARM) viene saltato con una nota, non e' un errore.

    Returns:
        True se tutto cio' che doveva essere scaricato e' pronto.
    """
    log.info("⬇️  Download dei modelli in anticipo (una tantum)...")
    falliti: list[str] = []

    # 1) Embedding: fastembed scarica al primo caricamento, quindi basta
    #    istanziarlo. Si prova il modello richiesto e, se diverso, il fallback.
    _candidates = [args.semantic_model]
    if DEFAULT_EMBEDDING_MODEL_ALTERNATE not in _candidates:
        _candidates.append(DEFAULT_EMBEDDING_MODEL_ALTERNATE)
    falliti_embedding: list[str] = []
    embedding_pronto = False
    for model_name in _candidates:
        if not model_name:
            continue
        try:
            from semantic_sync import _load_embed_model

            if _load_embed_model(model_name, args.semantic_cache_dir) is None:
                falliti_embedding.append(f"embedding {model_name}")
                log.warning("   ⚠️  Modello embedding non caricato: %s", model_name)
            else:
                log.info("   ✅ Embedding pronto: %s", model_name)
                embedding_pronto = True
                break  # il primo che va bene basta; se fallisce si prova l'alternativo
        except ImportError:
            falliti_embedding.append("embedding (fastembed non installato)")
            log.warning("   ⚠️  fastembed non installato: embedding non scaricabile.")
            break
        except Exception as e:  # noqa: BLE001 - rete: non deve bloccare il prefetch
            falliti_embedding.append(f"embedding {model_name}")
            log.warning("   ⚠️  Download embedding fallito (%s): %s", model_name, e)

    # Il fallback e' un SUCCESSO: se l'alternativo e' pronto la pipeline puo'
    # girare, e uscire 1 dopo aver stampato "Embedding pronto" era una bugia
    # che faceva abortire l'automazione.
    falliti.extend(falliti_embedding if not embedding_pronto else [])

    # 2) faster-whisper: i pesi stanno su HuggingFace come
    #    Systran/faster-whisper-<size>. Si scarica il pacchetto senza caricarlo
    #    in memoria (il prefetch non deve costare RAM).
    if IS_ARM:
        # Nessun motore di trascrizione e' installabile su ARM nativo: scaricare
        # i pesi costa rete e spazio per un modello che nessuno potra' caricare.
        log.info(
            "   · Pesi Whisper non scaricabili su ARM nativo: "
            "motore di trascrizione non installabile."
        )
    else:
        try:
            from huggingface_hub import snapshot_download

            # Il repo non e' sempre Systran/faster-whisper-<taglia>: per 'turbo'
            # faster-whisper usa un altro repo. Sbagliarlo qui significa
            # annunciare un download che non avviene, saltare il controllo dello
            # spazio e far credere che il prefetch abbia fallito.
            repo = whisper_repo(args.whisper_model)
            if repo is None:
                # Fuori elenco (percorso locale o repo esplicito): non c'e' un repo
                # Systran da scaricare, e "Systran/faster-whisper-<percorso>"
                # sarebbe un 404 garantito.
                log.info("   · Pesi Whisper non da scaricare: %s", args.whisper_model)
            else:
                log.info("   ⏳ Download pesi Whisper %s...", repo)
                # Revisione esplicita: senza, si prende il 'main' di oggi. Se chi
                # mantiene il repo pubblica pesi nuovi, il PC di un collega scarica
                # un modello diverso da quello su cui e' stata misurata la baseline,
                # e non lo segnala: il caso silenzioso e' il peggiore di tutti.
                revisione = WHISPER_REVISIONI.get(args.whisper_model)
                if revisione is None:
                    # Senza revisione si prende il 'main' di oggi: va detto, perche' il
                    # resto del progetto dichiara che la baseline vale sui pesi fissati.
                    log.info("   · Revisione non fissata per %s: si scarica il main di oggi.", repo)
                snapshot_download(
                    repo,
                    revision=revisione,
                    cache_dir=str(_cache_hub_huggingface()),
                    # Un thread solo, non gli 8 di default: huggingface_hub
                    # verifica il supporto ai link simbolici UNA volta per
                    # cartella, ma scrive "supportati" PRIMA della prova. Su
                    # Windows senza Developer Mode due file scaricati insieme
                    # arrivano alla prova nello stesso istante, il secondo
                    # legge "si'" e `os.symlink` fallisce con WinError 1314:
                    # il prefetch diceva "pesi Whisper non pronti" con la
                    # cache gia' piena. Il download e' una tantum, la corsa no.
                    max_workers=1,
                )
                log.info("   ✅ Pesi Whisper pronti: %s", repo)
        except ImportError:
            falliti.append("pesi Whisper (dipendenze mancanti)")
            log.warning("   ⚠️  faster-whisper/huggingface_hub non installati: pesi Whisper non scaricabili.")
        except Exception as e:  # noqa: BLE001 - rete
            falliti.append(f"whisper {args.whisper_model}")
            log.warning("   ⚠️  Download pesi Whisper fallito: %s", e)

    # 3) OpenVINO IR: serve solo se il motore scelto e' OpenVINO.
    _ovino_dir = Path(args.openvino_model_dir)
    if resolved_transcriber(args.transcriber, _ovino_dir) == "openvino":
        try:
            # La sola esistenza della cartella non basta: un download
            # interrotto puo' lasciare un IR parziale che tutte le run
            # successive dichiarerebbero pronto (e la trascrizione partirebbe
            # con un modello corrotto). Usa lo stesso criterio di completezza
            # del provisioning e della selezione del motore.
            from transcription import openvino_model_id_ok

            if openvino_model_complete(_ovino_dir) and openvino_model_id_ok(
                _ovino_dir, DEFAULT_OPENVINO_MODEL_ID
            ):
                log.info("   · Modello OpenVINO gia' presente in %s", _ovino_dir)
            else:
                from transcription import download_openvino_model

                download_openvino_model(_ovino_dir)
        except Exception as e:  # noqa: BLE001 - rete
            falliti.append("openvino")
            log.warning("   ⚠️  Download modello OpenVINO fallito: %s", e)
    else:
        log.info("   · Modello OpenVINO non necessario su questa macchina (motore: %s).", args.transcriber)

    if falliti:
        log.warning(
            "\n⚠️  Alcuni modelli non sono pronti: %s\n"
            "   La pipeline puo' ripiegare su un fallback, ma la prima run sara'\n"
            "   piu' lenta o puo' fermarsi. Rilancia --prefetch-models per riprovare.",
            ", ".join(falliti),
        )
    else:
        log.info("\n✅ Tutti i modelli sono pronti. La prima run non scarichera' nulla.")
    return not falliti


def _primo_avvio_senza_materiali(
    args: Any,
    *,
    manca_presentazione: bool,
    manca_audio: bool,
    base_dir: Path,
    prefetch: Callable[[Any], bool],
) -> None:
    """Prepara il PC al primo video anche senza i file di partenza, poi esce.

    Il caso reale: si scarica lo ZIP, si avvia, e NON ci sono ancora la
    presentazione e l'audio. Prima di questa funzione il programma installava
    pacchetti, Tesseract e ffmpeg, annunciava i modelli... e poi moriva con
    "[ERRORE] File presentazione non trovato". L'utente restava con la
    sensazione di un programma rotto, mentre in realta mancavano solo i suoi
    due file.

    Qui invece si scarica anche tutto il resto e si esce con 0 dicendo
    esattamente cosa mettere nella cartella e cosa rilanciare. Il prossimo
    avvio col materiale non scarica piu' nulla.

    Si chiama solo quando il lato mancante usa i percorsi di default: un
    `--pdf slides.pptx` o `--audio voce.m4a` sbagliato e' quasi sempre un
    refuso, e trasformarlo silenziosamente in 3 GB di download sarebbe una
    sorpresa costosissima (quelli escono con errore secco prima di qui).

    Il messaggio dice QUALE dei due manca e cosa c'e' davvero nella cartella:
    il testo generico ("manca il materiale") lasciava l'utente con il file li'
    accanto a chiedersi perche' non venisse visto.
    """
    modelli_pronti = prefetch(args)
    righe = [
        "",
        "=" * 72,
    ]
    if modelli_pronti:
        righe += [
            "   Sync Video e' pronto: dipendenze, Tesseract, ffmpeg e modelli sono",
            "   gia' installati e scaricati. NON e' stato prodotto alcun video.",
        ]
    else:
        righe += [
            "   Dipendenze, Tesseract e ffmpeg sono pronti, ma NON tutti i modelli:",
            "   vedi gli avvisi qui sopra. Rilancia --prefetch-models per riprovare.",
        ]
    righe.append("")
    if manca_presentazione and manca_audio:
        righe.append("   Manca il tuo materiale (entrambi i file). Nella cartella")
    elif manca_presentazione:
        righe.append("   Manca la presentazione (l'audio invece e' a posto). Nella cartella")
    else:
        righe.append("   Manca l'audio del podcast (la presentazione invece e' a posto). Nella cartella")
    righe.append(f"     {base_dir}")
    righe.append("   servono:")
    if manca_presentazione:
        righe.append("     - la presentazione:  presentazione.pptx  (o .pdf, o .ppt)")
    else:
        trovata = find_presentation_file(base_dir)
        if trovata is not None:
            righe.append(f"   Presentazione trovata: {trovata.name}")
    if manca_audio:
        righe.append("     - l'audio del podcast: podcast.m4a (o .mp3 / .wav / .ogg / .flac)")
    else:
        trovato = find_audio_file(base_dir)
        if trovato is not None:
            righe.append(f"   Audio trovato: {trovato.name}")
    # Cosa c'e' davvero nella cartella, nomi fra virgolette: uno spazio finale
    # o una doppia estensione ("presentazione.pptx.pptx") si vedono solo cosi'.
    visti, altri = _nomi_file_visti(base_dir)
    if visti:
        righe.append("   Nella cartella vedo:")
        righe.extend(f'     - "{nome}"' for nome in visti)
        if altri:
            righe.append(f"     - ... e altri {altri} file")
    else:
        righe.append("   La cartella non contiene alcun file.")
    # Materiale finito un livello sopra o sotto (il classico ZIP con doppia
    # cartella): si segnala invece di far cercare a mano.
    vicini = _materiali_nei_sottocartelle(base_dir)
    if vicini:
        righe.append("   Ma in queste sottocartelle c'e' del materiale:")
        righe.extend(f'     - "{nome}"' for nome in vicini)
        righe.append("   Spostalo nella cartella qui sopra, non nelle sottocartelle.")
    righe.extend(
        [
            "",
            "   Poi rilancia genera_video.bat: non scarichera' piu' nulla.",
            "=" * 72,
        ]
    )
    log.info("\n".join(righe))


# Versione della cache dei testi slide. Cambia quando cambia CIO' che i testi
# contengono, non solo come si chiamano: dalla v2 le pagine con testo digitale
# usano quello e non l'OCR. Senza questo, una cache gia' scritta continuerebbe
# a restituire i testi OCR e l'innovazione non si vedrebbe mai (il caso
# silenzioso che il progetto evita). Costo del cambio: un giro di OCR in piu',
# una volta sola.
_SLIDE_CACHE_VERSION = "v2"


def _cache_key_slides(pdf_hash: str, dpi: int, lang: str) -> str:
    """Chiave della cache testi+immagini slide (stessa nei due punti d'uso)."""
    return f"slides_{pdf_hash[:12]}_{dpi}_{lang}_{_SLIDE_CACHE_VERSION}"


def _risolvi_encoder_video(args: Any) -> str:
    """Risolve "auto" anche quando l'auto-setup e' disattivato.

    ``machine_setup`` e' l'unico posto che risolveva "auto": con
    ``--no-auto-setup`` restava tale, e ``video.py`` lo trattava come GPU
    (niente ``-threads``, tentativi duplicati, chiave di riuso instabile). Qui
    si fa la STESSA scelta dell'auto-setup, senza installare nulla né
    scaricare modelli: e' una decisione, non una configurazione della macchina.
    """
    scelto = (getattr(args, "video_encoder", "") or "").strip()
    if scelto and scelto != "auto":
        return scelto
    scelto = os.environ.get("VIDEO_ENCODER", "").strip()
    if scelto and not encoder_valido(scelto):
        # Stessa validazione della CLI e di machine_setup: un refuso nel .env
        # finiva in video.encoder_args() che ripiegava su libx264 senza
        # `-threads`, con il riepilogo che dichiarava encoder GPU.
        log.warning(
            "   VIDEO_ENCODER='%s' non e' un encoder noto: lo ignoro e risolvo "
            "automaticamente (come --video-encoder auto).",
            scelto,
        )
        scelto = ""
    if scelto and scelto != "auto":
        scelto = scelto.lower()
        args.video_encoder = scelto
        return scelto
    try:
        gpus = detect_gpus()
        vendor = _video_vendor(gpus)
    except (OSError, RuntimeError, ValueError):
        vendor = "unknown"
    risolto = choose_video_encoder(vendor, ffmpeg_encoders())
    args.video_encoder = risolto
    log.info("   Video: encoder risolto a %s (auto-setup non necessario).", risolto)
    return risolto


def _avvisa_verifica_non_eseguita(args: Any, motivo: str) -> None:
    """--verify-video richiesto ma la verifica dei frame non e' raggiungibile."""
    if getattr(args, "verify_video", False):
        log.warning(
            "   [Avviso] Hai chiesto --verify-video (o --strict-sync) con %s: "
            "la verifica dei frame non viene eseguita perche' il video non e' "
            "stato generato.",
            motivo,
        )
