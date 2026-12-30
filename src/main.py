#!/usr/bin/env python3
"""
Orchestratore principale del pipeline slide-audio.
Gestisce cache/resume, dry-run, e coordina tutte le fasi.
"""

import bisect
import hashlib
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import sys
import threading
import time
import traceback
import webbrowser
from collections.abc import Collection, Mapping, Sequence
from concurrent.futures import thread as _futures_thread
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple, NoReturn, cast

import config as _config
import ui
from blocco_run import NON_DISPONIBILE, OCCUPATO, BloccoRun
from config import (
    AUTO_BEAM_AB_MARGIN,
    AUTO_BEAM_CONFUSABILITY_MAX,
    AUTO_BEAM_PINNED_RATIO,
    BASE_DIR,
    CACHE_DIR,
    DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    DEFAULT_FALLBACK_FLOW,
    DEFAULT_OPENVINO_MODEL_ID,
    DEFAULT_PDF,
    DEFAULT_RECOVERY_MAX_ZONE_SHARE,
    DEFAULT_VIDEO_BUFFER_SEC,
    DEFAULT_VIDEO_FPS,
    DEFAULT_VIDEO_THREADS,
    DEFAULT_WHISPER_BEAM_ACCURATE,
    DEFAULT_WHISPER_THREADS,
    IS_ARM,
    STOPWORDS_ITA,
    WHISPER_REVISIONI,
    _cache_hub_huggingface,
    atomic_write_text,
    bootstrap,
    log,
    openvino_model_complete,
    parse_args,
    versione_programma,
    whisper_repo,
)

# =====================================================================
# DIPENDENZE PRIMA DEGLI IMPORT PESANTI
# =====================================================================
# `config.py` e' l'unico modulo che puo' essere importato su un PC
# completamente vuoto: non ha import di terze parti in cima (hardware.py
# e' solo stdlib). Quindi da qui si puo' far partire l'installazione
# PRIMA di toccare moviepy/PIL/PyMuPDF/numpy.
#
# Senza questo blocco, `from moviepy import ...` (e subito dopo ocr, video,
# semantic_sync...) su un PC nuovo moriva con ModuleNotFoundError prima che
# `bootstrap()` - che sta dentro main() - potesse installare qualsiasi
# cosa: il traceback diceva "No module named 'moviepy'" e si fermava li',
# senza dire che il progetto si prepara da solo. E' esattamente quello che
# vedeva chi scaricava lo ZIP e l'avviava per la prima volta.
#
# Quando i pacchetti ci sono gia' la chiamata costa una lettura di metadata
# e non installa niente, quindi non rallenta test, CI e run normali.
#
# I comandi di sola ispezione pero' devono essere innocui: "versione subito e
# senza effetti" vale anche per pip, che puo' installare e arrivare fino a
# sys.exit(1) solo a FORZA di importare questo modulo. Per loro il wrapper qui
# sotto non passa nulla a config... MA solo se i moduli pesanti importati
# subito dopo ci sono gia': su un PC vuoto saltare l'installazione faceva
# morire --version/--help con ModuleNotFoundError prima di arrivare a main().
# La decisione sulla run vera e' dentro main(), dopo i fast-path, con l'argv
# effettivo passato dal chiamante.
_FLAG_SENZA_EFFETTI = frozenset({
    "--version",
    "--help",
    "-h",
    "--cache-du",
    "--elenca-lezioni",
    "--frozen-report",
    "--solo-riepilogo",
    "--solo-accessori",
    "--riepilogo-condivisibile",
    "--riepilogo-json",
    "--annulla-fix",
    # --review NON e' qui: scrive il report e le anteprime e ha bisogno di
    # ffmpeg, quindi non e' un'ispezione innocua come le altre.
})
# Moduli di terze parti senza cui gli import in cima a questo file muoiono
# con ModuleNotFoundError. `find_spec` non li esegue: e' solo un controllo
# di presenza, economico quanto la lettura di metadata gia' fatta dal
# bootstrap.
_MODULI_IMPORTATI_SUBITO = ("moviepy", "numpy", "PIL", "pymupdf")
_dipendenze_verificate = False


def _comando_senza_effetti(argv: Sequence[str]) -> bool:
    """True se argv chiede solo informazioni, senza toccare l'ambiente."""
    return any(flag in argv for flag in _FLAG_SENZA_EFFETTI)


def _moduli_gia_presenti() -> bool:
    """True se i moduli importati subito dopo sono installabili.

    Serve perche' saltare l'installazione su un PC vuoto faceva morire
    ``--version``/``--help`` con ModuleNotFoundError prima di arrivare a
    ``main()``: i moduli pesanti vengono importati subito dopo questa riga.
    Se mancano, l'installazione va fatta anche per un comando di ispezione.
    """
    return all(importlib.util.find_spec(nome) is not None for nome in _MODULI_IMPORTATI_SUBITO)


def installa_dipendenze_se_mancano(argv: Sequence[str] | None = None) -> bool:
    """Installa i pacchetti mancanti, salvo per i comandi senza effetti.

    Richiamata sia in cima (per gli import pesanti) sia dentro main() (per le
    fasi che seguono i fast-path): il flag evita di ripetere la scansione dei
    metadata quando in cima ha gia' fatto. Con ``argv=None`` si legge sys.argv,
    com'e' giusto per l'import del modulo.

    Un comando senza effetti salta pip SOLO se i moduli necessari agli import
    in cima ci sono gia': altrimenti il comando morirebbe durante l'import,
    molto prima di poter stampare la versione o l'aiuto.
    """
    global _dipendenze_verificate
    # Anche i comandi che "non toccano niente" devono rifiutare una versione
    # di Python fuori finestra PRIMA di qualsiasi pip o import pesante.
    if sys.version_info[:2] < _config._PYTHON_MIN:
        log.error(
            "❌ Serve Python %d.%d o piu' nuovo.", _config._PYTHON_MIN[0], _config._PYTHON_MIN[1]
        )
        raise SystemExit(1)
    _config._rifiuta_python_troppo_recente()
    if _dipendenze_verificate:
        return False
    argomenti = list(sys.argv[1:] if argv is None else argv)
    if _comando_senza_effetti(argomenti) and _moduli_gia_presenti():
        return False
    _dipendenze_verificate = True
    return _config.installa_dipendenze_se_mancano()


# Fast-path dei comandi di sola informazione: `--version` e `--help` non
# devono importare moviepy, numpy, PIL, PyMuPDF ne' OCR (~0,9 s misurati con
# `python -X importtime`). Con l'argomento UNICO la risposta esce qui, prima
# di installa_dipendenze_se_mancano() e degli import pesanti; combinazioni
# come `--clean-cache --version` restano al parser, che le rifiuta (exit 2).
# Solo quando il file e' il programma (`__main__`): chi lo importa resta com'e'.
if __name__ == "__main__" and sys.argv[1:] in (
    ["--version"], ["--help"], ["-h"], ["--elenca-lezioni"]
):
    if sys.argv[1:] == ["--version"]:
        print(_config.versione_programma())
        raise SystemExit(0)
    if sys.argv[1:] == ["--elenca-lezioni"]:
        from lezioni import formatta_elenco

        print(formatta_elenco(_config.BASE_DIR))
        raise SystemExit(0)
    _config.parse_args(["--help"])  # argparse stampa l'aiuto ed esce con 0
    raise SystemExit(0)


installa_dipendenze_se_mancano()

import pipeline_progress
from boundary_snap import aggancia_confini, confini_dentro_parole, starts_parole
from chunks import Word
from hardware import choose_video_encoder, disk_free_bytes, encoder_valido, ffmpeg_encoders
from machine_setup import _video_vendor, detect_gpus, machine_setup
from numeri_json import float_sicuro, intero_sicuro, numero_finito
from ocr import (
    PRESENTATION_SUFFIXES,
    _set_dpi_effettivo,
    azzera_dpi_effettivo,
    convert_presentation_to_pdf,
    extract_slides_text_ocr,
    slide_png_dpi_corrisponde,
    slide_png_valida,
    ultimo_dpi_effettivo,
)

# =====================================================================
# MODULI ESTRATTI (P2): cache + report vivono in pipeline_cache /
# pipeline_report. Qui solo shim: `from main import X` (forma usata da
# ~40 test) continua a funzionare senza modifiche. I wrapper iniettano la
# CACHE_DIR di QUESTO modulo: i test fanno `main.CACHE_DIR = tmpdir` e
# devono vedere il cambio (gli alias puri puntavano a config.CACHE_DIR).
# =====================================================================
from pipeline_cache import _json_sanitizzato, resetta_snapshot_report
from pipeline_cache import cache_path as _cache_path_impl
from pipeline_cache import clean_orphan_cache as _clean_orphan_cache_impl
from pipeline_cache import file_hash as _file_hash
from pipeline_cache import load_cache as _load_cache_impl
from pipeline_cache import save_cache as _save_cache_impl
from pipeline_cache import save_final_timeline as _save_final_timeline_impl
from pipeline_cache import save_sync_report as _save_sync_report_impl
from pipeline_inputs import (
    _clean_directory,
    _materiali_nei_sottocartelle,
    _nomi_file_visti,
    _parse_transcript_raw,
    find_audio_file,
    find_presentation_file,
    trova_input_cartella,
)
from pipeline_report import SCHEMA_REPORT, TempiPerFase
from pipeline_report import append_timing_history as _append_timing_history
from pipeline_report import format_time as _format_time
from pipeline_report import print_timing as _print_timing_impl
from pipeline_report import slide_list_text as _slide_list_text
from pipeline_review import (
    _boundary_doubt_text,
    _boundary_preview_moments,  # noqa: F401 - re-export per i test (il corpo sta in pipeline_review)
    _parola_annuncio,
    _write_boundary_previews,
)
from pipeline_review import (
    _review_boundary_doubts as _review_boundary_doubts_impl,
)
from semantic_sync import (
    SemanticOptions,
    alignment_quality_from_words,
    embed_seconds,
    last_quality,
    model_load_seconds,
    potatura_cache_embedding,
    refine_diagnostics,
    refine_timeline_from_words,
    repair_segments_from_frames_from_words,
    reset_embed_cache,
    reset_refine_diagnostics,
    reset_weak_signal_flag,
    semantic_timeline_from_words,
    set_embed_cache_enabled,
    verify_anchor_mapping_embedding,
    weak_signal_seen,
)
from timeline import (
    anchor_gaps,
    announcements_off_timeline,
    anti_flicker_floor,
    detect_flow_from_words,
    discarded_citations,
    enforce_min_durations,
    extract_slide_anchors,
    extract_slide_one_references,
    out_of_range_tail_anchor,
    reconcile_timeline,
    repetition_loops,
    tail_recovery_zone,
)
from timeline_override import (
    aggiorna_file,
    annulla_file,
    applica_override,
    fissaggi_da_voci,
    leggi_override,
    override_su_ancore,
)
from transcription import (
    Glossario,
    _write_raw_transcript,
    azzera_ripresa,
    correct_transcript_names,
    leggi_glossario,
    raw_transcript_path,
    resolved_transcriber,
    retranscribe_zone,
    transcribe_audio,
    ultima_ripresa,
    vocabolario_del_deck,
)
from updates import run_frozen_report, run_update_check
from video import (
    apri_audio_clip,
    boundary_review_sheet,  # noqa: F401 - resta qui per mock.patch("main.boundary_review_sheet") dei test
    build_video,
    durata_audio,
    frame_consistency_check,
)


# =====================================================================
# SHIM CACHE (P2): i wrapper iniettano la CACHE_DIR di QUESTO modulo —
# i test fanno `main.CACHE_DIR = tmpdir` e devono vedere il cambio
# (gli alias puri puntavano a config.CACHE_DIR, che non cambia).
# =====================================================================
def _clean_orphan_cache(active_keys: set[str]) -> int:
    """Wrapper shim: vedi pipeline_cache.clean_orphan_cache (inietta CACHE_DIR)."""
    return _clean_orphan_cache_impl(active_keys, cache_dir=CACHE_DIR)


def _save_final_timeline(
    timeline: dict[int, float],
    total_duration: float,
    *,
    sequence: Sequence[tuple[int, float]] | None = None,
) -> None:
    """Wrapper shim: vedi pipeline_cache.save_final_timeline (inietta CACHE_DIR)."""
    try:
        _save_final_timeline_impl(timeline, total_duration, cache_dir=CACHE_DIR, sequence=sequence)
    except OSError:
        raise
    except (ValueError, TypeError, OverflowError) as e:
        # Il contratto dei chiamanti e' `except OSError`: un dato non valido
        # non deve sfuggire come crash.
        raise OSError(f"timeline non valida: {e}") from e


def _save_sync_report(report: dict[str, object]) -> bool:
    """Scrive il report e restituisce True solo se l'operazione e' riuscita.

    Il marcatore `_STATO_RUN.report_generato` va impostato SOLO in caso di
    successo: con un disco pieno il JSON su disco e' ancora della run
    precedente e i chiamanti non devono pubblicarne i segmenti come nostri.
    """
    try:
        scritto = _save_sync_report_impl(report, cache_dir=CACHE_DIR)
    except (OSError, TypeError, ValueError, OverflowError, RecursionError):
        scritto = False
    # Impostare SOLO in caso di successo, e rimettere a False in caso di
    # fallimento: una scrittura successiva fallita non puo' lasciare il
    # marker `report_generato=True` di una precedente riuscita.
    _STATO_RUN.report_generato = scritto
    return scritto


def _cache_path(key: str) -> Path:
    """Wrapper shim: vedi pipeline_cache.cache_path (inietta CACHE_DIR)."""
    return _cache_path_impl(key, cache_dir=CACHE_DIR)


def _load_cache(key: str) -> dict | None:
    """Wrapper shim: vedi pipeline_cache.load_cache (inietta CACHE_DIR)."""
    return _load_cache_impl(key, cache_dir=CACHE_DIR)


def _save_cache(key: str, data: dict) -> None:
    """Wrapper shim: vedi pipeline_cache.save_cache (inietta CACHE_DIR)."""
    _save_cache_impl(key, data, cache_dir=CACHE_DIR)


# =====================================================================
# ERRORE FATALE: blocca il pipeline con messaggio uniforme
# =====================================================================
def _rimuovi_timeline_non_renderizzata() -> None:
    """Sposta la timeline di una run senza video in una copia diagnostica.

    `analysis_sync.py` la legge a prescindere dal video: se resta quella di un
    --dry-run/--preview, la confronta col video della run precedente e segnala
    mismatch inventati. Ma `prova_materiale_reale.py` lancia la pipeline con
    --dry-run e poi RILEGGE la timeline prodotta: cancellarla faceva dire
    "run non andata a fine" anche su una run perfetta. La copia porta un nome
    esplicito e non e' mai usata per verificare un video.
    """
    src = CACHE_DIR / "timeline_finale.json"
    dst = CACHE_DIR / "timeline_non_renderizzata.json"
    if src.exists():
        try:
            os.replace(src, dst)
        except OSError:
            # `os.replace` fallito: non lasciare `timeline_finale.json` (che
            # analysis_sync userebbe saltando il controllo senza_video) ne' una
            # `timeline_non_renderizzata.json` stale. Fallback: rimuovere entrambi.
            with suppress(OSError):
                dst.unlink()
            with suppress(OSError):
                src.unlink()
    else:
        # Se non c'e' timeline finale, una diagnostica vecchia resterebbe sul
        # disco e verrebbe scambiata per quella della run corrente.
        with suppress(OSError):
            dst.unlink()


def _elimina_timeline_invalida() -> None:
    """Abort prima del rendering: via la timeline E la sua copia diagnostica."""
    with suppress(OSError):
        (CACHE_DIR / "timeline_finale.json").unlink(missing_ok=True)
    with suppress(OSError):
        (CACHE_DIR / "timeline_non_renderizzata.json").unlink(missing_ok=True)


def _invalida_artefatti_run(
    messaggio: str,
    *,
    timeline_valida: bool = False,
    motivo: str | None = None,
    senza_video: bool = True,
    video_presente: bool | None = None,
    report_corrente: bool = True,
) -> None:
    """Segna come non validi report e timeline della run precedente.

    I gate che chiamano `_abort` prima della costruzione del report lasciavano
    il `sync_report.json` della run buona precedente: `--review` rispondeva 0
    e rassicurava ("niente da rivedere") su un video mai prodotto.
    """
    rapporto = CACHE_DIR / "sync_report.json"
    try:
        dati = json.loads(rapporto.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        dati = None
    scritto_report = False
    if not isinstance(dati, dict):
        # JSON valido ma non-dict (null, [], 5, "abc") lasciava il vecchio
        # riepilogo a dichiarare "lezione buona" e --review senza motivo,
        # mentre la timeline veniva comunque cancellata.
        dati = {}
    if isinstance(dati, dict):
        if not report_corrente:
            # Il report su disco e' della run PRECEDENTE: pubblicarne i segmenti
            # con la causa dell'abort di oggi faceva dire a --review e al
            # riepilogo che la lezione interrotta aveva la struttura vecchia.
            # Anche `sorgenti`/`dpi_effettivo` vanno tolti: attribuire all'abort
            # di oggi i file della lezione passata era altrettanto fuorviante.
            dati = {k: v for k, v in dati.items() if k == "versione"}
            dati["da_run_precedente"] = True
        dati["senza_video"] = senza_video
        # Il motivo della run CORRENTE sostituisce sempre quello vecchio: tenere
        # `dati.get("motivo_interruzione") or messaggio` faceva dire a --review
        # e al riepilogo la causa di un abort precedente, non di questo.
        dati["motivo_interruzione"] = motivo or messaggio
        with suppress(OSError, ValueError, RecursionError):
            # `_json_sanitizzato` + `allow_nan=False` (come `_save_sync_report`):
            # non riemettere NaN/Infinity; surrogato `\ud800` -> UnicodeEncodeError
            # e' ValueError, non OSError, e non deve impedire `_abort`.
            atomic_write_text(
                rapporto,
                json.dumps(_json_sanitizzato(dati), ensure_ascii=False, indent=2, allow_nan=False),
            )
            scritto_report = True
        if not scritto_report:
            log.warning(
                "   Report non scritto (%s): la pagina leggibile non viene aggiornata, "
                "altrimenti direbbe 'interrotto' mentre il referto su disco e' ancora valido.",
                rapporto,
            )
    # Se `_abort_senza_video` ha gia' deciso che la timeline e' valida
    # (video generato con quella timeline), non cancellarla: il caso e'
    # l'abort DOPO il rendering, dove la timeline finale descrive il video.
    # Il vecchio `gia_segnato` (report già marcato senza_video) saltava la
    # cancellazione anche quando la timeline era appena stata invalidata.
    if not timeline_valida:
        _elimina_timeline_invalida()
    # La pagina leggibile accanto al video restava quella della run buona
    # precedente, mentre il JSON diceva "interrotto": aggiornarla subito,
    # anche negli abort DOPO il rendering (--strict-sync), senza aspettare un
    # --solo-riepilogo che l'utente non sa di dover lanciare.
    output = getattr(_STATO_RUN, "output_path", None)
    # La cartella dell'output deve esistere GIA': `atomic_write_text` la ricrea
    # (`mkdir(parents=True)`), e con un output che punta a una cartella
    # cancellata nel frattempo - capita rilanciando piu' run da script -
    # l'abort risuscitava la cartella solo per lasciarci dentro un riepilogo
    # che nessuno leggera'. Se il video non puo' nascere li', la pagina accanto
    # non serve.
    if (
        output is not None
        and Path(output).parent.is_dir()
        and isinstance(dati, dict)
        and scritto_report
    ):
        try:
            from riepilogo import scrivi_riepilogo

            scrivi_riepilogo(
                dati,
                output,
                data=time.strftime("%d/%m/%Y"),
                cache_dir=CACHE_DIR,
                video_presente=(not senza_video) if video_presente is None else video_presente,
                anteprime=getattr(_STATO_RUN, "anteprime", None),
            )
        except Exception as e:  # noqa: BLE001 - best-effort, l'abort va avanti
            log.debug("   Riepilogo non aggiornato dopo l'abort (%s).", e)


def _righe_a_capo(testo: str, larghezza: int) -> list[str]:
    """Spezza ``testo`` in righe di al massimo ``larghezza`` caratteri.

    Va a capo sulle parole; una parola sola piu' lunga della riga (un percorso
    di Windows, un URL) viene spezzata a meta' invece di uscire dal riquadro.
    """
    righe: list[str] = []
    for paragrafo in str(testo).splitlines() or [""]:
        resto = paragrafo.strip()
        if not resto:
            righe.append("")
            continue
        while len(resto) > larghezza:
            taglio = resto.rfind(" ", 0, larghezza + 1)
            if taglio <= 0:
                righe.append(resto[:larghezza])
                resto = resto[larghezza:].lstrip()
                continue
            righe.append(resto[:taglio].rstrip())
            resto = resto[taglio + 1 :].lstrip()
        righe.append(resto)
    return righe or [""]


def _abort(
    message: str,
    *,
    timeline_valida: bool = False,
    motivo: str | None = None,
    senza_video: bool = True,
    video_presente: bool | None = None,
    invalida_artefatti: bool = True,
    report_corrente: bool | None = None,
) -> NoReturn:
    """Logga l'errore in un blocco uniforme ed esce con codice 1.

    ``report_corrente=None`` (default) lo decide lo stato della run: se ha già
    scritto un sync_report.json, quel report descrive il video appena prodotto e va
    conservato; prima della costruzione del report, quello su disco e' della run
    precedente e va svuotato. Il vecchio default `False` cancellava i segmenti
    del run corrente dopo il rendering (regressione del batch 47).
    """
    if report_corrente is None:
        report_corrente = bool(getattr(_STATO_RUN, "report_generato", False))
    if invalida_artefatti:
        _invalida_artefatti_run(
            message,
            timeline_valida=timeline_valida,
            motivo=motivo,
            senza_video=senza_video,
            video_presente=video_presente,
            report_corrente=report_corrente,
        )
    pipeline_progress.run_interrotta(CACHE_DIR, message)
    # Stesso riquadro del tema di console (66 colonne, bordo chiuso a destra):
    # prima il blocco era largo 72 e le righe restavano aperte, con i messaggi
    # lunghi che uscivano dal bordo. Il testo va a capo, non viene troncato.
    interno = ui.LARGHEZZA - 4
    bordo_sx = ui.colora("║ ", ui.ROSSO)
    bordo_dx = ui.colora(" ║", ui.ROSSO)
    log.error("")
    log.error("%s", ui.colora("╔" + "═" * (ui.LARGHEZZA - 2) + "╗", ui.ROSSO))
    log.error(
        "%s%s%s",
        bordo_sx,
        ui.colora(f"{'ESECUZIONE INTERROTTA':<{interno}}", ui.GRASSETTO, ui.CHIARO),
        bordo_dx,
    )
    log.error("%s", ui.colora("╠" + "═" * (ui.LARGHEZZA - 2) + "╣", ui.ROSSO))
    for riga in _righe_a_capo(message, interno):
        log.error("%s%s%s%s", bordo_sx, ui.colora(riga, ui.ROSSO), " " * (interno - len(riga)), bordo_dx)
    log.error("%s", ui.colora("╚" + "═" * (ui.LARGHEZZA - 2) + "╝", ui.ROSSO))
    log.error("")
    sys.exit(1)


def _build_video_con_gestione(
    sync_report: dict[str, object],
    slide_files: list[str],
    durations: list[float],
    audio_path: Path,
    output_path: Path,
    *,
    engine: str,
    encoder: str,
    transitions: float,
    reuse: bool,
    encoder_out: list[str],
    reused_out: list[bool],
    video_generato: bool = False,
    capitoli: Sequence[tuple[float, str]] | None = None,
    sottotitoli: str | None = None,
    lingua_sottotitoli: str = "ita",
) -> None:
    """Build video marcando il report se l'encoding fallisce.

    Prima di avviare ffmpeg si controlla lo spazio libero sul disco che
    contiene l'output: un encoding senza spazio lascierebbe un MP4 troncato
    e farebbe perdere tempo. Sotto la soglia si abortisce senza video.

    Chiamata sia al primo rendering sia a quello dopo la riparazione frame:
    senza il secondo, un fallimento li' lasciava il video vecchio presentato
    come riparato e il report senza `senza_video`.
    """
    libero = disk_free_bytes(output_path.parent)
    if libero is not None and libero < 1 * 1024 ** 3:
        _abort_senza_video(
            sync_report,
            f"Spazio disco insufficiente per il video: {libero // (1024 ** 2)} MB "
            "liberi, ne servono almeno 1024 MB. Libera spazio e rilancia.",
            motivo="spazio_disco_insufficiente",
            output_path=output_path,
            video_generato=False,
        )
    try:
        build_video(
            slide_files,
            durations,
            audio_path,
            output_path,
            fps=DEFAULT_VIDEO_FPS,
            threads=DEFAULT_VIDEO_THREADS,
            transition_duration=transitions,
            engine=engine,
            encoder=encoder,
            reuse=reuse,
            encoder_out=encoder_out,
            reused_out=reused_out,
            capitoli=capitoli,
            sottotitoli=sottotitoli,
            lingua_sottotitoli=lingua_sottotitoli,
        )
    except Exception as e:  # noqa: BLE001 - ogni encoder puo' fallire a modo suo
        sync_report.pop("audio_invariato_durante_la_run", None)
        # L'encoding e' fallito per QUESTA timeline (puo' essere quella appena
        # riparata): la timeline finale salvata prima del rendering non
        # descrive il video ripristinato. analysis_sync la confronterebbe col
        # video vecchio e segnalerebbe falsi mismatch.
        with suppress(OSError):
            (CACHE_DIR / "timeline_finale.json").unlink(missing_ok=True)
        _abort_senza_video(
            sync_report,
            f"Generazione del video fallita ({e}). Il video NON e' stato "
            "generato con questa timeline.",
            motivo="encoding_fallito",
            output_path=output_path,
            video_generato=video_generato,
        )


def _correzioni_effettive(
    correzioni: Sequence[str], words: Sequence[Any]
) -> list[str]:
    """Solo le correzioni il cui risultato e' nelle parole usate davvero.

    L'A/B puo' scartare la trascrizione accurata: le sue correzioni non
    devono finire nel report come se fossero state applicate.
    """
    parole_usate_list = [
        p.strip(" .,;:!?\"'“”\u2018\u2019").lower()
        for w in words
        for p in str(w.get("word", "")).split()
    ]
    valide: list[str] = []
    for correzione in dict.fromkeys(correzioni):
        parti = [p.strip() for p in re.split(r"\s*->\s*", correzione.lower()) if p.strip()]
        # Solo il RISULTATO della correzione deve essere nelle parole usate:
        # se c'e' ancora la forma sbagliata, la correzione non e' stata fatta.
        risultato = parti[-1] if parti else ""
        # Il risultato deve comparire come SEQUENZA CONSECUTIVA di parole:
        # "thomas more" non e' validato dal solo "thomas" di una trascrizione
        # mai corretta.
        sequenza = [
            p.strip(" .,;:!?\"'“”\u2018\u2019").lower()
            for p in risultato.split()
        ]
        if sequenza and any(
            elenco[i : i + len(sequenza)] == sequenza
            for elenco in (parole_usate_list,)
            for i in range(len(elenco) - len(sequenza) + 1)
        ):
            valide.append(correzione)
    return valide


def _abort_senza_video(
    report: dict[str, object],
    messaggio: str,
    motivo: str | None = None,
    output_path: Path | None = None,
    video_generato: bool = False,
) -> NoReturn:
    """Abort prima del rendering: il report salvato NON descrive un video.

    Il MOTIVO viene salvato: senza, `--review` e `--solo-riepilogo` leggono
    solo `senza_video` e raccontano di un `--preview`/`--dry-run` che non
    e' mai successo.
    """
    # Il video puo' esistere gia': in quel caso la timeline e' valida e il
    # report NON deve dire "nessun video generato per questa timeline".
    report["senza_video"] = not video_generato
    report["motivo_interruzione"] = motivo or messaggio
    scritto_report = _save_sync_report(report)
    # Se il video non e' ancora stato generato, la timeline finale descrive
    # un artefatto che non esiste: analysis_sync la confronterebbe col video
    # VECCHIO. Dopo il rendering invece la timeline e' valida e va conservata.
    if not video_generato:
        with suppress(OSError):
            (CACHE_DIR / "timeline_finale.json").unlink(missing_ok=True)
    # La pagina vecchia accanto al video resterebbe li' a dichiarare valida
    # una timeline che non esiste piu': si aggiorna subito, senza aspettare
    # un --solo-riepilogo che l'utente non sa di dover lanciare.
    if output_path is not None and scritto_report:
        from riepilogo import scrivi_riepilogo

        scrivi_riepilogo(
            report,
            output_path,
            data=time.strftime("%d/%m/%Y"),
            cache_dir=CACHE_DIR,
            video_presente=video_generato,
            anteprime=getattr(_STATO_RUN, "anteprime", None),
        )
    _abort(
        messaggio,
        timeline_valida=video_generato,
        motivo=motivo,
        senza_video=not video_generato,
        video_presente=video_generato,
        # NON forzare True: se la scrittura del report e' fallita il JSON su
        # disco e' ancora della run precedente e va invalidato. Lo stato
        # `report_generato`, impostato solo dopo una scrittura riuscita, decide.
    )


def _verifica_audio_invariato(
    report: dict[str, object],
    audio_path: Path,
    audio_hash: str,
    output_path: Path | None = None,
    video_generato: bool = False,
) -> None:
    """Ultimo controllo prima di usare l'audio: se e' cambiato, si ferma.

    Chiamato anche subito prima di ogni `build_video`: il primo controllo
    (prima del report) non copre i minuti di verifica frame e riparazione.
    """
    if _audio_cambiato_durante_la_run(audio_path, audio_hash):
        esito_video = (
            "Il video gia' presente e' quello della versione precedente del "
            "podcast: la verifica/riparazione NON e' stata applicata."
            if video_generato
            else "Il video NON e' stato generato."
        )
        _abort_senza_video(
            report,
            "Il file audio e' cambiato mentre la pipeline era in esecuzione: "
            "trascrizione e timeline sono state calcolate sulla versione "
            "precedente. " + esito_video + " Rilancia la "
            "pipeline con il podcast definitivo.",
            motivo="audio_sostituito_durante_la_run",
            output_path=output_path,
            video_generato=video_generato,
        )
    report["audio_invariato_durante_la_run"] = True


def _audio_cambiato_durante_la_run(audio_path: Path, audio_hash: str) -> bool:
    """True se l'audio sul disco non e' piu' quello letto all'inizio della run.

    Il podcast viene spesso rigenerato mentre il video e' in costruzione (stesso
    nome, stessa durata, contenuto diverso): trascrizione e timeline appartengono
    alla versione vecchia, e assemblarle col file nuovo darebbe un video fuorviante.
    Un file sparito o non leggibile e' comunque un cambiamento.
    """
    try:
        return _file_hash(audio_path) != audio_hash
    except OSError:
        return True


def _coda_audio_senza_parole(words: Sequence[Word], durata: float) -> float:
    """Secondi finali dell'audio che la trascrizione NON copre.

    Una trascrizione troncata (run interrotta, cache di un audio diverso) da'
    confini solo fino al punto in cui il testo si ferma: il resto diventa una
    slide unica allungata. Zero quando la trascrizione arriva in fondo.
    """
    istanti = [
        istante
        for w in words
        for istante in [numero_finito(w.get("start", 0.0), stringhe=True)]
        if istante is not None
    ]
    ultima = max(istanti, default=0.0)
    return max(0.0, durata - ultima)


def _percorso_override(indicato: str, output: Path) -> Path:
    """Dove stanno le correzioni manuali, e cosa fare se il file non c'e'.

    Un percorso indicato vince. Senza flag si cerca ``timeline_override.json``
    accanto al video (dove finisce anche il riepilogo) e poi nella radice
    del progetto; se non c'e' si restituisce comunque il posto accanto al
    video, perche' e' li' che ``--fix-slide`` lo creera'.
    """
    if indicato:
        path = Path(indicato)
        return path if path.is_absolute() else BASE_DIR / path
    accanto = output.parent / "timeline_override.json"
    if accanto.exists():
        return accanto
    nella_radice = BASE_DIR / "timeline_override.json"
    return nella_radice if nella_radice.exists() else accanto


def _carica_glossario(indicato: str, *, accanto: Path | None = None) -> Glossario:
    """Glossario della lezione: ``--glossario FILE`` oppure ``glossario.txt``.

    Un percorso indicato e mancante, o un file scritto male, fermano l'avvio
    con un messaggio chiaro (come un override invalido): correggere i nomi con
    un glossario rotto, in silenzio, e' peggio che non averlo. Un
    ``glossario.txt`` trovato per caso e illeggibile si segnala e si ignora:
    e' un aiuto, non un requisito della run.

    Senza flag si cerca accanto al video (la cartella della lezione, con
    ``--lezione``) e poi nella radice del progetto, come per
    ``timeline_override.json``.
    """
    percorso: Path | None = None
    if indicato:
        candidato = Path(indicato)
        percorso = candidato if candidato.is_absolute() else BASE_DIR / candidato
        if not percorso.is_file():
            log.error("\n❌ Glossario non trovato: %s", percorso)
            sys.exit(2)
    else:
        candidati = ([accanto / "glossario.txt"] if accanto is not None else []) + [
            BASE_DIR / "glossario.txt"
        ]
        for candidato in candidati:
            if candidato.is_file():
                percorso = candidato
                break
        if percorso is None:
            return Glossario()
    try:
        glossario = leggi_glossario(percorso)
    except (OSError, ValueError) as e:
        if indicato:
            log.error("\n❌ Glossario non valido (%s): %s", percorso.name, e)
            sys.exit(2)
        log.warning("   Glossario ignorato (%s): %s", percorso.name, e)
        return Glossario()
    log.info(
        "   [Glossario] %s: %d nome/i, %d correzione/i esplicita/e.",
        percorso.name,
        len(glossario.nomi),
        len(glossario.frasi),
    )
    return glossario


def _stessa_copia(sorgente: Path, copia: Path) -> bool:
    """True se i due file hanno stessa dimensione e mtime (copy2 li conserva).

    Un file illeggibile non e' una differenza da segnalare: si risponde True.
    """
    try:
        a, b = sorgente.stat(), copia.stat()
    except OSError:
        return True
    return a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns


def _allinea_la_copia_della_lezione(cartella: Path, scelto: Path, aggiorna: bool) -> bool:
    """Segnala (o, con ``--aggiorna-input``, sostituisce) la copia della lezione.

    La lezione tiene la SUA copia degli input: usarla e' voluto, ma il silenzio
    faceva credere che la run avesse usato il file nuovo del progetto. Con
    ``--aggiorna-input`` la copia vecchia viene sostituita da quella del
    progetto, cosi' non si deve cancellare il file a mano.

    Ritorna True solo se la copia e' stata davvero sostituita.
    """
    if scelto.parent.resolve() != cartella.resolve():
        return False
    progetto = BASE_DIR / scelto.name
    if not progetto.is_file() or _stessa_copia(progetto, scelto):
        return False
    if aggiorna:
        try:
            _copia_file_atomica(progetto, scelto)
        except OSError as e:
            log.warning(
                "   [Lezione] %s non aggiornato (%s): uso la copia della lezione.",
                scelto.name,
                e,
            )
            return False
        log.info("   [Lezione] Aggiornato %s dalla copia del progetto", scelto.name)
        return True
    log.warning(
        "   [Lezione] %s del progetto e' diverso dalla copia della lezione: "
        "uso la copia. Per aggiornarlo, usa --aggiorna-input o sostituiscilo in %s.",
        scelto.name,
        cartella,
    )
    return False


def _copia_file_atomica(sorgente: Path, destinazione: Path) -> None:
    """Copia un file con temporaneo unico + ``os.replace``.

    Un'interruzione a meta' non lascia un file troncato al posto giusto:
    o c'e' la copia intera, o resta quella precedente. Solleva ``OSError``:
    decide il chiamante se e' fatale (input della lezione) o no (cache).
    """
    temporaneo = (
        destinazione.parent
        / f".{destinazione.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        destinazione.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sorgente, temporaneo)
        os.replace(temporaneo, destinazione)
    except OSError:
        with suppress(OSError):
            temporaneo.unlink()
        raise


def _copia_atomica(sorgente: Path, destinazione: Path) -> bool:
    """``_copia_file_atomica`` best-effort: True se la copia e' riuscita."""
    try:
        _copia_file_atomica(sorgente, destinazione)
        return True
    except OSError:
        return False


def _pdf_convertito_da_riusare(
    pdf: Path, condivisa: Path, destinazione: Path
) -> tuple[Path | None, int]:
    """PDF gia' convertito per la stessa presentazione .ppt/.pptx.

    La chiave OCR usa l'hash del PDF CONVERTITO, non del sorgente: senza portare
    nella lezione anche il PDF convertito (e la sua marca MD5 del sorgente) la
    cache OCR del progetto non veniva mai trovata. La marca viene riusata dal
    convertitore della run, quindi la chiave coincidera'.
    """
    from ocr import _file_md5

    try:
        impronta = _file_md5(pdf)
    except OSError:
        return None, 0
    nome_pdf = pdf.stem + ".pdf"
    nome_marca = pdf.stem + ".src_md5"

    def _cartella_valida(cartella: Path) -> bool:
        try:
            marca = (cartella / nome_marca).read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return False
        return (cartella / nome_pdf).is_file() and marca.split("|", 1)[0] == impronta

    destinazione_ppt = destinazione / "ppt_pdf"
    if _cartella_valida(destinazione_ppt):
        return destinazione_ppt / nome_pdf, 0
    sorgente_ppt = condivisa / "ppt_pdf"
    if not _cartella_valida(sorgente_ppt):
        return None, 0
    copiati = sum(
        _copia_atomica(sorgente_ppt / nome, destinazione_ppt / nome)
        for nome in (nome_pdf, nome_marca)
    )
    if not _cartella_valida(destinazione_ppt):
        return None, copiati
    return destinazione_ppt / nome_pdf, copiati


def _riusa_cache_del_progetto(
    cartella: Path, audio: Path | None, pdf: Path | None, args: Any = None
) -> int:
    """Copia nella cache della lezione le voci gia' fatte per gli stessi input.

    L'audio e il PDF della lezione sono copie byte per byte di quelli del
    progetto, e le chiavi di cache contengono l'hash del CONTENUTO: le voci
    della cache del progetto valgono anche qui. Copia le trascrizioni
    (circa l'80% del tempo di una run), l'OCR delle slide e le misure A/B
    della presentazione corrente. Best-effort: un errore di copia lascia la
    lezione normale, che rifa' il lavoro come prima.
    """
    condivisa = Path(_config.CACHE_DIR)
    destinazione = cartella / ".cache"
    try:
        if not condivisa.is_dir() or condivisa.resolve() == destinazione.resolve():
            return 0
        patterns: list[str] = []
        copiati_extra = 0
        # La chiave A/B dipende anche dalle slide: senza `args` non si sa
        # quale presentazione sia quella corrente, quindi non si copia nulla
        # di A/B (meglio rifare la misura che riusarne una di un altro deck).
        chiave_slide: str | None = None
        if pdf is not None:
            pdf_per_hash: Path | None = pdf
            if pdf.suffix.lower() in PRESENTATION_SUFFIXES:
                pdf_per_hash, copiati_extra = _pdf_convertito_da_riusare(
                    pdf, condivisa, destinazione
                )
            if pdf_per_hash is not None:
                hash_pdf = _file_hash(pdf_per_hash)
                patterns.append(f"slides_{hash_pdf[:12]}_*.json")
                if args is not None:
                    try:
                        chiave_slide = _cache_key_slides(hash_pdf, args.dpi, args.lang)
                    except (AttributeError, TypeError, ValueError):
                        chiave_slide = None
        if audio is not None:
            hash_audio = _file_hash(audio)[:12]
            patterns.append(f"transcript_{hash_audio}_*.json")
            if chiave_slide is not None:
                patterns.append(f"beamab_{chiave_slide}_{hash_audio}*.json")
        sorgenti = [p for pattern in patterns for p in condivisa.glob(pattern)]
    except OSError:
        return 0
    copiati = copiati_extra
    for sorgente in sorgenti:
        try:
            if not sorgente.is_file():
                continue
            if (destinazione / sorgente.name).exists():
                continue
        except OSError:
            continue
        if _copia_atomica(sorgente, destinazione / sorgente.name):
            copiati += 1
    return copiati


def _rimuovi_vecchie_trascrizioni(cartella: Path, audio: Path) -> None:
    """Rimuove dalla cache della lezione le voci del vecchio audio.

    Con ``--aggiorna-input`` l'audio cambia contenuto: trascrizioni e misure
    A/B del vecchio audio occupano spazio e non possono essere riusate. La
    pulizia delle lezioni non rimuove gli orfani, quindi si cancellano qui.
    """
    try:
        nuovo = _file_hash(audio)[:12]
        voci = list((cartella / ".cache").glob("*.json"))
    except OSError:
        return
    vecchie: list[Path] = []
    for voce in voci:
        nome = voce.name
        if nome.startswith("transcript_"):
            if not nome.startswith(f"transcript_{nuovo}_"):
                vecchie.append(voce)
        elif nome.startswith("beamab_"):
            # Nome: beamab_<chiave slide>_<hash audio>_<altri campi>.json
            trovati = re.findall(r"_([0-9a-f]{12})(?=[_.])", nome)
            if not trovati or trovati[-1] != nuovo:
                vecchie.append(voce)
    rimosse = 0
    for voce in vecchie:
        try:
            voce.unlink()
            rimosse += 1
        except OSError:
            continue
    if rimosse:
        log.info(
            "   [Lezione] Rimosse %d voci del vecchio audio dalla cache della lezione.",
            rimosse,
        )
    fallite = len(vecchie) - rimosse
    if fallite:
        log.warning(
            "   [Lezione] Non ho potuto rimuovere %d voci del vecchio audio "
            "dalla cache della lezione.",
            fallite,
        )


def _trova_input_cartella(directory: Path) -> tuple[Path | None, Path | None, str]:
    """``trova_input_cartella`` con i nomi di main.py (patchabili dai test)."""
    return trova_input_cartella(
        directory, presentazione=find_presentation_file, audio=find_audio_file
    )


def _chiavi_cache_attive(
    pdf_qui: Path, audio_qui: Path, args: Any, cache_dir: Path
) -> set[str]:
    """Chiavi di cache VIVE per questa coppia presentazione+audio.

    Usata da ``--clean-cache`` per la cartella corrente e, con gli input di
    ogni lezione, per ``lezioni/NOME/.cache``: senza queste chiavi la pulizia
    cancellava trascrizione e OCR come orfani.
    """
    if pdf_qui.suffix.lower() in PRESENTATION_SUFFIXES:
        # La run vera converte PRIMA e fa l'hash del PDF convertito: hashare
        # il .pptx dava una chiave che non esiste, e la cache OCR viva veniva
        # cancellata come orfana. La conversione e' gia' in cache, quindi
        # costa poco.
        try:
            pdf_qui = convert_presentation_to_pdf(
                pdf_qui,
                cache_dir / "ppt_pdf",
                fallback_senza_grafica=args.fallback_senza_grafica,
            )
        except RuntimeError as e:
            if "SENZA grafica" not in str(e):
                raise
            # --clean-cache non produce un video: serve solo l'hash del PDF
            # per riconoscere le cache vive. Usare il degradato gia' in cache
            # non e' una scelta di qualita', e non deve trasformarsi in una
            # pulizia TOTALE con la scusa "non trovo i materiali".
            pdf_qui = convert_presentation_to_pdf(
                pdf_qui, cache_dir / "ppt_pdf", fallback_senza_grafica=True
            )
    chiave_slide = _cache_key_slides(_file_hash(pdf_qui), args.dpi, args.lang)
    hash_audio = _file_hash(audio_qui)
    # `--clean-cache` torna PRIMA di bootstrap/machine_setup, quindi qui non
    # si sa ancora quale motore/device la run usera': auto puo' passare da
    # cpu/int8 a cuda/float16 (o a OpenVINO), e la chiave di trascrizione
    # cambia di conseguenza. Si conservano tutte le trascrizioni di QUESTO
    # audio, qualunque sia il decodificatore che le ha prodotte (il prefisso
    # contiene l'hash del contenuto, non i parametri).
    return {
        chiave_slide,
        *(
            p.stem
            for p in cache_dir.glob(f"transcript_{hash_audio[:12]}_*.json")
        ),
        _transcript_cache_key(hash_audio, args),
        # La cache delle zone cieche rilette e' VIVA quanto le altre: senza
        # questa chiave `--clean-cache` la cancellava e la run dopo
        # ritrascriveva le zone (~25s l'una) da zero.
        _transcript_cache_key(hash_audio, args) + "_gap",
        _transcript_cache_key(hash_audio, args, beam=DEFAULT_WHISPER_BEAM_ACCURATE),
        _beam_ab_cache_key(chiave_slide, hash_audio, args),
        # La chiave A/B viene ricalcolata con gli args RAW, prima di
        # machine_setup: transcriber/device risolti dopo non sono gli stessi.
        # Senza questo glob `--clean-cache` cancellava la misura A/B della run
        # vera come "orfana".
        *(
            p.stem
            for p in cache_dir.glob(f"beamab_*_{hash_audio[:12]}*.json")
        ),
    }


def _presentazione_di_ripiego(cartella_corrente: Path) -> Path | None:
    """Presentazione dal progetto quando manca nella cartella della lezione.

    Annota il ripiego a debug: e' un caso raro, ma senza riga non si capisce
    quale presentazione ha scelto ``--clean-cache``.
    """
    trovato, _, _ = _trova_input_cartella(BASE_DIR)
    if trovato is not None and cartella_corrente != BASE_DIR:
        log.debug(
            "   Presentazione non trovata in %s: uso quella del progetto (%s).",
            cartella_corrente,
            trovato.name,
        )
    return trovato


def _chiavi_e_motivo_lezione(
    lezione: Path, cache_lezione: Path, args: Any
) -> tuple[set[str], str]:
    """Chiavi vive della lezione e motivo leggibile se non si ricavano."""
    try:
        pdf_qui, audio_qui, motivo = _trova_input_cartella(lezione)
        if pdf_qui is None or audio_qui is None:
            return set(), motivo
        if not pdf_qui.exists() or not audio_qui.exists():
            return set(), "i file di input della lezione"
        return _chiavi_cache_attive(pdf_qui, audio_qui, args, cache_lezione), ""
    except (OSError, TypeError, ValueError, AttributeError, RuntimeError):
        return set(), "i file di input della lezione"


def _prepara_cartella_lezione(args: Any) -> None:
    """Prepara ``lezioni/NOME``: input copiati e cache dedicata della lezione.

    I modelli ML (embedding, Whisper, OpenVINO) restano nella cache condivisa
    del progetto: sono uguali per tutte le lezioni e copiarli sprecherebbe
    GB. Tutto il resto (slide, trascrizione, report, timeline) e' per lezione.
    """
    global CACHE_DIR
    cartella = getattr(args, "lezione_dir", None)
    if cartella is None:
        return
    # Comandi di sola ispezione o manutenzione globale: non devono creare
    # cartelle ne' copiare input nella lezione (prima --cache-du e
    # --indice-lezioni con --lezione creavano lezioni/* e copiavano i file).
    if any(
        getattr(args, flag, False)
        for flag in ("cache_du", "indice_lezioni", "pulisci_backup", "frozen_report", "annulla_fix")
    ):
        return
    cartella = Path(cartella)
    cartella.mkdir(parents=True, exist_ok=True)
    aggiorna = bool(getattr(args, "aggiorna_input", False))
    # Un input scelto esplicitamente (--pdf/--audio) non va confrontato con
    # l'omonimo del progetto: e' un altro file, e --aggiorna-input non deve
    # sostituirlo con quello della radice.
    pdf_esplicito = Path(args.pdf) != cartella / DEFAULT_PDF
    audio_esplicito = bool(args.audio)

    def _copia(sorgente: Path) -> Path:
        destinazione = cartella / sorgente.name
        if sorgente.resolve() == destinazione.resolve():
            return sorgente
        if destinazione.exists():
            if not aggiorna or _stessa_copia(sorgente, destinazione):
                return destinazione
            try:
                _copia_file_atomica(sorgente, destinazione)
            except OSError as e:
                log.error(
                    "   [Lezione] Non posso aggiornare %s in %s: %s",
                    destinazione.name,
                    cartella,
                    e,
                )
                raise SystemExit(1) from e
            log.info("   [Lezione] Aggiornato %s nella lezione", sorgente.name)
            return destinazione
        try:
            _copia_file_atomica(sorgente, destinazione)
        except OSError as e:
            log.error(
                "   [Lezione] Non posso copiare %s in %s: %s",
                sorgente.name,
                cartella,
                e,
            )
            raise SystemExit(1) from e
        log.info("   [Lezione] Copiato %s in %s", sorgente.name, cartella.name)
        return destinazione

    pdf_path = Path(args.pdf_path)
    if pdf_path.exists():
        pdf_scelto = _copia(pdf_path)
        args.pdf_path = pdf_scelto
        args.pdf = str(pdf_scelto)
    elif not pdf_esplicito:
        # Default della lezione mancante: cerca nella cartella del progetto.
        sorgente = find_presentation_file(BASE_DIR)
        if sorgente is not None:
            pdf_scelto = _copia(sorgente)
            args.pdf_path = pdf_scelto
            args.pdf = str(pdf_scelto)
    if not pdf_esplicito:
        _allinea_la_copia_della_lezione(cartella, Path(args.pdf_path), aggiorna)
    pdf_della_lezione = Path(args.pdf_path) if Path(args.pdf_path).is_file() else None

    if args.audio:
        audio_sorgente = Path(args.audio)
        if not audio_sorgente.is_absolute():
            audio_sorgente = BASE_DIR / audio_sorgente
        if audio_sorgente.exists():
            args.audio = str(_copia(audio_sorgente))
    else:
        trovato_audio: Path | None = find_audio_file(cartella)
        if trovato_audio is None:
            trovato_audio = find_audio_file(BASE_DIR)
        if trovato_audio is not None:
            args.audio = str(_copia(trovato_audio))
    if args.audio and not audio_esplicito:
        aggiornato = _allinea_la_copia_della_lezione(cartella, Path(args.audio), aggiorna)
        if aggiornato:
            _rimuovi_vecchie_trascrizioni(cartella, Path(args.audio))
    # Fuori dal blocco audio: anche una lezione senza audio puo' riusare
    # l'OCR delle stesse slide.
    riusate = _riusa_cache_del_progetto(
        cartella, Path(args.audio) if args.audio else None, pdf_della_lezione, args
    )
    if riusate:
        log.info(
            "   [Lezione] Riuso %d voci di cache del progetto per gli stessi input "
            "(trascrizioni e OCR).",
            riusate,
        )

    CACHE_DIR = _config.sposta_cache_dir(cartella / ".cache")
    # Alla fine della run main() riscrive lezioni/index.html (best-effort).
    _STATO_RUN.lezione_base = BASE_DIR
    log.info("   [Lezione] Cartella della lezione: %s", cartella)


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


def _rigenera_accessori(output_path: str | Path, *, cache_dir: Path | None = None) -> int:
    """Riscrive SRT, WebVTT, capitoli e foglio anteprime dal report e dalle cache.

    Comando ``--solo-accessori``: nessuna pipeline. Legge il report dell'ultima
    run, riprende parole e slide dalle rispettive cache e riscrive gli
    accessori accanto al video con le STESSE funzioni della run (una fonte
    sola). Esce 0 se almeno un file e' stato scritto, 1 se il report manca o
    se in cache non resta niente per ricostruire gli accessori.
    """
    from pipeline_cache import latest_slides_cache, latest_transcript_words, load_sync_report
    from sottotitoli import nomi_file_accessori, percorso_vtt

    cd = cache_dir if cache_dir is not None else CACHE_DIR
    report = load_sync_report(cache_dir=cd)
    if report is None:
        log.error("Nessun report da leggere in %s.", cd / "sync_report.json")
        log.error("Lancia prima la pipeline (anche con --dry-run).")
        return 1
    slide_ids: list[int] = []
    durations: list[float] = []
    grezzi = report.get("segments")
    for segmento in grezzi if isinstance(grezzi, list) else []:
        if not isinstance(segmento, dict):
            continue
        numero, inizio, fine = (
            segmento.get("slide"),
            segmento.get("start"),
            segmento.get("end"),
        )
        if isinstance(numero, bool) or not isinstance(numero, int):
            continue
        if isinstance(inizio, bool) or isinstance(fine, bool):
            continue
        try:
            durata = float(fine) - float(inizio)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(durata):
            continue
        slide_ids.append(numero)
        durations.append(max(0.0, durata))
    preferita = report.get("transcript_cache_key")
    words = latest_transcript_words(
        cache_dir=cd,
        preferred_key=preferita if isinstance(preferita, str) else None,
    )
    slide_files, slide_texts = latest_slides_cache(cd)
    out = Path(output_path)
    _scrivi_file_accessori(out, words or [], slide_ids, durations, slide_texts)
    _scrivi_foglio_anteprime(out, slide_ids, durations, slide_files)
    percorso_srt, percorso_capitoli = nomi_file_accessori(out)
    foglio = out.with_name(out.stem + ".anteprime.png")
    percorso_vtt_file = percorso_vtt(out)
    scritti = [
        p for p in (percorso_srt, percorso_vtt_file, percorso_capitoli, foglio) if p.is_file()
    ]
    if not scritti:
        log.warning(
            "   Nessun accessorio rigenerato: in cache mancano parole o slide di questa run."
        )
        return 1
    log.info(
        "   Accessori rigenerati: %s.",
        ", ".join(ui.link(str(p), p) for p in scritti),
    )
    return 0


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


# Corpi spostati in pipeline_cache.py / pipeline_report.py (re-export shim
# sopra): _clean_orphan_cache, _save_final_timeline,
# _save_sync_report, _file_hash, _cache_path, _load_cache, _save_cache,
# _format_time, _print_timing, _append_timing_history, _slide_list_text.


def _print_timing(
    t_ocr: float,
    t_transcribe: float,
    t_sync: float,
    t_embed: float,
    t_model: float,
    t_video: float,
    t_total: float,
    *,
    video_encoder: str | None = None,
    video_presente: bool | None = None,
    t_verify: float = 0.0,
    ocr_workers: int | None = None,
    whisper_batch: int | None = None,
    thread_overrides: bool = False,
) -> None:
    """Riepilogo tempi (wrapper su pipeline_report).

    Il wrapper serve perché i test fanno ``mock.patch.object(main,
    "_append_timing_history")``: delegando con history_fn risolto QUI, a
    ogni chiamata, il patch sul namespace di main viene visto dalla stampa
    (se pipeline_report chiamasse il proprio modulo, il mock sarebbe
    invisibile e il test fallirebbe).

    ``video_encoder`` rende visibile nel riepilogo che la GPU è stata usata
    anche per l'encoding (prima era sempre libx264 su CPU, senza dirlo).
    """
    def _storia(
        ocr: float, tr: float, sync: float, emb: float, vid: float, tot: float,
        *, t_verify: float = 0.0,
    ) -> None:
        # Firma storica a sei argomenti + il tempo di verifica (parametro
        # opzionale): la CACHE_DIR e' quella di QUESTO modulo, come gli altri
        # shim, e i test che patchano `_append_timing_history` vedono il mock.
        _append_timing_history(ocr, tr, sync, emb, vid, tot, cache_dir=CACHE_DIR, t_verify=t_verify)

    _print_timing_impl(
        t_ocr, t_transcribe, t_sync, t_embed, t_model, t_video, t_total,
        history_fn=_storia,
        video_encoder=video_encoder,
        video_presente=video_presente,
        t_verify=t_verify,
        cache_dir=CACHE_DIR,
        ocr_workers=ocr_workers,
        whisper_batch=whisper_batch,
        thread_overrides=thread_overrides,
    )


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
    per_indice = {
        int(cast(int, voce.get("indice"))): voce
        for voce in refine
        if isinstance(voce, dict) and voce.get("indice") is not None
    }
    # Le vecchie diagnostiche senza "indice" non indicizzano per posizione:
    # restano senza indice e li' si usa il numero slide (comportamento storico).
    per_slide = {
        int(cast(int, voce.get("slide") or 0)): voce
        for voce in refine
        if isinstance(voce, dict)
        # Una diagnosi guidata dall'indice riguarda UNA occorrenza: non puo'
        # essere applicata alle altre con lo stesso numero di slide.
        and (indici is None or voce.get("indice") is None)
    }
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
        idx_voce = per_indice.get(int(indice)) if indice is not None else None
        if idx_voce is not None and int(cast(int, idx_voce.get("slide") or 0)) != s:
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
        int(cast(int, f.get("slide") or 0)) for f in fatti_stimati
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
    avg_z = quality.get("avg_z")
    min_z = float(quality.get("min_avg_z") or 0.0)
    avg_sim = float(quality.get("avg_sim") or 0.0)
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
    for numero in range(1, max(mostrati) + 1):
        if numero in mostrati:
            risultato.append(mostrati[numero])
            continue
        # Una slide non mostrata e' sostituita nel video dalla precedente
        # valida: usare la sua stessa PNG come riferimento non cambia il canvas.
        precedenti = [s for s in mostrati if s < numero]
        risultato.append(
            mostrati[max(precedenti)] if precedenti else mostrati[min(mostrati)]
        )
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
    for percorso, numero in zip(slide_files, slide_ids, strict=False):
        if len(fuori) >= max_slide:
            break
        numero = int(numero)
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


def _frame_check_video(
    video_path: Path,
    slide_ids: Sequence[int],
    durations: Sequence[float],
    slide_files: Sequence[str],
) -> dict[str, object]:
    """Verifica cosa è DAVVERO a schermo: un frame a metà di ogni segmento.

    Estratto in una funzione perché dopo una riparazione il video viene
    rigenerato e il controllo va ripetuto: primo e secondo controllo devono
    usare esattamente lo stesso codice, altrimenti gli esiti non sarebbero
    confrontabili.
    """
    offsets = [0.0]
    for d in durations:
        offsets.append(offsets[-1] + float(d))
    frame_check = frame_consistency_check(
        video_path,
        [(int(slide_ids[i]), offsets[i], offsets[i + 1]) for i in range(len(durations))],
        slide_files,
        CACHE_DIR / "verify_frames",
    )
    if frame_check["checked"]:
        log.info(
            "   Verifica frame vs slide: %s/%s segmenti mostrano la slide "
            "attesa (frame in .cache/verify_frames/).",
            frame_check["coherent"],
            frame_check["checked"],
        )
    unreadable = cast("list[int]", frame_check.get("unreadable") or [])
    skipped = cast("list[int]", frame_check.get("skipped") or [])
    if unreadable or skipped:
        log.warning(
            "   ⚠️ Verifica frame incompleta: slide non leggibili %s, %d segmenti "
            "non verificati. Le altre slide sono state controllate.",
            ", ".join(str(s) for s in unreadable) or "(nessuna)",
            len(skipped),
        )
    for m in cast("list[dict[str, object]]", frame_check["mismatches"]):
        log.warning(
            "   ⚠️ Verifica frame: a %.1fs il video mostra la slide %s ma "
            "la timeline dice %s (similarità %.3f).",
            m["time"],
            m["shown"],
            m["slide"],
            m["similarity"],
        )
    return frame_check


# (Corpi in pipeline_review, re-esportati sopra con gli import.)


def _review_boundary_doubts(video_path: Path) -> int:
    """Wrapper shim: vedi pipeline_review._review_boundary_doubts (inietta CACHE_DIR)."""
    return _review_boundary_doubts_impl(
        video_path,
        cache_dir=CACHE_DIR,
        interattivo=sys.stdin.isatty() and sys.stdout.isatty(),
    )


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


# Tolleranza nel confronto con il pavimento anti-flicker: i confini arrivano
# da medie di similarità, quindi "esattamente 8s" significa "8s ± rumore".
_FLOOR_TOLERANCE_SECONDS = 0.05

# Sotto questa durata una slide è "al minimo" per costruzione, non per misura:
# il pavimento anti-flicker non può scendere sotto `min_slide_seconds` (8s) se
# non è incastrata fra due ancore. Le durate che nascono dal pavimento sono
# scelte di leggibilità, quindi non sono anomalie da attribuire all'allineamento:
# senza questa tolleranza la soglia "breve" (0.25 * mediana) e il pavimento (8s)
# si toccano e la stessa slide veniva segnalata o no a seconda di 0.05s di
# arrotondamento (run del 25/09: slide 6/12/13 a 8.0s flaggate, slide 11 a
# 8.1s no). Il confronto usa la stessa tolleranza del pavimento, così le due
# soglie non possono più contraddirsi.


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


def _slide_tokens(text: str) -> list[str]:
    """Token lessicali puliti di una slide (minuscoli, >=3 char, no stopwords)."""
    return [
        t
        for t in re.findall(r"[a-zà-ù]+", text.lower())
        if len(t) >= 3 and t not in STOPWORDS_ITA
    ]


def _speech_tokens_in_window(
    words_raw: Sequence[Word], start: float, end: float
) -> list[str]:
    """Token lessicali del parlato nell'intervallo [start, end)."""
    return [
        t
        for w in words_raw
        if start <= w["start"] < end
        for t in re.findall(r"[a-zà-ù]+", w["word"].lower())
        if len(t) >= 3 and t not in STOPWORDS_ITA
    ]


def _token_f1(a: Collection[str], b: Collection[str]) -> float:
    """F1 sull'intersezione degli insiemi di token (0 se disgiunti)."""
    if not a or not b:
        return 0.0
    a_set, b_set = set(a), set(b)
    inter = len(a_set & b_set)
    if inter == 0:
        return 0.0
    precision = inter / len(a_set)
    recall = inter / len(b_set)
    return 2 * precision * recall / (precision + recall)


def _segment_content_verdict(
    speech_tokens: list[str],
    all_slide_tokens: Sequence[list[str]],
    displayed_slide: int,
) -> str:
    """Verdetto di contenuto per un segmento di durata anomala.

    Confronta il parlato del segmento con TUTTE le slide: se la slide più
    simile lessicalmente è quella mostrata -> 'coerente' (durata anomala
    reale: il podcast si è soffermato); se vince una slide DIVERSA ->
    'disallineata' (probabile errore di sincronizzazione); se il segnale è
    troppo debole -> 'incerto' (si conserva l'avviso generico).
    """
    if not speech_tokens or not all_slide_tokens:
        return "incerto"
    scores = [_token_f1(speech_tokens, st) for st in all_slide_tokens]
    best_idx = max(range(len(scores)), key=lambda i: scores[i])
    if scores[best_idx] < 0.10:
        return "incerto"
    if best_idx + 1 == displayed_slide:
        return "coerente"
    return "disallineata"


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


# =====================================================================
# CACHE SYSTEM (primitive in pipeline_cache.py, re-esportate sopra)
# =====================================================================
def _openvino_model_fingerprint(args: Any) -> str:
    """Impronta corta del modello IR che PRODUCE la trascrizione OpenVINO.

    La cartella e' un percorso (su Windows contiene ':' e '\\', e spesso '_'
    nel nome): non puo' entrare tale e quale in un nome di file, ne' nella
    chiave separata da '_' che `_spiega_trascrizione_rifatta` sa leggere.
    L'hash identifica comunque in modo univoco cartella + ID del modello.
    """
    cartella = vars(args).get("openvino_model_dir", "") if hasattr(args, "__dict__") else ""
    identita = f"{cartella}|{DEFAULT_OPENVINO_MODEL_ID}"
    return hashlib.sha1(identita.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


def _transcript_engine_params(args: Any, beam: int | None = None) -> tuple[str, list[object]]:
    """Motore RISOLTO e parametri che cambiano il TESTO della trascrizione.

    Unica fonte per la chiave di cache e per i `params` leggibili dentro la
    cache: prima le due liste erano costruite due volte, e bastava cambiarne una
    per far riusare una trascrizione prodotta con impostazioni diverse (o non
    riusare quella giusta). Restituisce anche il motore, perche' e' lui a
    decidere quali parametri contano.
    """
    engine = resolved_transcriber(args.transcriber, Path(args.openvino_model_dir))
    if engine == "openvino":
        # Il testo dipende dal modello IR, non solo dal device: due modelli
        # diversi nella stessa cartella (o due OPENVINO_MODEL_ID) producono
        # parole e timestamp diversi. L'impronta di entrambi entra nei params,
        # altrimenti cambiare modello riusa in silenzio la trascrizione vecchia.
        engine_params: list[object] = [
            args.openvino_device,
            "decode-ffmpeg-f32le",
            _openvino_model_fingerprint(args),
            # OpenVINO ignora il beam, MA la chiave di cache deve distinguere
            # la prova veloce da quella "accurata": senza, la seconda rilegge
            # la trascrizione greedy e il report dice "accurata da cache" per
            # un testo mai ri-decodificato.
            f"beam{args.whisper_beam if beam is None else beam}",
        ]
    else:
        engine_params = [
            args.whisper_device,
            args.whisper_compute_type,
            f"beam{args.whisper_beam if beam is None else beam}",
            f"batch{args.whisper_batch}",
        ]
    return engine, engine_params


def _transcript_params(audio_hash: str, args: Any, beam: int | None = None) -> dict[str, str]:
    """Parametri che determinano il TESTO prodotto da una trascrizione.

    Sono gli stessi della chiave, ma in forma leggibile: cosi' una cache
    scritta con una chiave di formato diverso (o con una chiave piu' vecchia)
    puo' essere riconosciuta come la stessa trascrizione e ripresa, invece di
    costringere a rifare minuti di Whisper.
    """
    engine, engine_params = _transcript_engine_params(args, beam)
    return {
        "audio": audio_hash,
        "lang": str(args.lang),
        "model": str(args.whisper_model),
        "engine": engine,
        "engine_params": ",".join(str(p) for p in engine_params),
    }


def _trascrizione_equivalente(chiave: str, params: dict[str, str]) -> str | None:
    """Chiave di una cache con gli STESSI parametri, ma nome diverso.

    Serve quando il formato della chiave cambia (e' successo: e' stato
    aggiunto il tag del percorso di decodifica): la cache valida c'era, ma
    con un nome diverso, e senza questo la run rifaceva minuti di Whisper per
    un cambio di nome. Le cache vecchie non hanno i parametri dentro: quelle
    non si possono riconoscere, e vengono potate come prima.

    Returns:
        La chiave della cache con gli stessi parametri, o None.
    """
    for path in sorted(CACHE_DIR.glob("transcript_*.json")):
        nome = path.stem
        if nome == chiave or nome.endswith(("_gap", "_accurate")):
            continue
        try:
            dati = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # UnicodeDecodeError e' ValueError, non JSONDecodeError: un file
            # con un byte rotto faceva morire la run prima dell'OCR.
            continue
        if not isinstance(dati, dict):
            continue
        if dati.get("params") == params:
            return nome
    return None


def _transcript_cache_key(audio_hash: str, args: Any, beam: int | None = None) -> str:
    """Chiave di cache della trascrizione.

    Deve descrivere TUTTE le scelte che cambiano il testo prodotto: il motore
    RISOLTO ('auto' non dice nulla: può essere OpenVINO o faster-whisper),
    modello, e i parametri del motore effettivamente usato (device, compute
    type, beam, batch per faster-whisper; device, cartella e ID del modello IR
    per OpenVINO).

    Senza questo, cambiare `--whisper-beam`/`--whisper-batch`, il compute type
    o il device riusava in silenzio la trascrizione prodotta con altre
    impostazioni: testo e timestamp diversi da quelli attesi, senza alcun
    avviso (la cache è per chiave, non valida il contenuto).

    Args:
        beam: beam da usare nella chiave, se diverso da quello della run. Serve
            alla decodifica accurata, che deve avere una chiave SUA (altrimenti
            la seconda trascrizione sovrascriverebbe la prima).
    """
    # Stessa fonte di `_transcript_params`: la chiave e i `params` che
    # identificano una trascrizione devono cambiare insieme, altrimenti
    # `_trascrizione_equivalente` puo' far riusare il testo del modello
    # precedente con la chiave nuova.
    engine, engine_params = _transcript_engine_params(args, beam)
    # Il modello puo' essere un repo HuggingFace ("Systran/faster-whisper-small")
    # o un percorso locale: la barra o i due punti diventerebbero separatori di
    # cartella e il file di cache finirebbe in una sottocartella inesistente.
    # I nomi standard restano identici ("small", "large-v3", "small.en").
    modello = re.sub(r"[^A-Za-z0-9._-]+", "-", str(args.whisper_model)).strip("-") or "modello"
    parts = ["transcript", audio_hash[:12], args.lang, modello, engine, *engine_params]
    return "_".join(str(p) for p in parts)


# I campi che `_transcript_cache_key` unisce, nell'ordine in cui li unisce: qui
# servono a dare un NOME alla differenza quando la cache non si può riusare.
# I due motori non hanno gli stessi parametri (faster-whisper ha beam e batch,
# OpenVINO ha il tag di decodifica e l'impronta del modello IR), quindi servono
# due mappe: la scelta si legge dal campo 'motore', all'indice 4.
_CAMPI_CHIAVE_TRASCRIZIONE = (
    "chiave",
    "audio",
    "lingua",
    "modello",
    "motore",
    "device",
    "compute",
    "beam",
    "batch",
)
_CAMPI_CHIAVE_OPENVINO = (
    "chiave",
    "audio",
    "lingua",
    "modello",
    "motore",
    "device",
    "decodifica",
    "ovino_modello",
)


def _spiega_trascrizione_rifatta(cache_key: str, audio_hash: str) -> str:
    """Perché il testo si rifà invece di arrivare dalla cache, in una riga.

    La chiave contiene l'hash del CONTENUTO dell'audio e i parametri di
    decodifica: basta cambiare una variabile `WHISPER_*`, o riscaricare il
    podcast da NotebookLM (byte diversi, stessa parlata), per rifare minuti di
    lavoro. Fino a ora l'unico segnale era il tempo che passava: qui la
    differenza si nomina, confrontando la chiave corrente con le trascrizioni
    rimaste in `.cache/`.

    Non decide niente e non tocca la cache: legge le chiavi e le descrive.
    """
    if _cache_path(cache_key).exists():
        return "la cache esiste ma non contiene la trascrizione (file incompleto)"
    chiavi = sorted(p.stem for p in CACHE_DIR.glob("transcript_*.json") if p.stem != cache_key)
    attuale = cache_key.split("_")
    for altra in chiavi:
        campi = altra.split("_")
        if len(campi) < 2 or campi[1] != audio_hash[:12]:
            continue  # cache di un altro audio: non spiega niente su questa
        # I nomi dei campi valgono solo se le tre sequenze hanno la stessa
        # lunghezza: un formato di chiave diverso si dichiara, non si indovina
        # (la mappa mentirebbe sui nomi, ed è peggio di un messaggio generico).
        motore = attuale[4] if len(attuale) > 4 else ""
        nomi = (
            _CAMPI_CHIAVE_OPENVINO if motore == "openvino" else _CAMPI_CHIAVE_TRASCRIZIONE
        )
        if len(campi) != len(attuale) or len(attuale) != len(nomi):
            return "stesso audio, ma i parametri sono cambiati (formato di chiave diverso)"
        diversi = [
            f"{nome}: {vecchio} -> {nuovo}"
            for nome, vecchio, nuovo in zip(nomi, campi, attuale, strict=True)
            if vecchio != nuovo
        ]
        if diversi:
            # La direzione è dichiarata: senza "in cache -> adesso" l'ordine
            # della freccia è un indovinello, e qui si sta spiegando un ritardo.
            return (
                "stesso audio, parametri diversi (in cache -> adesso: "
                + ", ".join(diversi)
                + ")"
            )
    if chiavi and len(chiavi[0].split("_")) >= 2:
        return (
            "l'audio è cambiato: in .cache/ c'è la trascrizione di un altro file "
            f"({chiavi[0].split('_')[1]} contro {audio_hash[:12]})"
        )
    return "nessuna trascrizione in cache per questo audio"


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


def _beam_ab_cache_key(slides_key: str, audio_hash: str, args: Any) -> str:
    """Chiave della misura di confronto fra le due trascrizioni.

    Contiene tutto ciò che può cambiare la MISURA: le slide (testi OCR),
    l'audio, il modello di embedding e i parametri dell'allineamento. NON
    contiene ``AUTO_BEAM_AB_MARGIN``: la misura è un dato, la decisione si
    riapplica a ogni run, quindi cambiare soglia non invalida nulla.

    Il nome è CORTO: ``beamab_<slide>_<audio12>_<impronta16>``. Tutti i campi
    entrano nell'impronta (sha256 dei campi uniti), ma non nel nome del file.
    Un nome lungo ~195 caratteri, dentro una cartella progetto profonda
    (OneDrive, nome utente lungo), superava il limite di 260 caratteri di
    Windows. L'hash dell'audio resta nel nome perché i glob di pulizia e copia
    (``beamab_*_<audio12>*.json``) lo cercano lì.
    """
    model_tag = re.sub(r"[^A-Za-z0-9]+", "-", args.semantic_model.rsplit("/", 1)[-1]).strip("-")

    def campo(nome: str, default: str = "") -> str:
        # `vars()` e' fondamentale: con un MagicMock nei test, `getattr`
        # inventerebbe un oggetto con `<` e spazi nel nome, rendendo la chiave
        # un percorso di file non valido su Windows.
        valore = vars(args).get(nome) if hasattr(args, "__dict__") else getattr(args, nome, None)
        if not isinstance(valore, (str, int, float, bool)):
            return default
        return re.sub(r"[^A-Za-z0-9]+", "-", str(valore)).strip("-")

    campi = [
        slides_key,
        audio_hash[:12],
        model_tag,
        f"w{args.semantic_window}",
        f"d{args.semantic_min_duration}",
        f"t{args.semantic_temperature}",
        # La misura A/B confronta DUE TRASCRIZIONI: se cambia il motore o
        # il modello, il `delta_avg_z` misurato prima non descrive piu'
        # queste parole e la scelta del beam sarebbe inventata.
        f"tr{campo('transcriber', 'auto')}",
        f"m{campo('whisper_model')}",
        f"dv{campo('whisper_device')}",
        f"ct{campo('whisper_compute_type')}",
        f"bm{campo('whisper_beam')}",
        # La trascrizione "accurata" usa QUESTO beam: cambiarlo produce
        # parole diverse ma la chiave A/B restava identica e riusava una
        # misura fatta su un'altra decodifica.
        f"abm{DEFAULT_WHISPER_BEAM_ACCURATE}",
        f"ba{campo('whisper_batch')}",
        f"lg{campo('lang')}",
        f"ov{campo('openvino_model_dir')}",
        f"ovd{campo('openvino_device')}",
        f"ovm{re.sub(r'[^A-Za-z0-9]+', '-', str(_openvino_model_fingerprint(args))).strip('-')}",
    ]
    impronta = hashlib.sha256("_".join(campi).encode("utf-8")).hexdigest()[:16]
    return f"beamab_{slides_key}_{audio_hash[:12]}_{impronta}"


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


def _compare_transcript_alignment(
    args: Any,
    slide_texts: list[str],
    total_slides: int,
    total_duration: float,
    greedy_words: list[Word],
    accurate_words: list[Word],
    cache_key: str = "",
) -> dict[str, object]:
    """Misura la qualità di allineamento delle due trascrizioni dell'audio.

    Le due trascrizioni sono misurate con lo STESSO metro e SENZA ancore:
    è esattamente il caso in cui il testo decide la timeline, quindi la
    differenza misura la trascrizione e non i vincoli. ``concordance`` e
    ``confusability`` restano nel risultato perché su un deck confondibile
    (slide quasi-duplicate) il confronto è rumore e va riconosciuto come tale.

    La misura costa due embedding completi (~25s per trascrizione su un podcast
    di 17 minuti): viene quindi messa in cache e riusata, perché la decisione va
    riapplicata identica a ogni run.
    """
    if cache_key and not args.no_cache:
        cached = _load_cache(cache_key)
        ab_cached = cached.get("ab") if cached else None
        if isinstance(ab_cached, dict):
            log.info("   [Beam] Misura di confronto recuperata dalla cache (nessun re-embedding).")
            note = dict(ab_cached)
            note["from_cache"] = True
            return note
    options = SemanticOptions(
        model_name=args.semantic_model,
        cache_dir=args.semantic_cache_dir,
        window_seconds=args.semantic_window,
        min_slide_duration=args.semantic_min_duration,
        min_avg_z=args.semantic_min_z,
        temperature=args.semantic_temperature,
    )
    t0 = time.time()
    q_greedy = alignment_quality_from_words(
        slide_texts, greedy_words, total_slides, total_duration, options=options
    )
    q_accurate = alignment_quality_from_words(
        slide_texts, accurate_words, total_slides, total_duration, options=options
    )
    elapsed = time.time() - t0
    if q_greedy is None or q_accurate is None:
        log.info(
            "   [Beam] Confronto non calcolabile (segnale insufficiente o modello "
            "embedding non disponibile): tengo la trascrizione accurata."
        )
        return {"error": "qualità non calcolabile", "from_cache": False}

    delta = float(q_accurate["avg_z"]) - float(q_greedy["avg_z"])
    if delta > 0:
        winner, verdict = "accurate", "avrebbe vinto la decodifica ACCURATA"
    elif delta < 0:
        winner, verdict = "greedy", "avrebbe vinto la decodifica VELOCE"
    else:
        winner, verdict = "pari", "le due decodifiche sono equivalenti"
    log.info(
        "   [Beam] Confronto sulle stesse slide, senza ancore: veloce %.3f, accurata "
        "%.3f (Δ %+.3f) -> %s (%.0fs).",
        float(q_greedy["avg_z"]),
        float(q_accurate["avg_z"]),
        delta,
        verdict,
        elapsed,
    )
    note = {
        "greedy": {k: round(v, 4) for k, v in q_greedy.items()},
        "accurate": {k: round(v, 4) for k, v in q_accurate.items()},
        "delta_avg_z": round(delta, 4),
        "would_have_won": winner,
        "seconds": round(elapsed, 1),
        "from_cache": False,
    }
    if cache_key and not args.no_cache:
        _save_cache(cache_key, {"ab": note})
    return note


def _transcribe_with_accurate_beam(
    audio_path: Path,
    args: Any,
    cache_key_accurate: str,
) -> tuple[str, list[Word], dict[str, object]]:
    """Rifà la trascrizione con il beam di massima accuratezza (o la riprende).

    Restituisce (testo, parole raw, nota per il report). Il testo della
    decodifica veloce resta in cache sotto la sua chiave: la scelta automatica
    non cancella il lavoro già fatto, e la run successiva ritrova entrambe le
    trascrizioni senza rifare nulla.
    """
    beam = DEFAULT_WHISPER_BEAM_ACCURATE
    cached = None if args.no_cache else _load_cache(cache_key_accurate)
    # Una voce vecchia (scritta prima che `words_raw` venisse salvato) può
    # contenere il testo ma non le parole: riusarla farebbe sostituire il testo
    # veloce senza aggiornare i tempi, e il confronto A/B finirebbe per
    # confrontare la trascrizione veloce con se' stessa. Trattarla come miss.
    parole_cached = cast("list[Word] | None", cached.get("words_raw")) if cached else None
    if cached and "transcript" in cached and parole_cached:
        log.info("   [Beam] Trascrizione accurata (beam %d) recuperata dalla cache.", beam)
        return cast(str, cached["transcript"]), parole_cached, {
            "accurate_beam": beam,
            "accurate_from_cache": True,
        }

    t0 = time.time()
    transcript, words = transcribe_audio(
        audio_path,
        language=args.lang,
        model_size=args.whisper_model,
        transcriber=args.transcriber,
        openvino_model_dir=Path(args.openvino_model_dir),
        openvino_device=args.openvino_device,
        whisper_device=args.whisper_device,
        whisper_compute_type=args.whisper_compute_type,
        whisper_beam=beam,
        whisper_batch=args.whisper_batch,
        whisper_device_explicit=getattr(args, "whisper_device_explicit", False),
        # La seconda decodifica deve rispettare --no-ripresa come la prima:
        # senza, l'utente che ha disattivato il parziale lo vedeva riapparire
        # proprio nella prova accurata.
        no_ripresa=getattr(args, "no_ripresa", False),
    )
    seconds = time.time() - t0
    if not args.no_cache:
        _save_cache(cache_key_accurate, {"transcript": transcript, "words_raw": words})
    log.info("   [Beam] Trascrizione accurata (beam %d) completata in %.0fs.", beam, seconds)
    return transcript, words, {"accurate_beam": beam, "accurate_seconds": round(seconds, 1)}


# =====================================================================
# AUTO-DETECTION FLUSSO
# =====================================================================
def _detect_flow(transcript: str, words: list[Word] | None) -> str | None:
    """
    Auto-rileva il flusso di sincronizzazione dal contenuto della trascrizione.

    Preferisce l'analisi word-level (``detect_flow_from_words``), robusta ai
    numeri in parole ("slide tre" → slide-audio). Se le parole raw non sono
    disponibili, ripiega sulla regex della trascrizione compatta.

    Restituisce:
        "slide-audio" se trova numeri di slide espliciti ("slide 2", "slide tre"...)
        "audio-slide" se trova "blocco successivo" senza numeri di slide
        None se non c'è nessun segnale: l'audio non annuncia le slide, quindi
            non è sincronizzabile e chi chiama interrompe la run
    """
    if words:
        flow = detect_flow_from_words(words)
        if flow:
            return flow
    has_slide_numbers = bool(re.search(r"slide\s*\d+", transcript, re.IGNORECASE))
    has_blocco = bool(re.search(r"blocco\s+succe", transcript, re.IGNORECASE))

    if has_slide_numbers:
        return "slide-audio"
    elif has_blocco:
        return "audio-slide"
    else:
        return None


def _resolve_flow(
    args: Any, transcript: str, words: list[Word] | None
) -> tuple[str, bool]:
    """Sceglie il flusso di sincronizzazione: manuale, rilevato o assunto.

    Il fallback ESISTE perche' un audio senza annunci non e' un errore:
    il podcast puo' essere stato generato con un altro prompt o essere
    un dibattito libero, ma il parlato parla comunque delle slide.
    Fermare la run prima della sincronizzazione lasciava l'utente senza
    video e senza alternativa, perche' l'unico modo di procedere
    (``--flow``) andava scoperto leggendo l'errore.

    Senza riferimenti riconoscibili si assume ``DEFAULT_FALLBACK_FLOW``
    (con zero ancore nel testo i due flussi estraggono comunque niente,
    e se un'ancora sfuggita al rilevatore c'e' "slide N" e' la piu'
    precisa) e la timeline viene STIMATA dal contenuto.
    ``--require-flow`` ripristina l'interruzione per chi preferisce
    fallire invece di degradare (batch/CI).

    Returns:
        ``(flusso, assunto)``: ``assunto`` e' True solo nel fallback, e
        chi chiama lo usa per non applicare la soglia di copertura
        (con zero ancore fallirebbe sempre, cioe' disattiverebbe il
        fallback stesso).
    """
    if args.flow is not None:
        log.info("   Flusso specificato manualmente: %s", args.flow)
        return args.flow, False

    detected = _detect_flow(transcript, words)
    if detected is not None:
        log.info("   Flusso auto-rilevato: %s (usa --flow per sovrascrivere)", detected)
        return detected, False

    if getattr(args, "require_flow", False):
        _abort(
            "Nessun flusso rilevato: nella trascrizione non ci sono "
            "riferimenti riconoscibili ('slide N' per slide-audio, "
            "'blocco successivo' per audio-slide), e con --require-flow la "
            "run si ferma. Rigenera l'audio annunciando le slide "
            "('Passiamo alla slide N', vedi PROMPT_PRESENTAZIONE "
            "(PREDEFINITO).md), oppure togli --require-flow per procedere "
            "con la timeline stimata."
        )

    log.warning(
        "\n   [Avviso] Nessun riferimento alle slide nella trascrizione "
        "('slide N' / 'blocco successivo').\n"
        "   Procedo comunque in modalita' stimata (flusso assunto: %s): "
        "senza ancore i confini delle slide li decide il CONTENUTO del "
        "parlato, non gli annunci.\n"
        "   Il video esce; la precisione dei confini e' quella che l'audio "
        "permette. Per confini esatti rigenera il podcast annunciando le "
        "slide (vedi PROMPT_PRESENTAZIONE (PREDEFINITO).md); per "
        "fermarti invece di procedere usa --require-flow.",
        DEFAULT_FALLBACK_FLOW,
    )
    return DEFAULT_FALLBACK_FLOW, True


# Quanto una run aspetta che l'altra finisca, prima di rinunciare (il blocco
# e' del sistema operativo: quando l'altra run muore il blocco si libera da
# solo, quindi l'attesa non e' un'attesa cieca).
_BLOCCO_ATTESA_SECONDI = 900.0
# Blocco della run corrente: per THREAD, non un global. Due main() concorrenti
# nello stesso processo altrimenti sovrascrivevano il riferimento a vicenda.
_STATO_RUN = threading.local()

# Sotto questa durata media per pagina il podcast e' probabilmente troppo
# sintetico: il prompt chiede sezioni da 45-180 secondi, e a 20s per pagina il
# video scorre. L'avviso arriva prima della trascrizione (la fase lunga):
# l'OCR di poche pagine costa un secondo, Whisper costa minuti.
_SECONDI_MINIMI_PER_PAGINA = 30.0


def _avviso_materiale_poco_denso(n_slide: int, durata: float) -> None:
    """Avvisa se il parlato e' poco rispetto alle pagine.

    La durata arriva gia' letta da chi ha aperto l'audio all'inizio della run:
    riaprire lo stesso file solo per `.duration` costava un secondo accesso a
    ffprobe (e su Windows un altro handle sul file), senza nessuna informazione
    in piu'.
    """
    if durata <= 0 or n_slide <= 0:
        return
    per_pagina = durata / n_slide
    if per_pagina < _SECONDI_MINIMI_PER_PAGINA:
        log.warning(
            "   ⚠️  %d pagine in %s: %.0fs per pagina. Le sezioni del podcast "
            "dovrebbero durare 45-180s: cosi' il video scorre. Meglio un "
            "podcast piu' lungo (o meno pagine).",
            n_slide,
            _format_time(durata),
            per_pagina,
        )


def _anchor_coverage_ok(n_anchored: int, total_slides: int, minimum: float) -> bool:
    """True se la copertura delle ancore raggiunge la soglia minima.

    Copertura = ancore trovate / transizioni (slide 2..N). Con una sola slide
    non ci sono transizioni: copertura vacua, sempre ok. Soglia <= 0 disattiva.
    """
    transitions = max(total_slides - 1, 0)
    if transitions <= 0 or minimum <= 0:
        return True
    return n_anchored / transitions >= minimum


def _coverage_gate_fails(
    flow_assumed: bool, n_anchored: int, total_slides: int, minimum: float
) -> bool:
    """True se la soglia di copertura deve FERMARE la run.

    Con il flusso assunto le ancore sono zero per definizione: applicare
    la soglia significherebbe fermarsi sempre, cioe' annullare il
    fallback che esiste apposta per far uscire il video anche senza
    annunci. Il gate esplicito ``--require-full-anchors`` resta attivo,
    perche' li' la scelta di fermarsi e' dell'utente.
    """
    if flow_assumed:
        return False
    return minimum > 0 and not _anchor_coverage_ok(n_anchored, total_slides, minimum)


def _thin_slide_advice() -> str:
    """Rimedio per una slide con durata troppo breve.

    L'unico flusso supportato è slide -> podcast, dove ogni pagina è annunciata:
    il rimedio è ampliare l'audio oppure pronunciare un'ancora esplicita.
    """
    return (
        "amplia l'audio su quei temi oppure fai pronunciare "
        "un'ancora esplicita 'slide N' al momento della transizione"
    )


class ZoneRecovery(NamedTuple):
    """Esito di una passata di recupero delle zone cieche.

    ``skipped`` dice che le zone non sono state ritrascritte perché coprivano
    troppo audio: chi chiama DEVE poterlo distinguere da "ritrascritte e non ha
    trovato niente", perché nel primo caso il rimedio è ancora da fare.

    ``tried`` sono le impronte delle zone tentate (anche quelle saltate perché
    il contenuto non è cambiato): senza questo registro ogni run ritrascrive
    le stesse zone (~25s l'una) per trovare, di nuovo, niente.
    """

    words: list[Word]
    anchors: dict[int, float]
    seconds: float
    recovered: list[int]
    skipped: bool
    tried: list[str]


def _zone_hash(words: Sequence[Word], lo: float, hi: float) -> str:
    """Impronta del CONTENUTO di una zona cieca.

    Due zone con lo stesso contenuto (stesse parole, stessi tempi) sono la
    stessa zona: ritrascriverla darebbe lo stesso risultato. L'impronta
    cambia se cambia una parola o un tempo, e in quel caso la zona va
    ritrascritta davvero.
    """
    dentro = [
        f"{w['word']}@{float(w['start']):.2f}"
        for w in words
        if lo <= float(w["start"]) <= hi
    ]
    return hashlib.sha1(
        ("|".join(dentro) + f"@{lo:.1f}-{hi:.1f}").encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:16]


def _recover_anchor_zones(
    words: list[Word],
    flow_anchors: dict[int, float],
    total_slides: int,
    total_duration: float,
    audio_path: Path,
    args: Any,
    flow: str,
    max_zone_share: float | None = DEFAULT_RECOVERY_MAX_ZONE_SHARE,
    zones_tentate: Sequence[str] = (),
    *,
    vocabolario_nomi: dict[str, int] | None = None,
    correzioni_nomi: list[str] | None = None,
    glossario: Glossario | None = None,
) -> ZoneRecovery:
    """Ritrascrive le zone cieche e restituisce le ancore che ne tornano.

    Il beam veloce mangia intere frasi nelle zone difficili ("la c' la c'..."
    invece di "Passiamo alla slide 3", run del 13/10): l'ancora non è storpiata,
    è distrutta, e nessuna mappa di varianti può recuperarla. Si ritrascrive SOLO
    la zona col beam accurato, e le zone si localizzano con quello che le ancore
    già dicono (tre indizi, tutti deterministici):

    - ``anchor_gaps``: un buco sequenziale fra due ancore (serve la coppia);
    - ``repetition_loops``: un ciclo ripetuto, che distrugge il testo anche
      senza lasciare un buco nella sequenza;
    - ``tail_recovery_zone``: la coda, dove a destra c'è solo la fine dell'audio
      e nessuna ancora può delimitare niente.

    Le zone si fondono prima di ritrascrivere (una passata sola dove si
    sovrappongono: il loop di una zona di coda non si paga due volte) e le parole
    nuove sostituiscono quelle vecchie dentro la zona. La sincronizzazione a
    valle usa ``words_raw``, quindi beneficia anche lei.

    Cosa NON promette: che l'annuncio ci sia. Una zona è un'IPOTESI su dove può
    stare, e il log la dichiara; se dentro non c'è nessuna menzione, si è speso
    tempo e nient'altro. Il costo lo conta il chiamante (i secondi tornano qui).

    Cosa NON fa, e lo dice: quando le zone coprono più di ``max_zone_share``
    dell'audio, non è più un recupero mirato. Succede con poche ancore lontane
    fra loro, ed è il caso in cui la decodifica accurata dell'audio intero è
    comunque in arrivo: ritagliare i pezzi costerebbe quasi come decodificare
    tutto, e in più senza il confronto fra le due trascrizioni. Lì il recupero si
    salta (0 secondi spesi) e il passo successivo fa il suo lavoro. Con
    ``max_zone_share=None`` il vincolo è disattivo e le zone si ritrascrivono
    sempre.

    Args:
        words: parole della trascrizione corrente (veloce, o accurata).
        flow_anchors: ``{slide: tempo}`` delle ancore già note.
        total_slides: slide del deck.
        total_duration: durata dell'audio (nessuna zona esce da lì).
        audio_path: audio da cui ritagliare le zone.
        args: argomenti della run (modello e lingua della ritrascrizione).
        flow: flusso rilevato: le ancore si rileggono con la stessa grammatica.
        max_zone_share: quota massima di audio copribile dalle zone (vedi sopra),
            oppure None per ritrascrivere sempre.
        zones_tentate: impronte delle zone gia' ritrascritte in una run
            precedente. Una zona con lo STESSO contenuto viene saltata: il
            risultato sarebbe lo stesso (e costerebbe ~25s).
        vocabolario_nomi: nomi propri del deck, calcolati UNA volta dalla run.
            Anche le zone ritrascritte vanno trattate come la trascrizione
            veloce e quella accurata, altrimenti un nome corretto nei primi
            minuti resta storpiato proprio nel punto in cui serve a trovare
            un'ancora.
        correzioni_nomi: lista condivisa in cui annotare le correzioni fatte
            (finisce nel report: si vede COSA e' stato cambiato).

    Returns:
        Uno ``ZoneRecovery``: le parole ricucite, le ancore complete, il tempo
        speso a ritrascrivere, le slide la cui ancora esiste solo grazie a questa
        passata (in ordine crescente) e se il recupero è stato saltato per quota.
    """
    zone_anchor = [(lo, hi) for _, lo, hi in anchor_gaps(flow_anchors, total_slides)]
    zone_loop = [(max(0.0, lo), min(total_duration, hi)) for lo, hi in repetition_loops(words)]
    zone_tail = tail_recovery_zone(flow_anchors, total_slides, total_duration)
    tutte = sorted(
        zone_anchor
        + [z for z in zone_loop if z[1] > z[0]]
        + ([(zone_tail[1], zone_tail[2])] if zone_tail else [])
    )
    fuse: list[list[float]] = []
    for lo, hi in tutte:
        if fuse and lo <= fuse[-1][1] + 1.0:
            fuse[-1][1] = max(fuse[-1][1], hi)
        else:
            fuse.append([lo, hi])
    coperta = sum(hi - lo for lo, hi in fuse)
    if (
        max_zone_share is not None
        and total_duration > 0
        and fuse
        and coperta / total_duration > max_zone_share
    ):
        log.info(
            "   [Gap] Le zone cieche coprono %s dell'audio (%d zone): non è più una "
            "ritrascrizione mirata, quindi non la faccio: il testo lo rifà per "
            "intero la decodifica accurata, in un passaggio solo.",
            f"{coperta / total_duration:.0%}",
            len(fuse),
        )
        return ZoneRecovery(words, dict(flow_anchors), 0.0, [], True, list(zones_tentate))

    # Le zone gia' ritrascritte con lo STESSO contenuto non si rifanno: il
    # risultato sarebbe lo stesso (misurato: ~25s l'una, a ogni run). L'impronta
    # e' del CONTENUTO, non dei limiti: se una parola e' cambiata la zona
    # cambia e va ritrascritta davvero.
    tentate = set(zones_tentate)
    da_fare: list[tuple[float, float]] = []
    impronte: list[str] = []
    impronte_per_zona: dict[tuple[float, float], str] = {}
    for lo, hi in fuse:
        impronta = _zone_hash(words, lo, hi)
        impronte_per_zona[(lo, hi)] = impronta
        # Solo le zone gia' riuscite restano "tentate": un futuro retry
        # deve poter riprovare quelle fallite (ffmpeg/model manager).
        if impronta in tentate:
            impronte.append(impronta)
            log.info(
                "   [Gap] Zona %.1f-%.1fs gia' ritrascritta con lo stesso "
                "contenuto: la salto (risparmio ~25s, risultato identico).",
                lo,
                hi,
            )
            continue
        da_fare.append((lo, hi))

    def _fusa(lo: float, hi: float) -> tuple[float, float]:
        """La zona fused che contiene questa zona (per i log)."""
        for flo, fhi in fuse:
            if lo >= flo - 1.0 and hi <= fhi + 1.0:
                return flo, fhi
        return lo, hi

    _da_fare = set(da_fare)
    for mancanti, lo, hi in anchor_gaps(flow_anchors, total_slides):
        if _fusa(lo, hi) not in _da_fare:
            continue
        log.info(
            "   [Gap] Slide %s senza ancora tra due ancore (%.1f-%.1fs): "
            "ritrascrivo la zona col beam accurato...",
            ", ".join(str(s) for s in mancanti),
            lo,
            hi,
        )
    for lo, hi in zone_loop:
        if _fusa(lo, hi) not in _da_fare:
            continue
        log.info(
            "   [Gap] Testo inaffidabile (loop %.1f-%.1fs): ritrascrivo la zona col beam accurato...",
            lo,
            hi,
        )
    if zone_tail and _fusa(zone_tail[1], zone_tail[2]) in _da_fare:
        log.info(
            "   [Gap] Coda senza ancora a destra (%s): ritrascrivo %.1f-%.1fs "
            "per cercarne l'annuncio col beam accurato...",
            ", ".join(f"slide {s}" for s in zone_tail[0]),
            zone_tail[1],
            zone_tail[2],
        )
    seconds = 0.0
    for lo, hi in da_fare:
        t0 = time.time()
        nuove = retranscribe_zone(
            audio_path,
            lo,
            hi,
            model_size=args.whisper_model,
            language=args.lang,
            # Stesso budget della decodifica principale. Senza questo argomento
            # faster-whisper sceglie da solo e su questa macchina il default si
            # comporta come 4 thread: la zona del run del 15/10 (220s) pagava
            # ~28% in piu' del necessario, e le zone sono la fase che decodifica
            # piu' volte (misurato: 32.6s -> 24.7s, testo identico).
            cpu_threads=DEFAULT_WHISPER_THREADS,
        )
        seconds += time.time() - t0
        if not nuove:
            continue  # fallimento transiente: NON segnare la zona come tentata
        impronte.append(impronte_per_zona[(lo, hi)])
        nuove = correct_transcript_names(
            nuove, vocabolario_nomi, correzioni_nomi, glossario=glossario
        )
        words = sorted(
            [w for w in words if not (lo <= float(w["start"]) <= hi)] + nuove,
            key=lambda w: float(w["start"]),
        )
        _write_raw_transcript(words, audio_path)
    dopo = extract_slide_anchors(words, total_slides, flow) if words else {}
    recuperate = sorted(s for s in dopo if s not in flow_anchors)
    if recuperate:
        log.info(
            "   [Gap] Ancore recuperate dalla ritrascrizione mirata: %s.",
            ", ".join(f"slide {s} a {dopo[s]:.1f}s" for s in recuperate),
        )
    return ZoneRecovery(
        words,
        {**flow_anchors, **{s: dopo[s] for s in recuperate}},
        seconds,
        recuperate,
        False,
        impronte,
    )


def _deferred_zone_recovery(
    words: list[Word],
    flow_anchors: dict[int, float],
    total_slides: int,
    total_duration: float,
    audio_path: Path,
    args: Any,
    flow: str,
    zones_tentate: Sequence[str] = (),
    *,
    vocabolario_nomi: dict[str, int] | None = None,
    correzioni_nomi: list[str] | None = None,
    glossario: Glossario | None = None,
) -> ZoneRecovery:
    """Il recupero delle zone cieche rifatto quando era stato differito.

    Il recupero si salta quando le zone coprono quasi tutto l'audio, perché lì
    la decodifica accurata dell'audio intero è già decisa ed è la stessa cosa
    pagata meglio. Se però il confronto SCARTA la decodifica accurata, quel
    rimedio differito diventa l'ultimo che resta prima del gate: senza rifarlo,
    una run che ha pagato — e buttato — la decodifica intera resterebbe con meno
    ancore di quante ne avrebbe avute senza pagarla.

    Qui il vincolo di quota è disattivato di proposito: la decisione è già stata
    presa, e queste zone sono l'unica cosa che è rimasta da provare.
    """
    log.info(
        "   [Gap] La decodifica accurata è stata scartata: recupero adesso le zone "
        "cieche che avevo differito."
    )
    return _recover_anchor_zones(
        words,
        flow_anchors,
        total_slides,
        total_duration,
        audio_path,
        args,
        flow,
        max_zone_share=None,
        zones_tentate=zones_tentate,
        vocabolario_nomi=vocabolario_nomi,
        correzioni_nomi=correzioni_nomi,
        glossario=glossario,
    )


def _recovery_attempts_note(recovered: list[int], accurate_beam_tried: bool) -> str:
    """Cosa è già stato tentato per riparare le ancore, in una riga.

    Il gate di copertura e l'avviso finale accusano l'audio ("poche slide
    annunciate, conviene rigenerare il podcast"): da quando il recupero delle
    zone cieche e la decodifica accurata arrivano PRIMA, quell'accusa deve dire
    anche cosa è stato provato. Altrimenti il consiglio è sbagliato due volte:
    la riparazione può semplicemente non essere bastata (e allora rigenerare
    l'audio è davvero l'unica strada), oppure non è stata applicabile.

    Vuota se non si è tentato niente: lì l'avviso resta quello di sempre.
    """
    if not recovered and not accurate_beam_tried:
        return ""
    tentativi: list[str] = []
    dettaglio = (
        ", ".join(f"slide {s}" for s in recovered) + " recuperate"
        if recovered
        else "nessuna ancora recuperata"
    )
    tentativi.append(f"ritrascrizione mirata delle zone cieche ({dettaglio})")
    if accurate_beam_tried:
        tentativi.append(f"decodifica accurata dell'audio intero (beam {DEFAULT_WHISPER_BEAM_ACCURATE})")
    return "\n   Già tentato prima di arrivare qui: " + " e ".join(tentativi) + ".\n"


# =====================================================================
# MAIN ORCHESTRATOR
# =====================================================================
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


# (Helper nomi-file in pipeline_inputs, re-esportati sopra con gli import.)


def _primo_avvio_senza_materiali(
    args: Any, *, manca_presentazione: bool, manca_audio: bool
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
    modelli_pronti = _prefetch_models(args)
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
    righe.append(f"     {BASE_DIR}")
    righe.append("   servono:")
    if manca_presentazione:
        righe.append("     - la presentazione:  presentazione.pptx  (o .pdf, o .ppt)")
    else:
        trovata = find_presentation_file(BASE_DIR)
        if trovata is not None:
            righe.append(f"   Presentazione trovata: {trovata.name}")
    if manca_audio:
        righe.append("     - l'audio del podcast: podcast.m4a (o .mp3 / .wav / .ogg / .flac)")
    else:
        trovato = find_audio_file(BASE_DIR)
        if trovato is not None:
            righe.append(f"   Audio trovato: {trovato.name}")
    # Cosa c'e' davvero nella cartella, nomi fra virgolette: uno spazio finale
    # o una doppia estensione ("presentazione.pptx.pptx") si vedono solo cosi'.
    visti, altri = _nomi_file_visti(BASE_DIR)
    if visti:
        righe.append("   Nella cartella vedo:")
        righe.extend(f'     - "{nome}"' for nome in visti)
        if altri:
            righe.append(f"     - ... e altri {altri} file")
    else:
        righe.append("   La cartella non contiene alcun file.")
    # Materiale finito un livello sopra o sotto (il classico ZIP con doppia
    # cartella): si segnala invece di far cercare a mano.
    vicini = _materiali_nei_sottocartelle(BASE_DIR)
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


def _apply_slide_offset(
    anchors: dict[int, float], offset: int, total_slides: int
) -> dict[int, float]:
    """Applica al deck l'offset forzato dall'utente (--slide-offset).

    Serve quando la numerazione parlata e' sfasata in modo sistematico ma
    l'euristica automatica non puo' deciderlo: basta UNA ancora rumorosa per
    rendere gli offset "misti" e far rinunciare alla regola dell'offset
    uniforme. Chi ha visto il video sa qual e' lo sfasamento vero, e questo
    lo applica in modo esatto invece di indovinarlo.

    La slide 1 non e' una transizione (il video parte da 0.0) e le pagine
    fuori dal deck non esistono: meglio un confine stimato dal contenuto che
    un vincolo su una pagina sbagliata.
    """
    if offset == 0:
        return dict(anchors)
    spostate: dict[int, float] = {}
    for s, tempo in anchors.items():
        target = s + offset
        if target <= 1 or target > total_slides:
            continue
        spostate[target] = tempo
    return spostate

def _short_title(text: str, limit: int = 58) -> str:
    """Titolo leggibile di una pagina: testo su una riga, accorciato a parola."""
    flat = " ".join(str(text or "").split())
    if not flat:
        return "senza testo"
    if len(flat) <= limit:
        return flat
    return flat[:limit].rsplit(" ", 1)[0] + "…"


def _offset_targets(
    anchors: dict[int, float],
    offset: int,
    slide_texts: Sequence[str],
    total_slides: int,
) -> list[tuple[int, float, int, str]]:
    """Dove finisce ogni annuncio con l'offset: (parlato, tempo, pagina, titolo).

    L'offset e' una correzione alla cieca: se e' sbagliato lo si scopre solo dal
    video finito (run del 01/11: +1 sembrava giusto e mise Socrate mentre si
    parlava del pendolo). Con pagina e titolo sotto ogni annuncio l'errore si
    legge nel log, senza guardare il video.
    """
    righe: list[tuple[int, float, int, str]] = []
    for s in sorted(anchors):
        target = s + offset
        # Stesso criterio di `_apply_slide_offset`: la pagina 1 non e' una
        # transizione e verrebbe scartata. Loggare "slide 2 -> pagina 1"
        # faceva credere che la correzione fosse stata applicata.
        if not 1 < target <= total_slides:
            continue
        titolo = ""
        if 1 <= target <= len(slide_texts):
            titolo = _short_title(slide_texts[target - 1])
        righe.append((s, float(anchors[s]), target, titolo))
    return righe


def _log_offset_targets(
    anchors: dict[int, float],
    offset: int,
    slide_texts: Sequence[str],
    total_slides: int,
) -> None:
    """Scrive nel log la destinazione di ogni annuncio spostato."""
    righe = _offset_targets(anchors, offset, slide_texts, total_slides)
    if not righe:
        return
    log.info("   [Ancore] Dove finiscono gli annunci con offset %+d:", offset)
    for parlato, tempo, pagina, titolo in righe:
        log.info(
            '      "slide %d" (%s) -> pagina %d: %s',
            parlato,
            _format_time(tempo),
            pagina,
            titolo or "(titolo non letto)",
        )


def _never_discussed_slides(
    slide_texts: Sequence[str],
    words_raw: Sequence[Word],
    window_seconds: float = 45.0,
    step_seconds: float = 15.0,
    min_tokens: int = 8,
    min_similarity: float = 0.20,
    max_ratio: float = 0.65,
) -> list[tuple[int, float]]:
    """Pagine che il parlato non sembra citare mai: (pagina, somiglianza max).

    Il confronto e' con finestre di TUTTO l'audio, non con il segmento della
    pagina: una pagina che nessuno discute non vince mai, pero' resta a schermo
    perche' un'ancora "slide N" le ha dato un tempo (run del 01/11: la pagina
    Socrate, mai nominata, mostrata mentre si parlava del pendolo e di
    Agostino). La soglia e' anche relativa alla mediana del deck: su
    presentazioni concise tutte le pagine stanno basse, e una soglia assoluta
    le segnalerebbe tutte.
    """
    pagine = [set(_slide_tokens(str(t))) for t in slide_texts]
    utili = [i for i, p in enumerate(pagine) if len(p) >= min_tokens]
    if not words_raw or len(utili) < 4:
        return []
    fine = max(float(w["start"]) for w in words_raw) + window_seconds
    # Le finestre sono contigue e sovrapposte: ogni parola cade in poche
    # finestre consecutive. Ogni parola viene tokenizzata UNA volta e messa
    # nelle finestre che la contengono: prima ogni finestra riscannava TUTTE
    # le parole (O(parole x finestre): 320k confronti su un podcast da 20
    # minuti). Stesso risultato, un ordine di grandezza in meno.
    starts: list[float] = []
    t = 0.0
    while t < fine:
        starts.append(t)
        t += step_seconds
    if not starts:
        return []
    finestre: list[set[str]] = [set() for _ in starts]
    for w in words_raw:
        ts = float(w["start"])
        tokens = [
            tok
            for tok in re.findall(r"[a-zà-ù]+", str(w["word"]).lower())
            if len(tok) >= 3 and tok not in STOPWORDS_ITA
        ]
        if not tokens:
            continue
        # Finestre con inizio in (ts - window, ts]: sono consecutive, e le
        # trovo con due ricerche binarie invece di scandire tutte le finestre.
        primo = bisect.bisect_right(starts, ts - window_seconds)
        ultimo = bisect.bisect_right(starts, ts)
        for k in range(primo, ultimo):
            finestre[k].update(tokens)
    punteggi = {
        i: max(_token_f1(pagine[i], w) for w in finestre) for i in utili
    }
    mediana = sorted(punteggi.values())[len(punteggi) // 2]
    soglia = min(min_similarity, max_ratio * mediana)
    return [(i + 1, round(v, 3)) for i, v in sorted(punteggi.items()) if v < soglia]


def _never_discussed_note(
    slide_texts: Sequence[str], words_raw: Sequence[Word], skip_slides: str | None
) -> list[tuple[int, float, str]]:
    """Pagine mai discusse con il titolo, saltando quelle gia' nascoste a video."""
    salta = {int(x) for x in str(skip_slides or "").split(",") if x.strip().isdigit()}
    fuori: list[tuple[int, float, str]] = []
    for pagina, sim in _never_discussed_slides(slide_texts, words_raw):
        if pagina in salta:
            continue
        titolo = ""
        if 1 <= pagina <= len(slide_texts):
            titolo = _short_title(slide_texts[pagina - 1])
        fuori.append((pagina, sim, titolo))
    return fuori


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


def _main_impl(argv: list | None = None) -> None:
    # VA prima di parse_args: se il parser esce con SystemExit(2) per un flag
    # sbagliato, il marker della run precedente resterebbe True e un abort
    # successivo ne conserverebbe i segmenti come se fossero della run nuova.
    _STATO_RUN.report_generato = False
    # Anteprime delle slide per il riepilogo: si azzerano a ogni run, come il
    # marcatore del report (una main() dopo l'altra nello stesso processo).
    _STATO_RUN.anteprime = {}
    # Una main() di blocco (--tutte-le-lezioni) esce senza toccare il
    # checkpoint della cartella radice: il flag serve al finally di main().
    _STATO_RUN.batch = False
    _STATO_RUN.lezione_base = None
    # Quando la run e' partita: serve a `--apri-report` per rifiutarsi di
    # aprire una pagina VECCHIA (di una run precedente) se questa non e'
    # riuscita a riscriverla.
    _STATO_RUN.avvio = time.time()
    # Stesso motivo per `--apri-report`: e' un thread-local che sopravvive fra
    # due main() nello stesso processo; un parse_args fallito non deve lasciare
    # il flag della run precedente ad aprire una pagina a caso.
    _STATO_RUN.apri_report = False
    args = parse_args(argv)
    _STATO_RUN.apri_report = bool(getattr(args, "apri_report", False))
    # Gli abort dei gate devono aggiornare la pagina leggibile accanto al
    # video: tenere il percorso nello stato di RUN evita di passarlo a una
    # dozzina di chiamate di `_abort`, e rispetta le run in thread diversi.
    _STATO_RUN.output_path = Path(args.output_video)
    # Uno stato di processo (ripresa da un parziale) non deve riversarsi in
    # una SECONDA main() nella stessa interpreter: il report direbbe
    # "trascrizione ripresa" anche se questa run e' partita da capo.
    azzera_ripresa()
    # Lo snapshot del report precedente (sync_report_precedente.json) si riarma
    # a ogni run: una seconda main() nello stesso processo deve confrontare la
    # sua run con quella appena finita, come farebbe un processo nuovo.
    resetta_snapshot_report()
    # Anche il DPI effettivo e' stato di modulo: senza azzerarlo, una seconda
    # main() che prende le slide dalla cache erediterebbe quello della prima.
    azzera_dpi_effettivo()
    # I contatori di embedding e segnale debole si azzerano all'INIZIO della
    # run: azzerarli prima della sincronizzazione butta via il costo della
    # verifica delle ancore, che pure embeddinga slide e finestre di parlato.
    reset_weak_signal_flag()
    reset_embed_cache()

    # Versione subito e senza effetti: deve funzionare anche su un PC rotto.
    # Il numero si calcola UNA volta: `git describe` e' un processo, e la run
    # lo chiedeva due volte (log iniziale e report).
    _versione = versione_programma()
    if args.version:
        print(_versione)
        return
    if getattr(args, "elenca_lezioni", False):
        from lezioni import formatta_elenco

        print(formatta_elenco(BASE_DIR))
        return
    # --- Tutte le lezioni in blocco: una run per cartella, poi la tabella ---
    # Ogni lezione gira in un processo figlio (come una run normale), quindi
    # cache, blocco e stato restano isolati; qui non si apre il report della
    # cartella radice, lo apre il figlio se --apri-report e' stato chiesto.
    if getattr(args, "tutte_le_lezioni", False):
        from lezioni_batch import esegui_tutte

        _STATO_RUN.batch = True
        _STATO_RUN.apri_report = False
        sys.exit(esegui_tutte(BASE_DIR, argv))
    # Il banner e' la prima cosa che l'utente vede: nome, cosa fa e con quale
    # versione. Un solo `log.info` multi-riga (come `print_timing`) perche' il
    # prefisso del logger non si ripeta su ogni riga del riquadro.
    modalita = "dry-run (nessun video)" if getattr(args, "dry_run", False) else "run completa"
    log.info(
        "\n"
        + ui.banner(
            "Sync Video",
            "slide → audio · sincronizzazione semantica offline",
            [f"versione {_versione}", f"modalita' {modalita}"],
        )
    )

    _prepara_cartella_lezione(args)

    # --- Solo il riepilogo: riscrive la pagina dal report, senza pipeline ---
    # Serve dopo aver cambiato una frase del riepilogo, o per recuperare la
    # pagina di una lezione gia' fatta: un secondo al posto di una trascrizione.
    if getattr(args, "solo_riepilogo", False):
        from riepilogo import rigenera

        sys.exit(rigenera(CACHE_DIR, Path(args.output_video)))

    # --- Solo gli accessori: SRT, capitoli e foglio anteprime dal report ---
    # Come --solo-riepilogo, ma per i file accanto al video: niente pipeline,
    # si riprendono parole e slide dalle cache e si riscrivono i tre accessori.
    if getattr(args, "solo_accessori", False):
        sys.exit(_rigenera_accessori(Path(args.output_video)))

    # --- Solo il riepilogo condivisibile: copia senza dati personali ---
    if getattr(args, "riepilogo_condivisibile", False):
        from riepilogo import rigenera

        sys.exit(rigenera(CACHE_DIR, Path(args.output_video), condiviso=True))

    # --- Solo il riepilogo macchina: riepilogo.json dal report, senza pipeline ---
    # Stessa sostanza della pagina, per chi automatizza (controllare molte
    # lezioni, estrarre un numero) senza dover leggere l'HTML.
    if getattr(args, "riepilogo_json", False):
        from riepilogo import rigenera_json

        sys.exit(rigenera_json(CACHE_DIR, Path(args.output_video)))

    # --- Annulla l'ultima correzione della timeline ---
    # Stesso file di --fix-slide e --review: ripristina il backup creato
    # prima dell'ultima scrittura, o rimuove il file se era stato creato
    # da zero. Comando di sola manutenzione: esce senza pipeline.
    if getattr(args, "annulla_fix", False):
        if getattr(args, "fix_slide", None):
            log.error(
                "\n❌ --annulla-fix non si combina con --fix-slide: "
                "prima annulla, poi scrivi la correzione nuova."
            )
            sys.exit(2)
        _op = _percorso_override(
            getattr(args, "timeline_override", "") or "", Path(args.output_video)
        )
        try:
            esito_annulla = annulla_file(_op)
        except (OSError, ValueError) as e:
            log.error("\n❌ Impossibile annullare %s: %s", _op, e)
            sys.exit(1)
        if esito_annulla == "niente":
            log.warning(
                "   Nessuna correzione da annullare: %s non esiste.", _op
            )
            sys.exit(1)
        if esito_annulla == "ripristinato":
            log.info("   Correzioni ripristinate allo stato precedente in %s.", _op)
        else:
            log.info("   Correzioni rimosse: %s non esiste piu'.", _op)
        sys.exit(0)

    # --- Misura cache e uscita (P1: policy sicura) ---
    # PRIMA di bootstrap/setup/update-check: e' un comando di ispezione che non
    # deve scaricare nulla né chiedere conferme di aggiornamento. Anche
    # --frozen-report e --review (piu' giu') restano fuori dal blocco run:
    # --review legge report/trascrizione/video, rigenera le anteprime in
    # .cache/review/ e aggiorna il report e il riepilogo con i collegamenti:
    # file DERIVATI e idempotenti, non rifa' la pipeline ne' tocca gli input.
    # --clean-cache, che CANCELLA, sta dopo il blocco.
    if args.cache_du:
        from cache_maintenance import (
            cache_disk_usage_completo,
            format_bytes,
            lezioni_cache_dirs,
            lezioni_disk_usage,
            spazio_recuperabile,
        )

        # Una scansione sola: peso per voce e download incompleti insieme.
        righe, incompleti = cache_disk_usage_completo(CACHE_DIR)
        totale = sum(peso for _, peso in righe)
        log.info("Peso della cache (%s): %s", CACHE_DIR, format_bytes(totale))
        for nome, peso in righe:
            log.info("   %-42s %10s", nome, format_bytes(peso))
        # I download incompleti stanno dentro le cartelle modello, che la
        # pulizia tiene: --cache-du deve mostrarli a parte, o non si capisce
        # perche' --clean-cache liberi spazio senza toccare i modelli.
        if incompleti:
            log.info(
                "   Download incompleti dei modelli: %s", format_bytes(incompleti)
            )
        # Le cache delle lezioni sono separate: senza questa riga `--cache-du`
        # diceva "cache leggera" mentre `lezioni/` occupava GB.
        lezioni = lezioni_disk_usage(BASE_DIR)
        if lezioni:
            totale_lezioni = sum(peso for _, peso in lezioni)
            log.info("Peso delle cache delle lezioni: %s", format_bytes(totale_lezioni))
            for nome, peso in lezioni:
                log.info("   %-42s %10s", f"lezioni/{nome}/.cache/", format_bytes(peso))
        # Quanto si libera con --clean-cache senza rifare lavoro: frame di
        # verifica e parziali vecchi. JSON orfani e modelli dipendono dai
        # materiali e da --include-models: la stima e' per difetto.
        recuperabili = spazio_recuperabile(CACHE_DIR)
        for _, cache_lezione in lezioni_cache_dirs(BASE_DIR):
            recuperabili += spazio_recuperabile(cache_lezione)
        if recuperabili:
            log.info(
                "Recuperabili con --clean-cache (frame e parziali vecchi): %s",
                format_bytes(recuperabili),
            )
        return

    # --- Indice delle lezioni e uscita ---
    # La pagina la scrivono la fine di --lezione e --tutte-le-lezioni; questo
    # comando la rigenera dopo che i file sono stati sistemati a mano, senza
    # rifare la pipeline.
    if getattr(args, "indice_lezioni", False):
        from lezioni import scrivi_indice

        pagina = scrivi_indice(BASE_DIR)
        if pagina is None:
            log.error(
                "   Non ho potuto scrivere lezioni/index.html: la cartella lezioni/ "
                "non c'e' o non e' scrivibile."
            )
            sys.exit(1)
        log.info("   Indice delle lezioni aggiornato: %s", pagina)
        sys.exit(0)

    # --- Pulizia dei backup video e uscita ---
    if getattr(args, "pulisci_backup", False):
        from video import pulisci_backup_video

        rimossi = pulisci_backup_video(BASE_DIR)
        log.info("Rimossi %d backup video (precedente).", len(rimossi))
        for percorso in rimossi:
            log.info("   %s", percorso)
        return

    # --- Diagnostica dei pacchetti fermi e uscita ---
    # Anche questo prima di bootstrap/setup/update-check, per lo stesso motivo: è un
    # referto. Legge la metadata installata e l'API di PyPI (nessun download, nessuna
    # installazione, nessuna domanda) e spiega perché certi pacchetti non si muovono.
    if args.frozen_report:
        run_frozen_report()
        return

    # --- Revisione di una run già fatta e uscita ---
    # Stesso criterio dei comandi sopra: nessun download, nessuna domanda,
    # nessuna pipeline da rifare. Legge report/trascrizione/video e SCRIVE le
    # anteprime dei dubbi in .cache/review/ (derive, sovrascritte a ogni run):
    # non sono input della pipeline, quindi il comando resta fuori dal blocco.
    if args.review:
        # Un errore ("nessun report") non puo' uscire 0: il verdetto stampato
        # dice che non c'e' niente da rivedere, e il codice deve dirlo anche.
        sys.exit(_review_boundary_doubts(Path(args.output_video)))

    # Le fasi che seguono (OCR, Whisper, embedding, video) usano i moduli
    # pesanti importati in cima: qui si verifica che le dipendenze ci siano,
    # con l'argv EFFETTIVO della run. I comandi qui sopra sono usciti prima,
    # senza toccare l'ambiente. La scansione in cima ha gia' coperto l'import:
    # il wrapper non la ripete.
    installa_dipendenze_se_mancano(argv or [])

    # --- Blocco: una run per volta sulla stessa cartella ---
    # Due run insieme si pestano a vicenda (le slide, la cache, i frame di
    # verifica): il risultato e' un video a meta' costruito con i pezzi
    # dell'altro, senza errori in console. Il blocco e' del sistema operativo,
    # quindi se la run muore il blocco muore con lei: nessun file da pulire a
    # mano.
    #
    # Se l'altra run e' ancora al lavoro, questa ASPETTA (un quarto d'ora):
    # di solito e' un rilancio mentre la prima finisce, non due run in
    # competizione.
    _blocco = BloccoRun(CACHE_DIR)
    # Tre esiti, non due. `NON_DISPONIBILE` (file di blocco non creabile:
    # cartella in sola lettura, ACL, disco pieno) NON e' una ragione per
    # fermarsi: prima questo caso era indistinguibile da "occupato" e faceva
    # aspettare un quarto d'ora per poi abortire, contro il commento di
    # blocco_run ("meglio una run che puo' pestarsi che una run che non
    # parte").
    _esito_blocco = _blocco.tenta(attesa_secondi=_BLOCCO_ATTESA_SECONDI)
    if _esito_blocco == OCCUPATO:
        # Questa run NON ha prodotto niente: invalidare report/timeline/pagina
        # distruggeva gli artefatti dell'ALTRA run, che sta ancora lavorando.
        _abort(
            "Un'altra run è già in corso su questa cartella (blocco "
            f"{_blocco.path}). Due run insieme si pestano le slide e le cache: "
            "aspetta che l'altra finisca e rilancia.",
            invalida_artefatti=False,
        )
    if _esito_blocco == NON_DISPONIBILE:
        log.warning(
            "   File di blocco non creabile (%s): proseguo senza blocco delle run concorrenti.",
            _blocco.path,
        )
    else:
        # Il wrapper `main()` rilascia SEMPRE questo blocco in un finally,
        # anche se un'eccezione viene trattenuta dal chiamante (il traceback
        # terrebbe vivo il frame e `__del__` non scatterebbe mai).
        _STATO_RUN.blocco = _blocco

    # --- Pulizia cache (OPERAZIONE DISTRUTTIVA) ---
    # Dopo il blocco run: `--clean-cache --include-models --yes` cancella
    # modelli, embedding e frame di verifica. Fuori dal blocco poteva girare
    # insieme a una pipeline attiva e cancellarle sotto i piedi. Restano prima
    # del blocco solo i comandi che non producono il video (--cache-du,
    # --frozen-report, --review con le sue anteprime derivate).
    if args.clean_cache:
        from cache_maintenance import (
            clean_cache,
            descrizione_pulizia_cache,
            lezioni_cache_dirs,
        )

        # --clean-cache: i modelli pesanti solo con --include-models + conferma.
        if args.include_models and not args.yes and sys.stdin.isatty():
            try:
                risposta = input(
                    "Rimuovere anche i modelli ML scaricati (GB di re-download)? [s/N] "
                ).strip().lower()
            except (EOFError, KeyboardInterrupt):
                risposta = ""
            if risposta not in ("s", "si", "sì", "y", "yes"):
                log.info("   Pulizia modelli annullata: rimuovo solo la cache sicura.")
                args.include_models = False
        # Le cache dei materiali PRESENTI non sono orfane: senza questo elenco
        # (che a run avviata si conosce solo dopo l'hash degli input) la
        # pulizia da sola cancellava trascrizione e slide di QUESTA coppia, e
        # la run successiva rifaceva OCR e Whisper da zero. Best-effort: se gli
        # input non si trovano, o non sono leggibili, si torna al comporta-
        # mento di prima (pulizia piena), perche' una pulizia parziale
        # silenziosa e' peggio di una pulizia intera dichiarata.
        motivo_pulizia = "la presentazione e il podcast"
        attive: set[str] = set()
        try:
            pdf_qui = args.pdf_path
            # Stessa ricerca della run vera: un deck con nome personalizzato
            # (lezione.pptx) o un doppio download deve conservare le sue cache,
            # non finire in "pulizia piena" perche' presentazione.pdf non c'e'.
            if not pdf_qui.exists():
                alternate = [
                    pdf_qui.with_suffix(ext) for ext in (".pptx", ".ppt", ".pdf")
                ]
                pdf_qui = next((p for p in alternate if p.exists()), pdf_qui)
            cartella_corrente = getattr(args, "lezione_dir", None) or BASE_DIR
            pdf_cartella, audio_cartella, motivo_cartella = _trova_input_cartella(
                cartella_corrente
            )
            if not pdf_qui.exists() and args.pdf == DEFAULT_PDF:
                if pdf_cartella is not None:
                    pdf_qui = pdf_cartella
                else:
                    pdf_qui = _presentazione_di_ripiego(cartella_corrente) or pdf_qui
            audio_qui: Path | None = Path(args.audio) if args.audio else None
            if audio_qui is None:
                audio_qui = audio_cartella
            elif not audio_qui.is_absolute():
                audio_qui = BASE_DIR / audio_qui
            if pdf_qui.exists() and audio_qui is not None and audio_qui.exists():
                attive = _chiavi_cache_attive(pdf_qui, audio_qui, args, CACHE_DIR)
            elif motivo_cartella:
                motivo_pulizia = motivo_cartella
        except (OSError, TypeError, ValueError, AttributeError, RuntimeError):
            # Nessun converter installato: `--clean-cache` non deve morire con
            # un traceback, torna alla pulizia piena come prima del batch 22.
            attive = set()
        if not attive:
            # Senza gli input non si sa quali cache siano di questa coppia: la
            # pulizia diventa TOTALE. Va detto prima, non scoperto dopo (la run
            # successiva rifa' OCR e Whisper: minuti).
            log.warning(
                "   Pulizia piena: in questa cartella non trovo %s, quindi non posso "
                "riconoscere le cache di questi materiali. Cancello tutte le cache "
                "di contenuto (modelli esclusi).",
                motivo_pulizia,
            )
        esito = clean_cache(
            CACHE_DIR,
            include_models=args.include_models,
            active_keys=attive,
            # Usare le costanti grezze ignorava `--semantic-cache-dir` e
            # `--openvino-model-dir`: la pulizia dichiarava GB recuperati
            # senza toccare i modelli configurati dall'utente.
            extra_model_dirs=[
                Path(args.semantic_cache_dir),
                Path(args.openvino_model_dir),
            ],
        )
        log.info("%s", descrizione_pulizia_cache(esito))
        if attive:
            log.info("   Cache dei materiali in questa cartella conservata (%d chiavi).", len(attive))
        # Anche le cache delle lezioni (lezioni/NOME/.cache): sono separate e
        # crescono a ogni --lezione. Orfani rimossi usando gli input di ogni
        # lezione; se mancano, si tengono tutte le sue cache di contenuto.
        for nome, cache_lezione in lezioni_cache_dirs(BASE_DIR):
            # Con --lezione la cache di QUESTA lezione e' gia' stata pulita
            # sopra: ripeterla stampava due volte la stessa riga.
            if cache_lezione.resolve() == Path(CACHE_DIR).resolve():
                continue
            # Anche gli orfani, ma con le chiavi vive ricavate dagli input
            # DELLA lezione: senza chiavi la pulizia cancellerebbe la sua
            # trascrizione e il suo OCR. Input non trovati -> si torna alla
            # pulizia senza orfani, come prima.
            chiavi_lezione, motivo_lezione = _chiavi_e_motivo_lezione(
                BASE_DIR / "lezioni" / nome, cache_lezione, args
            )
            if chiavi_lezione:
                esito_lezione = clean_cache(
                    cache_lezione, include_models=False, active_keys=chiavi_lezione
                )
            else:
                esito_lezione = clean_cache(
                    cache_lezione, include_models=False, clean_orphans=False
                )
                # Non e' un errore: senza gli input non si distinguono le voci
                # vive dagli orfani, quindi la cache di contenuto si tiene.
                log.info(
                    "   Lezione %s: non trovo %s, la sua cache di contenuto "
                    "resta intatta.",
                    nome,
                    motivo_lezione,
                )
            log.info(
                "   Lezione %s: %s", nome, descrizione_pulizia_cache(esito_lezione)
            )
        return

    # Bootstrap esplicito: verifica dipendenze prima di tutto
    # `ignora_spazio`: di default, se lo spazio non basta per i modelli il
    # bootstrap FERMA il download invece di avvisare e proseguire. Un download
    # interrotto a meta' lascia una cache corrotta e il PC a meta' sistemato.
    bootstrap(ignora_spazio=args.ignora_spazio, whisper_model=args.whisper_model)

    # Se l'utente ha scelto il device a mano, un eventuale fallimento di CUDA non
    # viene nascosto da un ripiego silenzioso su CPU. Va segnalato PRIMA che
    # machine_setup riscriva il device in modalita' auto: da quel momento non si
    # saprebbe piu' cosa aveva scelto l'utente. Stesso criterio di `_apply`.
    # `DEFAULT_WHISPER_DEVICE` viene da WHISPER_DEVICE (anche dal .env): usarlo
    # come termine di confronto faceva coincidere sempre i due valori, perche'
    # e' anche il default di argparse. Confronta con il ripiego reale ('cpu')
    # e considera esplicita la presenza della variabile d'ambiente: un
    # `WHISPER_DEVICE=cuda` nel .env deve far avvisare se CUDA non si puo' usare.
    args.whisper_device_explicit = (
        args.whisper_device != "cpu" or "WHISPER_DEVICE" in os.environ
    )

    # Stesso criterio di `whisper_device_explicit`: un `--openvino-device CPU`
    # (o `OPENVINO_DEVICE=CPU` nel .env) e' una scelta dell'utente e l'auto-setup
    # non deve riscriverla con la raccomandazione della macchina.
    args.openvino_device_explicit = (
        str(getattr(args, "openvino_device", "GPU")).upper() != "GPU"
        or "OPENVINO_DEVICE" in os.environ
    )

    # --- Rilevamento hardware automatico al primo avvio ---
    # Sceglie il motore migliore per il PC (NVIDIA->CUDA, iGPU Intel->OpenVINO,
    # altrimenti CPU) e installa/scarica ciò che serve. Idempotente.
    if not args.no_auto_setup:
        machine_setup(args, force=args.force_setup)
    # Anche con --no-auto-setup "auto" va risolto prima di calcolare la chiave
    # di riuso e di passare l'encoder a build_video.
    encoder_video_risolto = _risolvi_encoder_video(args)
    # Riempito da build_video con l'encoder EFFETTIVO (ultimo tentativo riuscito):
    # se l'accelerato fallisce e si ripiega su libx264, il riepilogo lo dice.
    encoder_video_effettivo: list[str] = [encoder_video_risolto]
    # True se build_video ha riusato il file: il tempo di encoding non e' stato
    # speso, e il riepilogo non deve stampare una riga "Encoding Video" falsa.
    video_riutilizzato: list[bool] = []

    # --- Controllo aggiornamenti pacchetti ---
    # Segnala gli aggiornamenti; di default chiede S/N per installare i
    # non-pinnati. --no-update = solo notifica.
    if not args.no_update_check:
        run_update_check(ask_to_update=not args.no_update)

    # I comandi che SCARICANO modelli non sono una pipeline: tenere il blocco
    # run per 15 minuti faceva aspettare (e poi abortire) una run vera avviata
    # mentre il download era in corso. Si rilascia il blocco per la durata del
    # download e lo si riprende dopo.
    blocco_download = getattr(_STATO_RUN, "blocco", None)
    if (args.prefetch_models or args.openvino_download) and blocco_download is not None:
        blocco_download.release()
    try:
        # --- Download di TUTTI i modelli (una tantum) e uscita ---
        if args.prefetch_models:
            # `_prefetch_models` ritorna False se anche un solo download e'
            # fallito: uscire 0 faceva credere che i modelli fossero pronti.
            if not _prefetch_models(args):
                sys.exit(1)
            return

        # --- Download modello OpenVINO (una tantum) e uscita ---
        if args.openvino_download:
            from transcription import download_openvino_model

            try:
                download_openvino_model(Path(args.openvino_model_dir))
            except RuntimeError as e:
                # Cartella indicata che non e' un modello (vedi
                # `transcription._motivo_non_cancellabile`): un messaggio e
                # un codice di uscita, non un traceback.
                log.error("\n❌ %s", e)
                sys.exit(1)
            log.info("   Modello OpenVINO pronto. Puoi ora lanciare la pipeline.")
            return
    finally:
        if blocco_download is not None:
            blocco_download.tenta(attesa_secondi=0)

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
            libero = find_presentation_file(BASE_DIR)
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
            converted_dir = CACHE_DIR / "ppt_pdf"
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
            audio_path = BASE_DIR / audio_path
        if not audio_path.exists():
            log.error(
                "\n[ERRORE CRITICO] Manca il file audio.\n"
                "   Cercato: qualsiasi file .mp3/.m4a/.wav/.aac/.ogg/.flac nella cartella\n"
                "   Oppure specifica con: --audio percorso/file.mp3\n"
                "   Esempio: python src/main.py --audio registrazione.m4a"
            )
            sys.exit(1)
    else:
        audio_path = find_audio_file(getattr(args, "lezione_dir", None) or BASE_DIR)

    # Primo avvio senza materiali: si arriva qui solo coi default per il lato
    # mancante (i percorsi espliciti sbagliati escono qui sopra con un errore
    # secco). Il messaggio dice QUALE manca e cosa c'e' nella cartella.
    if not pdf_path.exists() or not audio_path or not audio_path.exists():
        _primo_avvio_senza_materiali(
            args,
            manca_presentazione=not pdf_path.exists(),
            manca_audio=not audio_path or not audio_path.exists(),
        )
        return

    # --- Hash per cache ---
    pdf_hash = _file_hash(pdf_path)
    audio_hash = _file_hash(audio_path)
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
        None if args.no_cache else _trascrizione_equivalente(cache_key_transcript, _params_trascrizione)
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
    _startup_cleaned = _clean_orphan_cache(active_cache_keys)
    if _startup_cleaned:
        log.info("   🧹 Rimosse %d cache orfane di run precedenti (slide/trascrizione).", _startup_cleaned)

    # --- Timing ---
    t_total_start = time.time()
    t_ocr = t_transcribe = t_sync = t_video = 0.0
    # Secondi del confronto fra le due trascrizioni (misura, non decisione):
    # è lavoro semantico, quindi viene attribuito alla sincronizzazione, così la
    # tabella dei tempi continua a sommare al totale.
    beam_ab_seconds = 0.0

    # Strutture accumulate
    slide_files: list[str] | None = None
    slide_texts: list[str] | None = None
    transcript: str | None = None
    words_raw: list[Word] | None = None
    pipeline_progress.inizia_run(CACHE_DIR, modalita=modalita, totale=4)

    # --- Fase 1: Slide + OCR (con cache) ---
    t_phase_start = time.time()
    pipeline_progress.fase_iniziata(CACHE_DIR, "ocr", indice=1, totale=4)
    if not args.no_cache:
        cached = _load_cache(cache_key_slides)
        if (
            cached
            and "slide_files" in cached
            and "slide_texts" in cached
            and all(
                slide_png_valida(f) and slide_png_dpi_corrisponde(f, args.dpi)
                for f in cached["slide_files"]
            )
        ):
            # Cache valida: i file immagine esistono ancora
            slide_files = cached["slide_files"]
            slide_texts = cached["slide_texts"]
            # Il DPI effettivo resta in cache: con le slide gia' renderizzate
            # non si puo' ricalcolarlo, ma nell'artefatto serve.
            _dpi_dalla_cache = cached.get("dpi_effettivo")
            if isinstance(_dpi_dalla_cache, int):
                _set_dpi_effettivo(_dpi_dalla_cache)
            log.info("1. [CACHE] Slide OCR recuperate dalla cache (%d slide).", len(slide_files))

    if slide_files is None or slide_texts is None:
        # Pulizia slide vecchie prima di rigenerare (solo a cache miss o --no-cache)
        # Anche i sidecar `.dpi`: una cache vecchia lasciava un "300" accanto
        # a un PNG a 72 dpi, e il controllo successivo lo credeva valido.
        cleaned = _clean_directory(args.slides_dir, "slide_*.png*")
        if cleaned:
            log.info("   🧹 Pulite %d slide vecchie da %s.", cleaned, args.slides_dir.name)

        slide_files, slide_texts = extract_slides_text_ocr(
            pdf_path,
            args.slides_dir,
            lang=args.lang,
            dpi=args.dpi,
            workers=args.ocr_workers,
        )
        if not args.no_cache:
            _save_cache(
                cache_key_slides,
                {
                    "slide_files": slide_files,
                    "slide_texts": slide_texts,
                    # Il DPI effettivo del rendering: con le slide in cache non
                    # si puo' ricalcolarlo, e nell'artefatto serve sapere a
                    # che risoluzione sono state lette.
                    "dpi_effettivo": ultimo_dpi_effettivo(),
                },
            )

    total_slides = len(slide_files)
    if total_slides == 0:
        log.error("[ERRORE] Nessuna slide trovata nel PDF.")
        sys.exit(1)
    # Copia della lista COMPLETA 1..N: più avanti `slide_files` viene riallineata
    # alla sequenza reale dei segmenti (--skip-slides). La verifica
    # I file immagine riallineati (se --skip-slides) vengono usati sia per il
    # rendering sia, indicizzati per numero di slide, per la verifica frame.
    t_ocr = time.time() - t_phase_start
    pipeline_progress.fase_completata(CACHE_DIR, "ocr", t_ocr)

    # --- Durata audio ---
    # Basta l'header di ffmpeg: aprire MoviePy per una durata costava l'import
    # della libreria (0,76 s) piu' un `AudioFileClip`. Se ffmpeg non sa dirlo
    # (file strano, ffmpeg assente) si ripiega su MoviePy, che e' la strada di
    # sempre: li' un audio corrotto o con codec non supportato deve diventare un
    # _abort con il percorso, non un traceback grezzo. La clip, quando c'e',
    # viene chiusa subito (su Windows il file altrimenti resta bloccato).
    try:
        audio_clip: Any = None
        try:
            try:
                total_duration = durata_audio(audio_path)
            except (OSError, RuntimeError, TypeError, ValueError):
                audio_clip = apri_audio_clip(audio_path)
                total_duration = float(audio_clip.duration)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as e:
            _abort(f"Impossibile leggere l'audio '{audio_path}': {e}")
        finally:
            if audio_clip is not None:
                clip = audio_clip
                audio_clip = None  # prima di close(): se close solleva, il finally esterno non riprova
                with suppress(Exception):
                    clip.close()
        log.info("   Durata audio: %.1f secondi", total_duration)

        # --- Fase 2: Trascrizione (con cache) ---
        t_phase_start = time.time()
        pipeline_progress.fase_iniziata(CACHE_DIR, "trascrizione", indice=2, totale=4)
        # Glossario della lezione (--glossario o glossario.txt): nomi e
        # correzioni esplicite dell'utente, usati da TUTTE le correzioni nomi
        # della run (veloce, zone ritrascritte, beam accurato).
        _glossario = _carica_glossario(
            str(getattr(args, "glossario", "") or ""),
            accanto=Path(args.output_video).parent,
        )

        # Impronte delle zone cieche gia' ritrascritte: una zona con lo stesso
        # contenuto non viene ritrascritta di nuovo (costa ~25s e dà lo stesso
        # risultato). Vengono dalla cache della trascrizione ricucita.
        _zones_tentate: list[str] = []

        if not args.no_cache:
            # La versione con le zone ricucite è strettamente migliore della
            # grezza (stesse parole tranne le zone ritrascritte): se c'è, si
            # usa quella. Senza, ogni run ripagherebbe ffmpeg + Whisper sulle
            # stesse zone cieche.
            cached_gap = _load_cache(cache_key_transcript_gap)
            _from_gap_cache = bool(cached_gap and "transcript" in cached_gap)
            if cached_gap:
                _tentate = cached_gap.get("zones_tentate")
                if isinstance(_tentate, list):
                    _zones_tentate = [str(x) for x in _tentate]
            cached = cached_gap if _from_gap_cache else _load_cache(cache_key_transcript)
            if _from_gap_cache:
                chiave_parole_effettiva = cache_key_transcript_gap
            if cached is None and _chiave_trascrizione_equivalente:
                # Stessi parametri, nome diverso: la cache vale lo stesso (il
                # testo e' quello che conta, non il nome del file).
                cached = _load_cache(_chiave_trascrizione_equivalente)
                if cached:
                    # Il referto deve citare IL FILE letto: altrimenti --review
                    # cerca una chiave inesistente e ricade sulla trascrizione
                    # piu' recente, che puo' essere un altro beam.
                    chiave_parole_effettiva = _chiave_trascrizione_equivalente
                    log.info(
                        "2. [CACHE] Trascrizione recuperata dalla cache con un nome "
                        "diverso ma gli stessi parametri: nessuna decodifica."
                    )
            if cached and "transcript" in cached:
                transcript = cached["transcript"]
                # Fix A: recupera anche le parole raw dalla cache se presenti
                if "words_raw" in cached:
                    words_raw = cached["words_raw"]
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
        _avviso_materiale_poco_denso(len(slide_files), total_duration)

        if transcript is None:
            # Perché si rifà: senza questa riga un parametro cambiato (o un audio
            # riscaricato) costa minuti e non lascia traccia del motivo.
            if args.no_cache:
                log.info("2. [CACHE] --no-cache: decodifico la trascrizione.")
            else:
                log.info(
                    "2. [CACHE] Trascrizione da rifare: %s.",
                    _spiega_trascrizione_rifatta(cache_key_transcript, audio_hash),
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
                _save_cache(
                    cache_key_transcript,
                    {
                        "transcript": transcript,
                        "words_raw": words_raw,
                        "params": _transcript_params(audio_hash, args),
                    },
                )
            chiave_parole_effettiva = cache_key_transcript

        t_transcribe = time.time() - t_phase_start

        # --- Recupero parole raw (serve a detection flusso + deterministica) ---
        # Se words_raw non è in cache, prova a leggerlo dal transcript RAW
        # nella cache (nome derivato dall'audio: vedi transcription.raw_transcript_path).
        if not words_raw and not args.no_cache:
            raw_txt = raw_transcript_path(audio_path)
            if raw_txt.exists() and raw_txt.stat().st_mtime >= audio_path.stat().st_mtime:
                log.debug("   Leggo parole raw da %s", raw_txt.name)
                words_raw = _parse_transcript_raw(raw_txt)
            elif raw_txt.exists():
                log.warning(
                    "   [Avviso] Ignoro il transcript RAW obsoleto (più vecchio dell'audio): "
                    "appartiene a un podcast precedente, non lo uso come fallback."
                )

        # --- Correzione nomi propri (Whisper li storpi sistematicamente: "sigmond
        # freud", "thomas mur", "mark chiuse"...). I nomi corretti sono indizi
        # cruciali per il matching slide<->parlato del motore embedding. ---
        #
        # Oltre al dizionario noto, si usa il VOCABOLARIO DEL DECK: i nomi
        # propri che il deck contiene davvero (parole iniziali maiuscole che
        # ricorrono piu' volte). Cosi' la correzione vale per QUALSIASI deck,
        # non solo per quello per cui il dizionario e' stato scritto a mano.
        #
        # Le correzioni finiscono nell'artefatto della run: si puo' vedere
        # COSA e' stato corretto (e quindi da quanto il confronto fra parole e
        # slide si e' mosso).
        _correzioni_nomi: list[str] = []
        # Calcolato UNA volta e condiviso: la trascrizione veloce, le zone
        # ritrascritte e quella accurata devono ricevere lo STESSO trattamento.
        # Confrontare A/B due testi corretti in modo diverso faceva sembrare
        # migliore quello che aveva semplicemente avuto il vocabolario in piu'.
        _vocabolario_nomi = vocabolario_del_deck(slide_texts)
        if words_raw:
            words_raw = correct_transcript_names(
                words_raw, _vocabolario_nomi, _correzioni_nomi, glossario=_glossario
            )

        # Scelte fatte dalla run che finiscono in sync_report.json (es.
        # escalation per segnale debole, beam automatico): prima esistevano solo
        # nei log. Va inizializzata prima della scelta del beam, che la annota
        # qui dentro, e prima della costruzione del report, più avanti.
        sync_notes: dict[str, object] = {}
        if _correzioni_nomi:
            sync_notes["correzioni_nomi"] = list(_correzioni_nomi)
        # Il controllo sulla coda si fa PIU' avanti, dopo che la trascrizione
        # finale (beam accurato, zone ricucite) e' stata scelta: misurare il
        # primo greedy darebbe un falso allarme.
        # Il DPI effettivo del rendering: se il tetto sui pixel l'ha abbassato,
        # l'artefatto lo dice (l'opzione --dpi sembrava fare un'altra cosa).
        _dpi_effettivo = ultimo_dpi_effettivo()
        if _dpi_effettivo:
            sync_notes["dpi_effettivo"] = _dpi_effettivo
        # Provenienza delle durate garantite dal pavimento anti-flicker:
        # restano vuoti quando quel pavimento non è stato applicato, così
        # nessun ramo deve indovinare se il dato esiste.
        floor_note: dict[str, object] | None = None
        floor_guaranteed: dict[int, float] = {}
        floor_unguaranteed: dict[int, float] = {}
        # `floor_min` è letto DOPO la sincronizzazione (dalle anomalie di
        # durata), quindi va inizializzato qui: nei rami che non applicano
        # nessun pavimento non deve esistere, e lasciarlo non assegnato faceva
        # esplodere la run con UnboundLocalError. Il caso senza ancore con
        # MiniLM è esattamente quel ramo: il suo anti-flicker è interno al
        # motore e non lascia nessuna nota.
        floor_min: float = 0.0

        # --- Auto-detection flusso (dopo trascrizione, prima della sincronizzazione) ---
        flow, flow_assumed = _resolve_flow(args, transcript, words_raw)
        # La provenienza del flusso finisce nel report: un flusso ASSUNTO
        # significa ancore assenti e confini stimati dal contenuto, e senza
        # questo dato una timeline stimata sembra identica a una vincolata.
        if flow_assumed:
            sync_notes["flow"] = {"chosen": flow, "assumed": True}

        # --- Ancore deterministiche disponibili ---
        # Calcolate una volta: servono al recupero delle zone cieche, alla scelta
        # automatica del beam e ai gate sulle ancore.
        # Con --slide-offset le ancore vanno estratte nello spazio PARLATO:
        # se il relatore conta una pagina in piu' (offset negativo), l'ultimo
        # annuncio "slide 15" su un deck da 14 verrebbe scartato qui come
        # fuori portata e non si sarebbe potuto riportare a pagina 14.
        _offset_utente = int(getattr(args, "slide_offset", 0) or 0)
        _limite_parlato = max(2, total_slides - _offset_utente)
        flow_anchors: dict[int, float] = (
            extract_slide_anchors(words_raw, _limite_parlato, flow) if words_raw else {}
        )

        # Stato del recupero delle zone cieche e della decodifica accurata:
        # li leggono sia le decisioni qui sotto sia i messaggi all'utente, e
        # devono esistere in OGNI ramo. Per questo la soglia dichiarata si
        # legge qui e non dentro il recupero.
        # Unica fonte della soglia: i due punti che la leggevano avevano
        # default diversi (0.0 qui, 0.5 al gate), quindi un Namespace scritto
        # a mano poteva prendere due decisioni contraddittorie nella stessa
        # run. Il default e' quello della CLI (0.5).
        _min_cov = float(getattr(args, "min_anchor_coverage", 0.5) or 0.0)
        _gap_seconds = 0.0
        _gap_recovered: list[int] = []
        _gap_deferred = False
        _accurate_beam_tried = False

        # --- Recupero delle zone cieche, PRIMA di giudicare l'audio --------
        # Il beam veloce mangia intere frasi nelle zone difficili ("la c' la
        # c'..." invece di "Passiamo alla slide 3", run del 13/10): l'ancora non
        # è storpiata, è distrutta, e nessuna mappa di varianti può recuperarla.
        # Ma le zone si localizzano con le ancore che ci sono già, e la
        # ritrascrizione mirata costa solo quelle. Si tenta quindi PRIMA di dire
        # all'utente che il podcast è da rigenerare e prima di pagare la
        # decodifica accurata dell'audio INTERO: l'ordine è la sostanza, non un
        # dettaglio. Su un audio che annuncia tutte le slide, l'avviso "solo N su
        # M annunciate" e la soglia di copertura accusavano il podcast di un
        # danno fatto dal decoder, e la run si fermava prima di aver provato a
        # riparare il testo. Ora l'audio viene giudicato per quello che DICE.
        if words_raw:
            # Se la copertura è già insufficiente, la decodifica accurata
            # dell'audio intero arriva comunque (è la decisione immediatamente
            # successiva): ritrascrivere a pezzi quasi tutto l'audio sarebbe la
            # stessa cosa pagata due volte, senza il confronto fra le due
            # trascrizioni. In quel caso il recupero si limita alle zone davvero
            # mirate; con la copertura sufficiente, invece, nessuna decodifica
            # intera è in arrivo e le zone si ritrascrivono tutte.
            _zone_share = (
                DEFAULT_RECOVERY_MAX_ZONE_SHARE
                if _beam_auto_enabled(args)
                and _accurate_beam_worth_it(len(flow_anchors), total_slides, _min_cov)
                else None
            )
            _zones = _recover_anchor_zones(
                words_raw,
                flow_anchors,
                total_slides,
                total_duration,
                audio_path,
                args,
                flow,
                max_zone_share=_zone_share,
                zones_tentate=_zones_tentate,
                vocabolario_nomi=_vocabolario_nomi,
                correzioni_nomi=_correzioni_nomi,
                glossario=_glossario,
            )
            words_raw, flow_anchors = _zones.words, _zones.anchors
            _gap_seconds = _zones.seconds
            _gap_recovered = _zones.recovered
            _gap_deferred = _zones.skipped
            _zones_tentate = list(_zones.tried)
            t_transcribe += _gap_seconds

            # Le zone ritrascritte sono un costo vero (ffmpeg + Whisper, ~25s
            # l'una): se restassero solo in memoria, la run successiva
            # ripartirebbe dal testo veloce e le rifarebbe da capo. Chiave
            # derivata perché il testo grezzo serve ancora al confronto A/B.
            #
            # Si scrive anche quando NON e' stata recuperata nessuna ancora:
            # e' il caso che piu' costa, perche' la stessa zona viene
            # ritrascritta a ogni run per trovare, di nuovo, niente. Le
            # impronte delle zone tentate sono il ricordo di quei tentativi.
            if not args.no_cache and words_raw and (_gap_seconds > 0 or _zones.tried):
                _save_cache(
                    cache_key_transcript_gap,
                    {
                        "transcript": transcript,
                        "words_raw": words_raw,
                        "zones_tentate": list(_zones.tried),
                    },
                )
                chiave_parole_effettiva = cache_key_transcript_gap

        # --- Beam automatico: la decisione arriva DOPO il recupero -------------
        # Prima si poteva decidere solo sulla decodifica veloce, e la scelta era
        # binaria: se le ancore non vincolavano abbastanza, si pagava la
        # decodifica accurata di TUTTO l'audio — anche quando sarebbe bastato
        # ritrascrivere due zone. Adesso la domanda arriva dopo l'esito del
        # recupero, quindi ha un'informazione in più, e la risposta cambia di
        # conseguenza: se le zone cieche hanno riportato le ancore che mancavano,
        # l'audio è a posto e resta la decodifica veloce (col testo ricucito); se
        # la copertura resta insufficiente, allora è il contenuto a decidere
        # davvero e serve il testo migliore. Il caso che ha imposto l'ordine: un
        # audio che dichiara 7 transizioni su 9, due delle quali distrutte dal
        # decoder, pagava la decodifica intera per scoprire che le due ancore
        # mancanti erano a 6 secondi da quelle vicine.
        #
        # Il caso senza ancore resta com'era: lì le ancore non si cercano (restano
        # vuote), la copertura è zero e il testo è l'unico segnale, quindi la
        # decodifica accurata si fa sempre. Il costo si paga una volta per audio:
        # la cache è per chiave, quindi la run successiva ritrova entrambe.
        if (
            words_raw
            and _beam_auto_enabled(args)
            and _accurate_beam_worth_it(len(flow_anchors), total_slides, _min_cov)
        ):
            _accurate_beam_tried = True
            # Istantanea della decodifica veloce: serve al confronto misurabile e
            # a poter tornare indietro senza rifare nulla (è già in cache). È
            # presa QUI, cioè dopo il recupero: le parole ricucite sono il
            # termine di paragone giusto, e tornare indietro non deve buttare via
            # il lavoro delle zone.
            greedy_transcript = transcript
            greedy_words = list(words_raw or [])
            greedy_anchors = dict(flow_anchors)
            chiave_parole_greedy = chiave_parole_effettiva
            log.info(
                "\n   [Beam] La copertura delle ancore non basta a vincolare la timeline "
                "(%d su %d, %s; la soglia in vigore è %s): la decidono i contenuti, "
                "quindi rifaccio la trascrizione dell'audio intero col beam %d. "
                "Con le ancore complete basta la decodifica veloce.",
                len(flow_anchors),
                max(total_slides - 1, 0),
                (
                    f"{len(_gap_recovered)} recuperate dalla ritrascrizione mirata"
                    if _gap_recovered
                    else "nessuna recuperata dalla ritrascrizione mirata"
                ),
                f"{_beam_escalation_threshold(_min_cov):.0%}",
                DEFAULT_WHISPER_BEAM_ACCURATE,
            )
            accurate_transcript, accurate_words, beam_note = _transcribe_with_accurate_beam(
                audio_path, args, cache_key_transcript_accurate
            )
            t_transcribe += float(cast("float", beam_note.pop("accurate_seconds", 0.0)) or 0.0)
            if accurate_words:
                # Testo e parole si scambiano INSIEME: se le parole mancano,
                # tenere il testo accurato darebbe un report che descrive una
                # trascrizione diversa da quella su cui girano le ancore.
                transcript = accurate_transcript
                # Stesso vocabolario e stessa lista di correzioni della veloce:
                # cosi' il confronto A/B misura il beam, non un trattamento
                # diverso delle due trascrizioni.
                words_raw = correct_transcript_names(
                    accurate_words, _vocabolario_nomi, _correzioni_nomi, glossario=_glossario
                )
                chiave_parole_effettiva = cache_key_transcript_accurate
            # Le ancore vanno ricercate nel testo nuovo: una trascrizione più
            # accurata può riconoscere annunci che la decodifica veloce aveva
            # perso, e allora la timeline torna vincolata (gratis).
            rechecked = (
                extract_slide_anchors(words_raw, _limite_parlato, flow) if words_raw else {}
            )
            if rechecked and not flow_anchors:
                log.info(
                    "   [Beam] La trascrizione accurata ha trovato %d ancore che la "
                    "decodifica veloce aveva perso: la timeline torna vincolata.",
                    len(rechecked),
                )
            # Nessun fallback `or`: se l'accurata NON trova le ancore della
            # veloce, il confronto A/B deve vederlo (regola "perse ancore ->
            # torna alla veloce"). Tenere quelle greedy qui faceva dire che
            # la trascrizione scelta aveva ancore che in realta' non contiene.
            flow_anchors = rechecked
            beam_note["pinned_slides"] = len(flow_anchors)
            beam_note["total_slides"] = total_slides
            beam_note["chosen"] = "accurate"
            # Il report dice su cosa si è deciso: la copertura PRIMA della
            # decodifica accurata (dopo il recupero) e le ancore che il recupero
            # ha riportato. Senza, una run che ha pagato la decodifica intera
            # sembra identica a una che non ne aveva bisogno.
            beam_note["decided_after_recovery"] = True
            beam_note["recovered_slides"] = list(_gap_recovered)
            beam_note["recovery_seconds"] = round(_gap_seconds, 1)
            # Confronto misurabile fra le due trascrizioni. Richiede l'embedding
            # di entrambe (~25s l'una), quindi si fa solo qui, dove la seconda
            # trascrizione esiste già e il caso è quello in cui il testo decide
            # tutto; la misura viene messa in cache e riusata.
            # Trascrizioni IDENTICHE: niente da misurare. Il confronto A/B
            # costa ~18s (embedding di entrambe) e qui decreterebbe "pari"
            # per costruzione, perche' le ancore e i blocchi sono gli stessi.
            # E' il caso del backend OpenVINO, che con beam 1 e beam 5
            # restituisce lo stesso testo: pagarlo sarebbe lavoro sprecato
            # in ogni run. Nel report la voce dice perche' non c'e'.
            if greedy_words and words_raw and _same_words(greedy_words, words_raw):
                beam_note["ab"] = {
                    "skipped": "trascrizioni identiche: stesse parole, stessi tempi"
                }
                log.info(
                    "   [Beam] Le due decodifiche hanno prodotto le stesse parole: "
                    "confronto A/B saltato (nessuna differenza da misurare)."
                )
            elif greedy_words and words_raw:
                ab_note = _compare_transcript_alignment(
                    args,
                    slide_texts,
                    total_slides,
                    total_duration,
                    greedy_words,
                    words_raw,
                    cache_key_beam_ab,
                )
                beam_note["ab"] = ab_note
                if not ab_note.get("from_cache"):
                    beam_ab_seconds = float(cast(float, ab_note.get("seconds", 0.0)) or 0.0)
                # Le ancore sono riferimenti espliciti: contano più di ogni
                # somiglianza, in ENTRAMBE le direzioni. Trovate -> resta
                # l'accurata; PERSE -> si torna alla veloce, che le aveva.
                beam_note["greedy_anchors"] = len(greedy_anchors)
                beam_note["accurate_anchors"] = len(rechecked)
                use_accurate, reason = _use_accurate_transcript(
                    ab_note, len(rechecked), len(greedy_anchors)
                )
                beam_note["reason"] = reason
                if not use_accurate:
                    # La misura ha deciso: si torna alla trascrizione veloce
                    # (già in cache, nessuna trascrizione rifatta).
                    transcript = greedy_transcript
                    words_raw = greedy_words
                    flow_anchors = greedy_anchors
                    chiave_parole_effettiva = chiave_parole_greedy
                    beam_note["chosen"] = "greedy"
                    # Le ancore che vincolano la timeline sono di nuovo quelle
                    # della decodifica veloce: il report deve dirlo, o risulta
                    # che la timeline usata poggia su un'ancora sola.
                    beam_note["pinned_slides"] = len(flow_anchors)
                    # --- Rimedio differito -------------------------------------
                    # Il recupero delle zone cieche era stato saltato perché
                    # coprivano quasi tutto l'audio (decodifica intera in arrivo):
                    # ora che la decodifica accurata è stata scartata, quelle
                    # zone sono l'ULTIMO rimedio prima del gate. Senza questo, una
                    # run che ha pagato la decodifica intera e l'ha scartata
                    # resterebbe con meno ancore di quante ne avrebbe avute senza
                    # pagarla.
                    if _gap_deferred:
                        _zones = _deferred_zone_recovery(
                            words_raw,
                            flow_anchors,
                            total_slides,
                            total_duration,
                            audio_path,
                            args,
                            flow,
                            zones_tentate=_zones_tentate,
                            vocabolario_nomi=_vocabolario_nomi,
                            correzioni_nomi=_correzioni_nomi,
                            glossario=_glossario,
                        )
                        words_raw, flow_anchors = _zones.words, _zones.anchors
                        _gap_seconds += _zones.seconds
                        _gap_recovered = _zones.recovered
                        _gap_deferred = _zones.skipped
                        _zones_tentate = list(_zones.tried)
                        t_transcribe += _zones.seconds
                        beam_note["pinned_slides"] = len(flow_anchors)
                        beam_note["recovered_after_revert"] = list(_gap_recovered)
                        # Stessa ragione del recupero principale: senza cache
                        # queste zone si ritrascriverebbero a ogni run.
                        if not args.no_cache and words_raw and (
                            _zones.seconds > 0 or _zones.tried
                        ):
                            _save_cache(
                                cache_key_transcript_gap,
                                {
                                    "transcript": transcript,
                                    "words_raw": words_raw,
                                    "zones_tentate": list(_zones.tried),
                                },
                            )
                            chiave_parole_effettiva = cache_key_transcript_gap
                log.info(
                    "   [Beam] Uso la trascrizione %s: %s.",
                    "ACCURATA" if use_accurate else "VELOCE",
                    reason,
                )
                if use_accurate:
                    # Le zone cieche NON si ritrascrivono: su un testo decodificato
                    # per intero col beam accurato ritagliare una clip e
                    # ridecodificarla con lo stesso beam non aggiunge niente (le
                    # zone servono a riparare gli errori del beam VELOCE). Il
                    # report lo dichiara, perché è una scelta, non una dimenticanza.
                    beam_note["zones_after_accurate"] = (
                        "non rifatte: la decodifica accurata copre già l'audio intero"
                    )
            sync_notes["beam"] = beam_note


        # --- Ancore: avviso e gate, DOPO i rimedi ---------------------------
        # Il podcast viene giudicato per quello che DICE, non per quello che il
        # beam veloce è riuscito a scrivere: prima di questa riga hanno già girato
        # la ritrascrizione mirata delle zone cieche e, se la copertura restava
        # insufficiente, la decodifica accurata dell'audio intero. Prima
        # l'avviso e la soglia arrivavano per primi, e il caso reale che ha
        # imposto l'ordine è questo: un audio che annunciava tutte e 9 le
        # transizioni, due delle quali mangiate dal decoder, si sentiva dire
        # "solo 7 su 9 annunciate, conviene rigenerare l'audio" — cioè al
        # podcast veniva attribuito il danno del trascrittore, e con
        # --no-confirm (genera_video.bat) nessuno leggeva l'avviso. Con poche
        # ancore la timeline sarà stimata (motore embedding) e le slide
        # non annunciate avranno durate brevi o micro-segmenti: QUESTO resta
        # vero, e i due gate restano, ma scattano dopo i rimedi e lo dicono.
        if words_raw:
            early_anchors = flow_anchors
            early_missing = [s for s in range(2, total_slides + 1) if s not in early_anchors]
            # Gate opzionale (batch/CI): con --require-full-anchors un podcast che
            # non annuncia (tutte) le slide NON genera un video degradato (slide
            # stimate + micro-segmenti). Meglio fermarsi e rigenerare l'audio: il
            # prompt NotebookLM richiede l'annuncio di ogni slide.
            # Con una sola slide non esiste NESSUNA transizione da annunciare:
            # `not early_anchors` era True e faceva abortire un deck di una
            # pagina con --require-full-anchors, pur non mancando nulla.
            # Il gate va sulle transizioni attese, non sul dict grezzo.
            transizioni_attese = max(total_slides - 1, 0)
            if (
                args.require_full_anchors
                and transizioni_attese > 0
                and early_missing
            ):
                _abort(
                    "Ancore 'slide N' incomplete: "
                    + (
                        "nessuna ancora trovata nella trascrizione"
                        if not early_anchors
                        else f"{len(early_anchors)} su {transizioni_attese} annunciate "
                        f"(mancanti: {', '.join(str(s) for s in early_missing)})"
                    )
                    + ".\n"
                    + _recovery_attempts_note(_gap_recovered, _accurate_beam_tried)
                    + "   Con --require-full-anchors la sincronizzazione non parte: "
                    "le slide non annunciate verrebbero posizionate per contenuto, "
                    "con durate stimate e possibili micro-segmenti.\n"
                    "   Rigenera il podcast facendo annunciare OGNI slide "
                    '(\"passiamo alla slide N\" in cifre) e rilancia la pipeline; '
                    "oppure togli --require-full-anchors per procedere comunque."
                )
            # Soglia minima di copertura (default 50%, disattivabile con
            # --min-anchor-coverage 0): il caso del 06/10 (4 ancore su 13
            # transizioni) generava un video degradato in silenzio, perche'
            # genera_video.bat usa --no-confirm e la pausa interattiva qui
            # sotto veniva saltata. Il gate scatta PRIMA della sincronizzazione,
            # quando rigenerare l'audio costa ancora poco.
            #
            # La stessa soglia decide anche SE tentare: `_accurate_beam_worth_it`
            # (chiamata sopra) usa il massimo fra questa e il criterio
            # qualitativo, quindi sotto soglia la decodifica accurata viene
            # provata PRIMA di fermarsi. Fermarsi al primo tentativo, quando ne
            # restava uno tarato esattamente su questo caso, era il vero difetto.
            min_cov = _min_cov
            if flow_assumed:
                log.info(
                    "   [Ancore] Soglia di copertura non applicata: l'audio "
                    "non annuncia le slide (flusso assunto), quindi non ci "
                    "sono ancore da contare."
                )
            if _coverage_gate_fails(
                flow_assumed, len(early_anchors), total_slides, min_cov
            ):
                _abort(
                    "Copertura ancore insufficiente: "
                    f"{len(early_anchors)} su {max(total_slides - 1, 0)} transizioni "
                    f"annunciate (soglia {min_cov:.0%}, "
                    f"mancanti: {', '.join(str(s) for s in early_missing)}).\n"
                    + _recovery_attempts_note(_gap_recovered, _accurate_beam_tried)
                    + "   Sotto soglia la timeline sarebbe stimata per contenuto, "
                    "con durate inaffidabili e possibili micro-segmenti.\n"
                    "   Rigenera il podcast facendo annunciare OGNI slide "
                    '("passiamo alla slide N" in cifre) e rilancia la pipeline; '
                    "oppure abbassa la soglia con --min-anchor-coverage 0 "
                    "per procedere comunque."
                )
            # `early_missing` è calcolato sulle ancore DI ADESSO, dopo il recupero:
            # le due che il decoder aveva mangiato non compaiono fra le mancanti,
            # quindi sulla run del 14/10 questo avviso non scatta più (diceva
            # "solo 7 su 9" quando l'audio ne annunciava 9).
            if early_anchors and early_missing:
                log.warning(
                    "\n   [Avviso] Solo %d slide su %d annunciate esplicitamente "
                    "(mancanti: %s).%s\n"
                    "   Le slide non annunciate saranno posizionate per contenuto: "
                    "risultato stimato, con durate possibilmente brevi.\n"
                    "   Flusso slide -> podcast: il podcast doveva annunciare "
                    "tutte le slide; se le manca, conviene rigenerare l'audio "
                    "PRIMA di procedere.",
                    len(early_anchors),
                    total_slides - 1,
                    ", ".join(str(s) for s in early_missing),
                    _recovery_attempts_note(_gap_recovered, _accurate_beam_tried),
                )
                if sys.stdin.isatty() and not args.no_confirm:
                    try:
                        input(
                            "   Premi Invio per continuare con la sincronizzazione stimata, "
                            "oppure Ctrl+C per fermarti: "
                        )
                    except (EOFError, KeyboardInterrupt):
                        _abort("Interrotto dall'utente prima della sincronizzazione.")

        pipeline_progress.fase_completata(CACHE_DIR, "trascrizione", t_transcribe)

        # --- Fase 3: Sincronizzazione semantica (unico motore) ---
        t_phase_start = time.time()
        pipeline_progress.fase_iniziata(CACHE_DIR, "sincronizzazione", indice=3, totale=4)

        if not words_raw:
            _abort("Trascrizione non disponibile: impossibile sincronizzare.")

        # --- Ancore deterministiche "slide N" dalla trascrizione ---
        # Riferimenti espliciti ad alta precisione che vincolano l'allineamento
        # semantico. Sono già state calcolate sopra (`flow_anchors`) e ricalcolate
        # se la scelta automatica del beam ha rifatto la trascrizione: riusarle
        # evita una seconda scansione identica (e il suo log duplicato).
        slide_ids: list[int]
        semantic_anchors = flow_anchors
        # Scarta ancore fuori portata: un "slide 15" su 14 pagine, o un tempo oltre
        # la durata dell'audio, non e' un vincolo valido e romperebbe la
        # riconciliazione con un messaggio fuorviante.
        # PRIMA dell'offset le ancore sono in spazio PARLATO: con un offset
        # negativo il deck parlato ha PIU' pagine del PDF, e filtrare qui con
        # `total_slides` butterebbe l'ultimo annuncio ("slide 15" su 14 pagine)
        # che invece e' perfettamente valido e va riportato a pagina 14.
        _fuori_portata = [
            s for s, t in semantic_anchors.items()
            if s < 2 or s > _limite_parlato or t < 0.0 or t >= total_duration
        ]
        if _fuori_portata:
            log.warning("   [Ancore] Scartate ancore fuori portata: %s", _fuori_portata)
            semantic_anchors = {
                s: t for s, t in semantic_anchors.items() if s not in _fuori_portata
            }
        # Offset forzato dall'utente (--slide-offset): la numerazione parlata
        # e' sfasata di N pagine (tipico: copertina non contata, "slide 1" ->
        # 2). Si applica QUI, prima della verifica, e la sostituisce: chi ha
        # visto il video lo sa, l'euristica no, e sommare le due correzioni
        # sposterebbe di due.
        # Pagine che il parlato non cita in nessun punto del podcast (mai
        # annunciate, mai discusse): calcolate una volta sola, cosi' anche il
        # riepilogo del dry-run puo' proporre --skip-slides.
        _never_note = _never_discussed_note(
            slide_texts, words_raw, getattr(args, "skip_slides", None)
        )
        if _never_note:
            # Nel report: il riepilogo le mostra con il rimedio --skip-slides
            # invece di lasciarle solo nei log della console.
            sync_notes["pagine_mai_discusse"] = [
                {"slide": _pagina, "somiglianza": _sim, "titolo": _titolo}
                for _pagina, _sim, _titolo in _never_note
            ]
        for _np, _ns, _nt in _never_note:
            log.warning(
                '   [Slide] La pagina %d ("%s") non viene mai citata dal parlato '
                "(somiglianza %.2f): se il relatore l'ha saltata, --skip-slides %d "
                "la toglie dal video.",
                _np, _nt, _ns, _np,
            )
        _offset_utente = int(getattr(args, "slide_offset", 0) or 0)
        if _offset_utente:
            _prima_offset = len(semantic_anchors)
            # La mappa PRIMA dello spostamento: serve a dire nel log dove
            # finisce ogni annuncio, con il titolo della pagina d'arrivo.
            _prima_mappa = dict(semantic_anchors)
            semantic_anchors = _apply_slide_offset(
                semantic_anchors, _offset_utente, total_slides
            )
            log.info(
                "   [Ancore] Offset %+d forzato sui numeri parlati (%d -> %d): "
                "verifica automatica del mapping saltata.",
                _offset_utente, _prima_offset, len(semantic_anchors),
            )
            _log_offset_targets(_prima_mappa, _offset_utente, slide_texts, total_slides)
        # Riferimento parlato alla "slide 1": la slide 1 reale è sempre 0.0,
        # ma la numerazione dello speaker può essere sfasata (dice "slide 1"
        # mostrando la slide 2 del PDF). Viene passato alla verifica del
        # mapping (euristica deterministica), mai usato come ancora vincolante.
        slide_one_refs = extract_slide_one_references(words_raw, total_slides)
        if semantic_anchors:
            log.info(
                "3. [Ancore] %d ancore 'slide N' coerenti usate per vincolare l'allineamento semantico.",
                len(semantic_anchors),
            )
        else:
            log.info("3. Nessun riferimento 'slide N': sincronizzazione solo per contenuto.")
        # Numerazione stampata sulle slide vs posizione della pagina. Non
        # corregge nulla di proposito: la sincronizzazione e' gia' vincolata
        # alle ancore pronunciate, e l'etichetta stampata e' un difetto dei
        # materiali che l'utente deve sapere, non un errore da nascondere.
        if slide_texts:
            _avviso_numerazione = _check_numerazione_stampata(slide_texts)
            if _avviso_numerazione:
                log.warning("   %s", _avviso_numerazione)
        if slide_one_refs:
            log.info(
                "   [Ancore] Riferimento parlato alla 'slide 1' a %.1fs: "
                "passato alla verifica del mapping (numerazione sfasata).",
                next(iter(slide_one_refs.values())),
            )

        # --- Verifica mapping ancore: numero parlato -> slide reale del PDF ---
        # Il podcast potrebbe NON seguire le regole del prompt NotebookLM: la
        # numerazione parlata può essere sfasata rispetto al PDF (es. lo speaker
        # dice "quarta diapositiva" ma mostra la slide 5). L'euristica
        # deterministica (embeddings locali, offline) corregge subito gli offset
        # sistematici mantenendo i TEMPI esatti. Fallback: ancore originali.
        verify_anchors = {**semantic_anchors, **slide_one_refs}
        # Esito della verifica del mapping: `suspicious` (offset non
        # correggibile in modo affidabile) e `unconfirmed` (ancore che il
        # parlato non conferma). Finiscono nel report per l'ispezione.
        _anchor_report: dict[str, Any] = {}
        _mapping_corrected = False
        _mapping_checked = False
        # La correzione del mapping lavora in spazio "numero parlato -> pagina
        # PDF": il controllo incrociato annunci/confini (piu' giu') deve usare
        # lo STESSO offset, altrimenti segnala come contraddizioni tutte le
        # slide appena corrette (copertina non numerata: caso canonico).
        _offset_mapping = 0
        _mapping_non_uniform = False
        # Euristica DETERMINISTICA (embeddings locali, offline):
        # se la numerazione parlata è sistematicamente sfasata (es.
        # copertina esclusa: "slide 1" -> slide 2 del PDF) la corregge
        # senza rete.
        if len(verify_anchors) >= 2 and not _offset_utente:
            _mapping_checked = True
            verified = verify_anchor_mapping_embedding(
                slide_texts,
                words_raw,
                verify_anchors,
                total_slides,
                window_seconds=40.0,
                options=SemanticOptions(
                    model_name=args.semantic_model,
                    cache_dir=args.semantic_cache_dir,
                ),
                report=_anchor_report,
            )
            if verified is not None:
                # La slide 1 reale è sempre 0.0: un eventuale mapping a slide 1
                # (es. ripasso della prima slide a metà narrazione) non è un
                # confine di transizione e non deve vincolare la timeline.
                verified = {s: t for s, t in verified.items() if s != 1}
                log.info(
                    "   Mapping ancore corretto dall'euristica deterministica: %d ancore.",
                    len(verified),
                )
                semantic_anchors = verified
                _mapping_corrected = True
                # I tempi NON cambiano: si accoppia per tempo per capire di
                # quanto e' stato spostato il numero della slide. Se lo spostamento
                # non e' uniforme non esiste un offset singolo che lo descriva:
                # in quel caso il controllo incrociato verra' saltato.
                _per_tempo = {round(float(t), 3): s for s, t in verify_anchors.items()}
                _deltas = {
                    int(s) - _per_tempo[round(float(t), 3)]
                    for s, t in verified.items()
                    if round(float(t), 3) in _per_tempo
                }
                # Nessun delta ricavabile (tempi cambiati, ancore tutte
                # filtrate, collisioni sullo stesso timestamp arrotondato):
                # non indovinare uno spostamento, salta il controllo invece
                # di riportare il vecchio falso allarme.
                _mapping_non_uniform = len(_deltas) != 1
                _offset_mapping = next(iter(_deltas)) if len(_deltas) == 1 else 0

        # Ultima transizione detta con un numero più grande del deck ("slide 15"
        # su un PDF da 14): la menzione è fuori portata, quindi la verifica del
        # mapping non la vede. Il TEMPO però è la misura dello speaker, e senza
        # di esso l'ultima slide resta posizionata a tentativi.
        if _offset_utente:
            # In spazio parlato (prima dell'offset) il deck ha
            # total_slides - offset pagine: si riammette l'ultima transizione
            # lì, poi si riporta la chiave in spazio reale.
            _spoken_total = total_slides - _offset_utente
            if _spoken_total >= 2:
                _tail_spoken = out_of_range_tail_anchor(
                    words_raw, _spoken_total, _prima_mappa
                )
                _tail = {s + _offset_utente: t for s, t in _tail_spoken.items()}
            else:
                _tail = {}
        else:
            _tail = out_of_range_tail_anchor(words_raw, total_slides, semantic_anchors)
        if _tail:
            for _s, _t in _tail.items():
                log.info(
                    "   [Ancore] L'ultimo annuncio supera il numero di slide del "
                    "PDF: la transizione finale è riammessa sulla slide %d a %.1fs.",
                    _s,
                    _t,
                )
            semantic_anchors = {**semantic_anchors, **_tail}

        # Log diagnostico condiviso (stato finale ancore, post-verifica):
        # le slide senza ancora esplicita sono quelle che il motore
        # embedding allinea per contenuto.
        _missing_anchors = sorted(
            s for s in range(2, total_slides + 1) if s not in semantic_anchors
        )
        if _missing_anchors:
            log.info(
                "   [Ancore] Slide senza ancora esplicita dopo la verifica (%d): %s.",
                len(_missing_anchors),
                ", ".join(str(s) for s in _missing_anchors),
            )

        # Diagnosi delle ancore sull'artefatto: con quasi tutte le transizioni
        # inchiodate dai riferimenti parlati, la misura di qualità del motore
        # non distingue più "allineamento misurato" da "ancora sbagliata".
        # Copertura, ancore non confermate dal parlato e citazioni scartate
        # sono i tre dati che rendono la timeline ispezionabile a posteriori.
        sync_notes["anchors"] = {
            "anchored": len(semantic_anchors),
            "transitions": total_slides - 1,
            "unanchored_slides": _missing_anchors,
            "mapping_checked": _mapping_checked,
            "mapping_suspicious": bool(_anchor_report.get("suspicious", False)),
            "mapping_corrected": _mapping_corrected,
            # Offset imposto dall'utente: i numeri dell'artefatto NON
            # sono quelli parlati, e va detto sull'artefatto.
            "spoken_offset": _offset_utente,
            # Le ancore "non confermate" sono calcolate sul NUMERO PARLATO:
            # se il mapping è stato corretto, il disaccordo è spiegato e
            # rivolerlo come dubbio sarebbe un falso allarme su tutte le
            # ancore rimappate (è il caso normale del deck con una pagina in
            # meno). Restano sull'artefatto per l'ispezione, ma senza generare
            # un dubbio che l'utente non può agire.
            "unconfirmed": (
                []
                if _mapping_corrected
                else list(_anchor_report.get("unconfirmed") or [])
            ),
            # Near-miss: pagine che battono quella annunciata di meno del rumore
            # della stessa finestra. Non sono dubbi e non generano avvisi; come
            # `unconfirmed`, si azzerano quando il mapping è stato corretto:
            # i numeri sono quelli parlati, non quelli finali dell'artefatto.
            "weak_margin": (
                []
                if _mapping_corrected
                else list(_anchor_report.get("weak_margin") or [])
            ),
            # "uniforme" | "mista" | "": serve al messaggio finale, che
            # altrimenti non distingue "numerazione sfalsata" da "motore
            # incerto" e descrive come difetto una sincronizzazione regolare.
            "disaccordo": (
                "" if _mapping_corrected else str(_anchor_report.get("disaccordo") or "")
            ),
            "discarded_citations": discarded_citations(words_raw, total_slides, semantic_anchors),
        }

        # --- Sincronizzazione: solo motore embedding locale (offline) ---
        # Le ancore deterministiche sono vincoli ESATTI e inviolabili. Le
        # slide senza ancora esplicita vengono posizionate dove il loro
        # contenuto è discusso, dal motore embedding + raffinamento a
        # livello di parola (nessuna rete, nessun servizio esterno).
        #
        # I contatori e il flag di segnale debole sono già azzerati all'inizio
        # della run: qui non si toccano, altrimenti la verifica delle ancore
        # sparirebbe dalla tabella dei tempi.
        # Due main() nello stesso processo non devono ereditare le decisioni
        # sul raffinamento della run precedente.
        reset_refine_diagnostics()
        log.info("   Sincronizzazione semantica (embeddings offline)...")
        timeline: dict[int, float] | None = semantic_timeline_from_words(
            slide_texts,
            words_raw,
            total_slides,
            total_duration,
            options=SemanticOptions(
                model_name=args.semantic_model,
                cache_dir=args.semantic_cache_dir,
                window_seconds=args.semantic_window,
                min_slide_duration=args.semantic_min_duration,
                min_avg_z=args.semantic_min_z,
                temperature=args.semantic_temperature,
            ),
            anchors=semantic_anchors,
        )

        if timeline is None:
            _abort("Sincronizzazione semantica fallita: nessuna timeline generabile da slide + trascrizione.")

        # Segnale debole: l'audio potrebbe non seguire l'ordine delle
        # slide, quindi i confini stimati sono fragili. Non c'è un secondo
        # motore a cui passare: si avvisa e si resta sul locale (il
        # riepilogo finale lo segnala tra i dubbi).
        if weak_signal_seen():
            _missing = (total_slides - 1) - len(semantic_anchors)
            if _missing > 0:
                log.warning(
                    "\n   [Avviso] Motore embedding locale con segnale DEBOLE: "
                    "l'audio potrebbe non seguire l'ordine delle slide, quindi i "
                    "confini delle %d slide senza ancora sono stime fragili.",
                    _missing,
                )
                sync_notes["engine"] = "embedding_weak_signal"

        # Raffinamento dei SOLI confini senza ancora.
        # Il confine di una slide non annunciata cade su una frontiera di
        # blocco da `semantic_window` secondi, che puo' essere a meta' del
        # discorso: qui viene spostato al punto di parola in cui la
        # similarita' locale si inverte. Le ancore pronunciate restano ai
        # loro timestamp. Gira sempre (non solo in casi particolari):
        # misurato sul run del 04/10, senza questo passaggio la slide 12,
        # unica senza ancora, restava a 720s invece di 757.5s.
        if len(semantic_anchors) < total_slides - 1:
            log.info(
                "   Raffinamento a livello di parola dei confini senza ancora..."
            )
            timeline = refine_timeline_from_words(
                timeline,
                semantic_anchors,
                words_raw,
                slide_texts,
                total_duration,
                options=SemanticOptions(
                    model_name=args.semantic_model,
                    cache_dir=args.semantic_cache_dir,
                ),
            )

        # --- Anti-flicker: garanzia di durata minima per ogni slide ---
        # Una slide a video 1-4s è un lampo illeggibile (tipico delle slide
        # senza ancora posizionate a ridosso dell'ancora successiva). Qui le
        # slide troppo corte vengono allungate spostando SOLO i confini NON
        # ancorati: le ancore "slide N" pronunciate restano esatte al
        # decimo di secondo (principio del progetto). Soglia: max(8s,
        # 2x durata minima).
        min_slide_seconds = anti_flicker_floor(args.semantic_min_duration)
        timeline_before_floor = dict(timeline)
        timeline, _moved = enforce_min_durations(
            timeline,
            total_duration,
            min_slide_seconds,
            anchors=semantic_anchors,
        )
        floor_note = _floor_report(
            timeline_before_floor, timeline, total_duration, min_slide_seconds
        )
        sync_notes["anti_flicker"] = floor_note
        floor_guaranteed, floor_unguaranteed, floor_min = _floor_split(floor_note)
        # Slide senza tempo proprio nel podcast: il sintomo ispezionabile del
        # deck con piu' pagine delle sezioni realmente sviluppate. Va nel
        # report perche' spiega da solo le durate che altrimenti appaiono
        # come misurate dal parlato.
        starved_slides = _starved_slides(floor_note, floor_min)
        if starved_slides:
            sync_notes["starved_slides"] = {
                "slides": starved_slides,
                "natural_seconds": {
                    str(s): _floor_before(floor_note).get(s, 0.0)
                    for s in starved_slides
                },
                "floor_seconds": floor_min,
            }
        if _moved:
            log.info(
                "   Anti-flicker: %d confini non ancorati spostati per garantire "
                "almeno %.0fs per slide (%s).",
                len(_moved),
                min_slide_seconds,
                ", ".join(f"slide {s}: {old:.1f}->{new:.1f}s" for s, old, new in _moved),
            )
        if floor_guaranteed:
            # La durata di queste slide è una GARANZIA di leggibilità, non una
            # misura del parlato: dirlo, invece di far apparire "8s" come se
            # fosse un confine trovato.
            log.info(
                "   Anti-flicker: per %s il minimo di %.0fs ha DECISO la durata "
                "(garanzia di leggibilità, non misura del parlato: il tempo è "
                "stato preso alle slide vicine).",
                _slide_list_text(sorted(floor_guaranteed)),
                min_slide_seconds,
            )
        if floor_unguaranteed:
            log.warning(
                "\n   [Avviso] Slide sotto il minimo leggibile e non allungabili "
                "(nessun confine non ancorato da spostare): %s.\n"
                "   Il rimedio è un'ancora 'slide N' pronunciata alla transizione "
                "o più parlato su quella slide.",
                ", ".join(
                    f"slide {s} = {d:.0f}s" for s, d in sorted(floor_unguaranteed.items())
                ),
            )

        # --- Aggancio dei confini stimati a una pausa ---
        # Dopo il pavimento anti-flicker: e' lui che sposta i confini di quanto
        # serve alla leggibilita', e cosi' puo' lasciarli a meta' parola. Le
        # ancore pronunciate restano dove le ha misurate lo speaker.
        # Attivo di default: sul materiale di prova ha portato ogni confine
        # stimato su una pausa, spostandolo di 0.1-0.9s. --no-snap-pauses lo
        # spegne; il getattr lascia funzionare i Namespace dei test.
        _snap = bool(getattr(args, "snap_pauses", True))
        # L'elenco degli inizi di parola e' ordinato e costoso da ricostruire
        # (tutta la trascrizione). Calcolarlo UNA volta e passarlo alle tre
        # misure di leggibilita' e all'aggancio: prima si pagava 4 volte.
        _starts_parole = starts_parole(words_raw)
        if _snap and len(semantic_anchors) < total_slides - 1:
            # Misura di leggibilita' prima/dopo: e' il numero che dice se su
            # questo materiale l'aggancio ha servito a qualcosa.
            in_parola_prima = confini_dentro_parole(timeline, words_raw, _starts_parole)
            timeline, snapped = aggancia_confini(
                timeline,
                semantic_anchors,
                words_raw,
                min_secondi=min_slide_seconds,
                starts=_starts_parole,
                total_duration=total_duration,
            )
            if snapped:
                log.info(
                    "   Aggancio alle pause: %d confini spostati (%s).",
                    len(snapped),
                    ", ".join(
                        f"slide {s}: {a:.1f}->{b:.1f}s {k}" for s, a, b, k in snapped
                    ),
                )
                sync_notes["snap_pauses"] = [
                    {"slide": s, "before": round(a, 3), "after": round(b, 3), "kind": k}
                    for s, a, b, k in snapped
                ]
            in_parola_dopo = confini_dentro_parole(timeline, words_raw, _starts_parole)
            if in_parola_prima or in_parola_dopo:
                log.info(
                    "   Confini a meta' parola: %d prima, %d dopo.",
                    len(in_parola_prima),
                    len(in_parola_dopo),
                )
                sync_notes["readability"] = {
                    "mid_word_before": in_parola_prima,
                    "mid_word_after": in_parola_dopo,
                }
        else:
            # Spento (o niente da agganciare): se restano confini a meta'
            # parola vale la pena dirlo, perche' si sentono.
            a_meta = confini_dentro_parole(timeline, words_raw, _starts_parole)
            if a_meta:
                log.warning(
                    "   [Avviso] %d confini cadono a meta' parola%s.",
                    len(a_meta),
                    "" if _snap else " (aggancio spento: --snap-pauses li sposta)",
                )

        # --- Correzioni manuali della timeline (timeline_override.json) ---
        # Applicate DOPO il pavimento: e' l'utente che decide, e il pavimento
        # non deve poterle spostare di nuovo. Validazione stretta: un override
        # incoerente viene rifiutato, non aggiustato.
        _indicato = getattr(args, "timeline_override", "") or ""
        _op = _percorso_override(_indicato, Path(args.output_video))
        _fix = getattr(args, "fix_slide", None) or []
        if _fix:
            # La correzione da riga di comando e quella scritta a mano sono lo
            # stesso file, una non cancella l'altra. MA il file va scritto solo
            # DOPO la validazione: un override invalido salvato qui verrebbe
            # riletto a ogni avvio successivo, bloccando tutte le run future.
            try:
                fissaggi = fissaggi_da_voci(_fix)
            except ValueError as e:
                _abort(f"--fix-slide non valido: {e}")
            try:
                esistenti = leggi_override(_op) if _op.exists() else {}
                da_validare = dict(esistenti)
                da_validare.update(fissaggi)
                # Stessa validazione che si fa piu' giu' sul file letto: la
                # timeline passata e' una copia, applica_override non la tocca.
                applica_override(
                    timeline, da_validare, total_duration, min_slide_seconds
                )
            except ValueError as e:
                _abort(
                    f"--fix-slide non applicabile ({_op.name}): {e}. "
                    "Il file di override non e' stato modificato."
                )
            nel_file = aggiorna_file(_op, fissaggi)
            log.info(
                "   --fix-slide: %d correzioni scritte in %s (%d nel file).",
                len(fissaggi),
                _op.name,
                len(nel_file),
            )
            sync_notes["fix_slide"] = {
                "file": _op.name,
                "slides": sorted(fissaggi),
                "total": len(nel_file),
            }
        if _indicato and not _op.exists():
            # Un override ignorato in silenzio sembra applicato.
            log.warning(
                "   Override indicato ma non trovato: %s (nessuna correzione applicata).",
                _op,
            )
        if _op.exists():
            try:
                timeline, mosse_override = applica_override(
                    timeline,
                    leggi_override(_op),
                    total_duration,
                    min_slide_seconds,
                )
            except ValueError as e:
                _abort(f"Timeline override non valido ({_op.name}): {e}")
            if mosse_override:
                su_ancore = override_su_ancore(mosse_override, semantic_anchors)
                log.info(
                    "   Timeline override (%s): %d confini spostati a mano (%s).",
                    _op.name,
                    len(mosse_override),
                    ", ".join(
                        f"slide {s}: {a:.1f}->{b:.1f}s" for s, a, b in mosse_override
                    ),
                )
                if su_ancore:
                    # Permesso, ma non silenzioso: il video non seguira' piu'
                    # il timestamp che lo speaker ha annunciato.
                    log.warning(
                        "\n   [Avviso] Override su slide con un'ancora pronunciata "
                        "(%s): il video non seguira' quel timestamp.\n",
                        ", ".join(str(s) for s in su_ancore),
                    )
                sync_notes["timeline_override"] = {
                    "file": _op.name,
                    "moved": [
                        {"slide": s, "before": round(a, 3), "after": round(b, 3)}
                        for s, a, b in mosse_override
                    ],
                    "over_anchors": su_ancore,
                }

        t_sync = time.time() - t_phase_start
        pipeline_progress.fase_completata(CACHE_DIR, "sincronizzazione", t_sync + beam_ab_seconds)

        # --- Riconciliazione (precisione assoluta: interrompe se non valida) ---
        try:
            durations = reconcile_timeline(
                timeline,
                total_slides,
                total_duration,
            )
        except ValueError as e:
            _abort(f"{e} Sincronizzazione impossibile senza distribuzioni inventate.")
        slide_ids = list(range(1, total_slides + 1))

        # --- Persistenza timeline finale (per gli strumenti di verifica) ---
        # Senza questo file, analysis_sync.py riciclerebbe la timeline di una
        # run precedente, generando falsi mismatch. Viene sovrascritto a ogni
        # run con gli start/end validati.
        try:
            _save_final_timeline(timeline, total_duration)
        except OSError as e:
            # Il file vecchio è già stato rimosso da save_final_timeline: senza
            # timeline vera la verifica post-run si ferma invece di confrontare
            # il video con i confini di un'altra run.
            log.warning(
                "   Timeline finale non salvata in cache (%s): la verifica "
                "post-run non userà dati vecchi.",
                e,
            )

        # --- Avviso: slide quasi non coperte dalla narrazione ---
        thin = [slide_ids[i] for i, d in enumerate(durations) if d < 2 * args.semantic_min_duration]
        if thin:
            advice = _thin_slide_advice()
            log.warning(
                "\n   [Avviso] Slide con durata minima (%s): il loro contenuto "
                "sembra poco presente nella narrazione audio.\n"
                "   Per migliorare: %s.",
                ", ".join(f"slide {s}" for s in thin),
                advice,
            )

        # --- Avviso: durate slide molto squilibrate (possibile sync errato) ---
        # Prima di allarmare, verifica il CONTENUTO dei segmenti anomali
        # (parlato del segmento vs OCR delle slide): una durata lunga/corta
        # con parlato coerente è reale (il podcast si è soffermato), non un
        # errore di sincronizzazione. Solo i segmenti disallineati o incerti
        # meritano l'avviso.
        #
        # Le slide il cui tempo è stato GARANTITO dal pavimento anti-flicker
        # sono escluse a monte: la loro durata è una scelta di leggibilità, non
        # una misura, quindi non è un'anomalia da attribuire all'allineamento.
        # Finiscono in ``anti_flicker`` nel report, dichiarate per quello che
        # sono.
        #
        # Anche le slide fermi ESATTAMENTE al pavimento sono escluse, anche se il
        # pavimento non le ha allungate (nessuna `floor_guaranteed`): sono comunque
        # un tempo concesso, non una misura. Senza questo, la soglia "breve"
        # (0.25 * mediana) e il pavimento si toccano e la stessa durata veniva
        # segnalata o no a seconda di 0.05s (run del 25/09: 8.0s flaggata, 8.1s no).
        anomalous = [
            (pos, s, d)
            for pos, s, d in _find_anomalous_durations(
                durations, slide_ids, min_seconds=floor_min
            )
            if s not in floor_guaranteed
        ]
        # I token delle slide si calcolano UNA volta: li usano sia il controllo
        # dei segmenti anomali sia quello della prima sezione.
        _tokens_slide = [_slide_tokens(str(t)) for t in slide_texts]
        verdicts = (
            _validate_anomalous_segments(
                anomalous, slide_texts, words_raw, durations, all_slide_tokens=_tokens_slide
            )
            if anomalous
            else {}
        )
        # Misura di qualità del motore embedding (picco medio normalizzato +
        # cosine grezza) e verdetto di fiducia: nel report, così una run può
        # essere riesaminata a posteriori senza rifare l'embedding.
        quality = last_quality()
        if quality:
            sync_notes["quality"] = quality
            sync_notes["weak_signal"] = weak_signal_seen()
        # Diagnostica del raffinamento dei confini (una voce per confine: quanto
        # il candidato migliore batte quello attuale in unità di rumore locale,
        # e cosa è stato deciso). Va nell'artefatto perché è ciò che rende
        # riconoscibile a posteriori una stima debole, senza rifare la run.
        refine_note = refine_diagnostics()
        if refine_note:
            sync_notes["refine"] = refine_note
        # Il report dei segmenti va salvato SEMPRE, anche senza anomalie: è
        # l'artefatto che rende verificabile a posteriori cosa è stato mostrato,
        # con quale verdetto di contenuto e quale motore è stato scelto.
        # La chiave della trascrizione EFFETTIVAMENTE usata, per `--review`:
        # permette di rileggere le parole giuste invece di affidarsi al mtime.
        # Se l'escalation beam ha vinto (o le parole vengono dal recupero zone)
        # la chiave veloce punterebbe a un testo diverso da quello della timeline.
        # La lista e' condivisa con beam accurato e recupero zone: lo snapshot
        # preso subito dopo il greedy era incompleto (o conteneva correzioni
        # di una trascrizione poi scartata). Si riscrive con lo stato finale.
        # Le correzioni della trascrizione scartata dall'A/B non sono state
        # applicate alle parole usate: non devono comparire nel report.
        sync_notes.pop("correzioni_nomi", None)
        valide = _correzioni_effettive(_correzioni_nomi, words_raw or [])
        if valide:
            sync_notes["correzioni_nomi"] = valide
        sync_notes["transcript_cache_key"] = chiave_parole_effettiva
        # La coda non coperta si misura sulla trascrizione EFFETTIVA (dopo
        # escalation beam e recupero zone): il primo greedy puo' fermarsi prima
        # e non e' quello che ha costruito la timeline.
        _coda_senza_parole = _coda_audio_senza_parole(words_raw or [], total_duration)
        _tutte_ancorate = _all_transitions_anchored(
            cast("dict[str, object] | None", sync_notes.get("anchors"))
        )
        if _coda_senza_parole > 60.0:
            sync_notes["coda_senza_parole"] = round(_coda_senza_parole, 1)
            if _tutte_ancorate:
                # Coda di musica/intro: i confini sono tutti annunciati, quindi
                # verificabili dal parlato anche senza parole nella coda.
                log.info(
                    "   [Trascrizione] Ultimi %.0fs senza parlato, ma tutti i "
                    "confini sono annunciati: la coda non e' un problema.",
                    _coda_senza_parole,
                )
            else:
                log.warning(
                    "   [Trascrizione] Il testo si ferma %.0fs prima della fine "
                    "dell'audio: gli ultimi confini non possono essere verificati "
                    "col parlato.",
                    _coda_senza_parole,
                )
        # I tempi per fase nell'artefatto: con la cache e i tempi in un posto
        # solo si puo' capire PERCHE' una run e' stata lenta (e se la cache ha
        # funzionato) senza rileggere i log.
        # I file di partenza: il referto diventa leggibile anche fra sei mesi,
        # in una cartella che non ricordi.
        sync_notes["sorgenti"] = {"pdf": pdf_path.name, "audio": audio_path.name}
        # Se la trascrizione e' stata ripresa a meta' (run interrotta), lo dice
        # il riepilogo: il testo viene da due passate, non da una.
        _ripresa_da = ultima_ripresa()
        if _ripresa_da > 0:
            sync_notes["ripresa_da"] = round(_ripresa_da, 1)
        sync_notes["tempi"] = TempiPerFase(
            ocr=round(t_ocr, 1),
            trascrizione=round(t_transcribe, 1),
            # Stessa cifra del RIEPILOGO TEMPI e di timing_history.jsonl:
            # il confronto A/B del beam e' tempo di sincronizzazione anche li'.
            sincronizzazione=round(t_sync + beam_ab_seconds, 1),
        )
        sync_report = _build_sync_report(
            durations,
            slide_ids,
            total_duration,
            verdicts,
            notes=sync_notes,
            versione=_versione,
        )
        # L'audio puo' essere stato sostituito DURANTE la run: la timeline e'
        # stata costruita sul file letto all'inizio, e un video assemblato col
        # file nuovo descriverebbe un podcast diverso da quello che l'utente
        # ascoltera'. Interrompe anche --dry-run/--preview, che scrivono un
        # report. Il vecchio errore (26/11) era esattamente questo.
        _verifica_audio_invariato(sync_report, audio_path, audio_hash, Path(args.output_video))
        if _coda_senza_parole > 60.0 and args.strict_sync and not _tutte_ancorate:
            _abort_senza_video(
                sync_report,
                f"La trascrizione copre solo fino a {total_duration - _coda_senza_parole:.0f}s "
                f"di {total_duration:.0f}s di audio: mancano {_coda_senza_parole:.0f}s di "
                "parlato e gli ultimi confini non sono verificabili. Il video NON e' "
                "stato generato (--strict-sync attivo): rigenera il podcast o "
                "rimuovi --strict-sync per accettare la timeline stimata.",
                motivo="trascrizione_troncata",
                output_path=Path(args.output_video),
            )
        _save_sync_report(sync_report)
        # Le slide che l'utente ha chiesto di NON mostrare non possono reggere
        # un abort --strict-sync: il filtro qui sotto le sostituisce con la
        # precedente valida, e i verdetto calcolati su di loro non valgono piu'
        # per cio' che apparira' nel video.
        skip_set: set[int] = set()
        if args.skip_slides:
            skip_set = {
                int(x) for x in args.skip_slides.split(",") if x.strip().isdigit()
            }
            skip_set &= set(range(1, total_slides + 1))
        if anomalous:
            coherent = sorted(
                slide_ids[pos] for pos, v in verdicts.items() if v == "coerente" and pos < len(slide_ids)
            )
            misaligned = [
                (slide_ids[pos], d)
                for pos, s, d in anomalous
                if pos < len(slide_ids)
                and verdicts.get(pos) == "disallineata"
                and slide_ids[pos] not in skip_set
            ]
            uncertain = [
                (slide_ids[pos], d)
                for pos, s, d in anomalous
                if pos < len(slide_ids) and verdicts.get(pos) in (None, "incerto")
            ]
            if coherent:
                log.info(
                    "\n   [Verifica] Durate anomale ma contenuto COERENTE col "
                    "parlato (segmenti realmente lunghi/corti, non errori di "
                    "sync): %s.",
                    ", ".join(f"slide {s}" for s in coherent),
                )
            if misaligned:
                log.warning(
                    "\n   [Avviso] Durate slide molto squilibrate E parlato del "
                    "segmento più simile a un'altra slide (probabile allineamento "
                    "errato): %s.\n"
                    "   Verifica la timeline o rigenera la presentazione dal "
                    "podcast.",
                    ", ".join(f"slide {s} = {d:.0f}s" for s, d in misaligned),
                )
                # Il verdetto non deve restare un avviso ignorato: con
                # --strict-sync si interrompe PRIMA di generare un video con la
                # slide sbagliata (era il difetto della run dell'11/09: il
                # pipeline sapeva che la slide 3 era disallineata e produceva
                # comunque il video).
                if args.strict_sync:
                    detail = ", ".join(f"slide {s} ({d:.0f}s)" for s, d in misaligned)
                    _abort_senza_video(
                        sync_report,
                        f"Sincronizzazione sospetta: {detail} ha il parlato più "
                        "simile a un'altra slide (probabile allineamento errato). "
                        "Il video NON è stato generato (--strict-sync attivo): "
                        "rivedi la timeline, oppure rimuovi --strict-sync per "
                        "generarlo comunque. Dettagli in .cache/sync_report.json.",
                        motivo="allineamento_sospetto",
                        output_path=Path(args.output_video),
                    )
            if uncertain:
                log.warning(
                    "\n   [Avviso] Durate slide molto squilibrate rispetto alla "
                    "mediana (possibile sincronizzazione imprecisa): %s.\n"
                    "   Una slide che dura molto più o molto meno delle altre può "
                    "indicare un allineamento errato: verifica la timeline.",
                    ", ".join(f"slide {s} = {d:.0f}s" for s, d in uncertain),
                )

        # --- La PRIMA sezione non ha ancora: va verificata per conto suo ---
        # La slide 1 parte a 0.0s, quindi non è una transizione e nessuna
        # ancora la vincola; nessun altro controllo la guarda. Con ogni pagina
        # che ha una sezione (una sezione per pagina, con l'annuncio solo dalla
        # seconda in poi), l'attesa è definita: i primi secondi di audio devono
        # parlare di cosa c'è sulla pagina 1.
        if durations:
            _primo = _first_section_verdict(
                slide_ids, durations, slide_texts, words_raw, all_slide_tokens=_tokens_slide
            )
            if _primo == "coerente":
                log.info(
                    "\n   [Verifica] La prima sezione parla del contenuto della "
                    "slide 1: coerente.",
                )
            elif _primo == "disallineata":
                log.warning(
                    "\n   [Avviso] La prima sezione (%.0fs, slide %d) non parla "
                    "del contenuto della slide 1 ma di un'altra: il video apre "
                    "con la slide sbagliata.\n"
                    "   Tutte le altre sezioni possono essere corrette e il "
                    "video sembrare a posto: questo punto in particolare va "
                    "guardato a mano. Con --strict-sync il video non viene "
                    "generato.",
                    durations[0],
                    slide_ids[0],
                )
                if args.strict_sync and slide_ids[0] not in skip_set:
                    _abort_senza_video(
                        sync_report,
                        f"Sincronizzazione sospetta: la prima sezione ({durations[0]:.0f}s) "
                        f"parla di una slide diversa dalla 1 mostrata nel video. Il video "
                        "NON è stato generato (--strict-sync attivo): guarda i primi "
                        f"{durations[0]:.0f} secondi, oppure rimuovi --strict-sync.",
                        motivo="prima_sezione_disallineata",
                        output_path=Path(args.output_video),
                    )

        # --- Filtro slide da non mostrare (--skip-slides) ---
        # Le slide saltate dal podcast (mai annunciate né discusse) restano
        # nel PDF (le ancore 'slide N' del parlato non si spostano), ma nei
        # loro segmenti il video mostra la slide precedente valida: l'audio
        # resta sincronizzato e il video mostra solo le slide coperte.
        if args.skip_slides:
            token_slide = [x.strip() for x in args.skip_slides.split(",")]
            non_validi = [x for x in token_slide if not x.isdigit()]
            if non_validi:
                # Prima venivano ignorati in silenzio: `--skip-slides 4,abc,9`
                # applicava 4 e 9 senza dire niente, e chi aveva sbagliato a
                # scrivere il numero credeva di aver saltato anche quell'altro.
                log.warning(
                    "   [Skip] Token non validi ignorati in --skip-slides: %s "
                    "(attesi numeri di slide separati da virgole).",
                    ", ".join(repr(x) for x in non_validi),
                )
            # `skip_set` e' gia' stato calcolato prima dei gate strict-sync.
            if skip_set:
                replaced: dict[int, int] = {}
                posizioni_cambiate: set[int] = set()
                for i, s in enumerate(slide_ids):
                    if s not in skip_set:
                        continue
                    # Slide precedente valida (non saltata): l'ultima mostrata
                    # prima di questa. Se non esiste (slide 1 saltata), la
                    # successiva valida.
                    prev = next((j for j in range(s - 1, 0, -1) if j not in skip_set), None)
                    if prev is None:
                        prev = next(
                            (j for j in range(s + 1, total_slides + 1) if j not in skip_set),
                            s,
                        )
                    slide_ids[i] = prev
                    replaced[s] = prev
                    posizioni_cambiate.add(i)
                if replaced:
                    # Riallinea i file immagine alla nuova sequenza (slide_files
                    # è ancora la lista completa 1..N).
                    slide_files = [slide_files[s - 1] for s in slide_ids]
                    log.info(
                        "   [Skip] Slide non mostrate: %s (segmenti mostrano la slide precedente valida).",
                        ", ".join(f"{s}->{p}" for s, p in sorted(replaced.items())),
                    )
                if posizioni_cambiate:
                    # L'artefatto deve descrivere il video che verrà generato:
                    # qui la sequenza mostrata è cambiata, e un verdetto
                    # calcolato sulla slide saltata non vale più per la
                    # posizione che ora mostra la precedente.
                    for pos in posizioni_cambiate:
                        verdicts.pop(pos, None)
                    sync_report["segments"] = _build_sync_report(
                        durations, slide_ids, total_duration, verdicts
                    )["segments"]

        # Anteprime delle slide per la pagina: calcolate UNA volta (miniature
        # con tetto di peso), riusate da ogni scrittura del riepilogo di questa
        # run e salvate in cache per --solo-riepilogo. Con --no-cache la
        # cache non si tocca; senza --no-cache si riusano le miniature gia'
        # calcolate per le slide il cui file non e' cambiato (stessa firma
        # byte+mtime): un rilancio con le stesse slide non ricodifica nulla.
        # La lettura della cache e' best-effort: un file vecchio o di un'altra
        # forma ({"anteprime": ...} senza firme) si ignora e si ricalcola.
        _riusabili: dict[str, tuple[int, int, str]] = {}
        if not args.no_cache:
            _cache_mini = _load_cache("anteprime_slide")
            if isinstance(_cache_mini, dict):
                _mini_prev = _cache_mini.get("anteprime")
                _fonti_prev = _cache_mini.get("fonti")
                if isinstance(_mini_prev, dict) and isinstance(_fonti_prev, dict):
                    for _chiave, _firma in _fonti_prev.items():
                        _dato = _mini_prev.get(_chiave)
                        if (
                            isinstance(_dato, str)
                            and isinstance(_firma, list)
                            and len(_firma) == 2
                            and all(
                                isinstance(_v, int) and not isinstance(_v, bool)
                                for _v in _firma
                            )
                        ):
                            _riusabili[str(_chiave)] = (_firma[0], _firma[1], _dato)
        _anteprime = _anteprime_slide(slide_files, slide_ids, riusabili=_riusabili)
        _STATO_RUN.anteprime = _anteprime
        if _anteprime and not args.no_cache:
            _save_cache(
                "anteprime_slide",
                {"anteprime": _anteprime, "fonti": _firme_slide(slide_files, slide_ids)},
            )

        durations_prima_riparazione = list(durations)

        def _dubbi_annunci() -> list[dict[str, object]]:
            """Dubbi annuncio/confine sulle durate CURRENT di questa run.

            Va richiamato di nuovo dopo un'auto-riparazione: i `durations`
            cambiano e i dubbi calcolati prima descrivono il video VECCHIO.
            """
            if not words_raw or not isinstance(sync_notes.get("anchors"), dict):
                return []
            _declared: dict[int, float] = {}
            _tutte: dict[int, list[float]] = {}
            _cursor = 0.0
            for _sid, _dur in zip(slide_ids, durations, strict=True):
                # Con --skip-slides una slide puo' comparire piu' volte: si
                # confronta con l'ULTIMA occorrenza (quella dell'annuncio piu'
                # tardo), ma le occorrenze precedenti restano come alternative:
                # un annuncio coerente con una di esse non e' un dubbio.
                _n = int(_sid)
                _declared[_n] = _cursor
                _tutte.setdefault(_n, []).append(_cursor)
                _cursor += float(_dur)
            _alternative = {s: ts for s, ts in _tutte.items() if len(ts) > 1}
            # `--review` ricalcola i dubbi su report vecchi: senza l'offset
            # EFFETTIVO (utente + correzione automatica del mapping) non puo'
            # riprodurre il controllo fatto qui.
            if isinstance(sync_notes.get("anchors"), dict):
                cast("dict[str, object]", sync_notes["anchors"])["effective_offset"] = (
                    _offset_utente + _offset_mapping
                )
            # L'offset utente e' solo la correzione dichiarata a mano: quella
            # automatica del mapping va sommata, altrimenti ogni annuncio
            # corretto sembra contraddire il confine della pagina sbagliata.
            # Se la correzione non e' un offset unico, il confronto con un solo
            # numero sarebbe falso: meglio non segnalare nulla (e dirlo).
            if _mapping_non_uniform:
                log.debug(
                    "   [Mapping] Correzione non uniforme: salto il controllo "
                    "annunci/confini per evitare falsi dubbi."
                )
                return []
            return [
                {
                    "slide": s,
                    "mention": m,
                    "declared": d,
                    # Il relatore puo' aver detto "pagina": salvare la parola
                    # vera evita che --review citi "slide N" mai pronunciata.
                    "parola": _parola_annuncio(list(words_raw), m),
                }
                for s, m, d in announcements_off_timeline(
                    list(words_raw),
                    _declared,
                    total_slides,
                    slide_offset=_offset_utente + _offset_mapping,
                    starts_alternativi=_alternative,
                )
            ]

        # --- Anteprima timeline (--preview) ---
        if args.preview:
            log.info("\n" + "=" * 70)
            log.info(" [ANTEPRIMA TIMELINE]")
            log.info("=" * 70)
            for i, dur in enumerate(durations):
                start = sum(durations[:i])
                end = start + dur
                bar_len = 40
                filled = int(bar_len * dur / total_duration)
                bar = "█" * filled + "░" * (bar_len - filled)
                log.info("   Slide %2d: %6.1fs ─ %6.1fs (%6.1fs) %s", slide_ids[i], start, end, dur, bar)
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
                cast("dict[str, object]", sync_notes["anchors"])["mentions_off"] = _dubbi_annunci()
            # `--review` considera `mentions_off` salvato come autoritativo:
            # senza questo marchio farebbe estrarre i frame di T2 da un video
            # che invece segue la timeline vecchia T1.
            sync_report["anteprima"] = True
            _save_sync_report(sync_report)
            from riepilogo import scrivi_riepilogo

            # `--preview` e `--dry-run` sono mutualmente esclusivi, quindi
            # args.dry_run e' False: passarlo al riepilogo faceva scrivere
            # "Video: lezione.mp4" mentre il video NON viene generato, e la
            # data veniva presa dal mtime di un vecchio file. Si dichiara
            # esplicitamente "non creato".
            scrivi_riepilogo(
                sync_report,
                Path(args.output_video),
                data=time.strftime("%d/%m/%Y"),
                cache_dir=CACHE_DIR,
                dry_run=True,
                anteprime=_anteprime,
            )
            # Con zero dubbi si puliscono comunque le anteprime della run
            # precedente: il return non deve saltare la pulizia come fa la
            # strada normale.
            _write_boundary_previews(args.output_video, [], CACHE_DIR / "review")
            _avvisa_verifica_non_eseguita(args, "--preview")
            # La timeline appena calcolata non descrive nessun video: senza
            # questa rimozione analysis_sync la confronterebbe col video della
            # run precedente, segnalando mismatch inventati.
            _rimuovi_timeline_non_renderizzata()
            pipeline_progress.run_completata(CACHE_DIR)
            return

        # --- Controllo incrociato annunci / confini dichiarati ---
        # Il confronto va fatto sulla timeline FINALE (il pavimento anti-flicker e
        # il raffinamento possono aver spostato un confine dopo l'estrazione delle
        # ancore) e va fatto qui perché lo deve poter dichiarare il riepilogo, dry
        # run compreso. Run del 14/10: "Passiamo alla slide 10" a 16:56, il video
        # la mostrava da 17:38, e il riepilogo scriveva "nessuno" fra i dubbi.
        if isinstance(sync_notes.get("anchors"), dict):
            cast("dict[str, object]", sync_notes["anchors"])["mentions_off"] = _dubbi_annunci()

        # Il report in memoria è lo STESSO dict di sync_notes["anchors"], quindi
        # il controllo incrociato appena aggiunto a `mentions_off` deve finire
        # su disco anche nel percorso default (prima la seconda scrittura
        # avveniva solo con --verify-video, e con --dry-run non avveniva mai).
        if args.dry_run:
            # La timeline e' appena stata riscritta ma il video NON e'
            # stato generato: `--review` non deve estrarre frame da un video
            # vecchio seguendo questi tempi (stesso problema di --preview).
            sync_report["senza_video"] = True
            _save_sync_report(sync_report)

        # Riepilogo leggibile accanto al video: il referto JSON resta tecnico.
        from riepilogo import scrivi_riepilogo

        # La data NON puo' venire dall'mtime del video: su un rilancio il file
        # vecchio e' ancora li' quando si scrive il riepilogo, e la pagina
        # resterebbe con la data del giorno prima.
        scrivi_riepilogo(
            sync_report,
            Path(args.output_video),
            data=time.strftime("%d/%m/%Y"),
            cache_dir=CACHE_DIR,
            dry_run=args.dry_run,
            anteprime=_anteprime,
        )

        # --- Dry-run: fermati qui ---
        if args.dry_run:
            # Anche il dry-run pulisce le anteprime della run precedente:
            # altrimenti restano PNG di dubbi che il report dice non esistere.
            _write_boundary_previews(args.output_video, [], CACHE_DIR / "review")
            _avvisa_verifica_non_eseguita(args, "--dry-run")
            t_total = time.time() - t_total_start
            _print_timing(
                t_ocr,
                t_transcribe,
                t_sync + beam_ab_seconds,
                embed_seconds(),
                model_load_seconds(),
                0.0,
                t_total,
                # Il video NON e' stato generato: dire "h264_nvenc (GPU)"
                # qui faceva credere che l'encoding accelerato fosse avvenuto.
                video_encoder=None,
                video_presente=False,
                ocr_workers=getattr(args, "ocr_workers", None),
                whisper_batch=getattr(args, "whisper_batch", None),
                thread_overrides=bool(
                    getattr(args, "ocr_workers", None)
                    or os.environ.get("WHISPER_THREADS")
                    or os.environ.get("EMBED_THREADS")
                    or os.environ.get("VIDEO_THREADS")
                ),
            )
            _warn_sync_uncertainty(
                all_anchored=_all_transitions_anchored(
                    cast("dict[str, object] | None", sync_notes.get("anchors"))
                )
            )
            _log_plain_summary(
                durations,
                slide_ids,
                total_duration,
                verdicts=verdicts,
                quality=quality,
                floor_report=floor_note,
                anchors=cast("dict[str, object] | None", sync_notes.get("anchors")),
                refine=cast("Sequence[dict[str, object]]", sync_notes.get("refine") or ()),
                never_discussed=_never_note,
                coda_senza_parole=_coda_senza_parole,
                title="TIMELINE PRONTA — COSA CONTERRÀ IL VIDEO",
            )
            log.info("\n" + "=" * 70)
            log.info(" [DRY-RUN] Timeline generata con successo.")
            log.info(" Il video NON è stato creato (--dry-run attivo).")
            log.info("=" * 70)
            # Come per --preview: la timeline salvata in questa run non ha un
            # video che la corrisponda. analysis_sync deve fermarsi (exit 2)
            # invece di confrontarla col video vecchio.
            _rimuovi_timeline_non_renderizzata()
            pipeline_progress.run_completata(CACHE_DIR)
            return

        # --- Fase 4: Assemblaggio video ---
        t_phase_start = time.time()
        pipeline_progress.fase_iniziata(CACHE_DIR, "video", indice=4, totale=4)
        _verifica_audio_invariato(sync_report, audio_path, audio_hash, Path(args.output_video))
        _build_video_con_gestione(
            sync_report,
            slide_files,
            durations,
            audio_path,
            Path(args.output_video),
            engine=args.engine,
            encoder=encoder_video_risolto,
            transitions=args.transitions,
            reuse=not args.no_cache,
            encoder_out=encoder_video_effettivo,
            reused_out=video_riutilizzato,
            capitoli=_capitoli_dal_video(slide_ids, durations, slide_texts or []),
            sottotitoli=_sottotitoli_dal_video(words_raw or [], durations),
            lingua_sottotitoli=_lingua_sottotitoli(getattr(args, "lang", "ita")),
        )
        # Il controllo prima del build non copre i minuti di encoding: il
        # podcast puo' essere sostituito mentre ffmpeg lavora, e il video
        # verrebbe muxato con l'audio NUOvo su una timeline calcolata sul
        # vecchio (caso reale del 26/11).
        _verifica_audio_invariato(
            sync_report, audio_path, audio_hash, Path(args.output_video), video_generato=True
        )
        t_video = time.time() - t_phase_start
        t_verify = 0.0  # definito anche senza --verify-video

        # --- Verifica durata output (anti-troncamento) ---
        # Stessa sonda usata per l'audio (header ffmpeg): il contenitore MP4
        # dichiara la durata complessiva, che e' esattamente quella da
        # confrontare. Aprire un `VideoFileClip` voleva dire importare MoviePy
        # per leggere un numero.
        try:
            out_dur = durata_audio(Path(args.output_video))
            expected = total_duration + DEFAULT_VIDEO_BUFFER_SEC
            if abs(out_dur - expected) > 1.0:
                log.warning(
                    "   ⚠️ Durata video (%.1fs) diversa da audio+buffer (%.1fs): possibili troncamenti.",
                    out_dur,
                    expected,
                )
            else:
                log.info(
                    "   ✅ Verifica durata video OK: %.1fs (audio %.1fs + buffer %.1fs).",
                    out_dur,
                    total_duration,
                    DEFAULT_VIDEO_BUFFER_SEC,
                )
        except (OSError, ValueError, RuntimeError) as e:
            log.warning("   Impossibile verificare il video generato: %s", e)

        # --- Verifica frame vs slide (--verify-video, implicita con --strict-sync) ---
        # È l'unico controllo sull'ARTEFATTO: la timeline può essere internamente
        # coerente e il video comunque sbagliato (filtro slide, riallineamenti,
        # immagine non registrata). Ogni segmento viene confrontato con la slide
        # che la timeline dichiara, non con una stima.
        #
        # Se il controllo trova un confine sbagliato la pipeline PROVA a
        # ripararlo da sola (--no-auto-repair per disattivare) e rigenera il
        # video: un controllo che scopre il problema ma non fa nulla lascia
        # l'utente con un video sbagliato in mano.
        repairs: list[dict[str, object]] = []
        # La verifica frame NON e' encoding: prima non era cronometrata e, con
        # riparazione, il suo tempo finiva nella riga "Encoding Video" (insieme
        # al secondo build), facendo sembrare lento l'encoder.
        if args.verify_video:
            inizio_verifica = time.time()
            frame_check = _frame_check_video(
                args.output_video,
                slide_ids,
                durations,
                _slide_files_per_verifica(slide_ids, slide_files),
            )
            t_verify += time.time() - inizio_verifica
            mismatches = cast("list[dict[str, object]]", frame_check["mismatches"])
            if mismatches and args.auto_repair:
                inizio_riparazione = time.time()
                repaired = _repair_durations_from_frames(
                    durations,
                    slide_ids,
                    mismatches,
                    words_raw,
                    slide_texts,
                    SemanticOptions(
                        model_name=args.semantic_model,
                        cache_dir=args.semantic_cache_dir,
                        min_slide_duration=args.semantic_min_duration,
                    ),
                    # Ancore pronunciate: la riparazione non puo' spostare un
                    # confine misurato a voce dallo speaker.
                    anchors=flow_anchors,
                )
                t_verify += time.time() - inizio_riparazione
                if repaired is not None:
                    durations, repairs = repaired
                    # Salvarli PRIMA del secondo encoding: se questo fallisce,
                    # l'abort deve persistere anche le riparazioni decise.
                    sync_report["repairs"] = repairs
                    log.info(
                        "\n   [Riparazione] Rigenero il video con i confini corretti "
                        "(nuovi inizi: %s)...",
                        ", ".join(
                            f"slide {r['slide']} -> {float(cast('float', r['new_start'])):.1f}s"
                            for r in repairs
                        ),
                    )
                    # Il report deve descrivere il video NUOVO: la riparazione
                    # ha spostato i confini, e i segmenti salvati prima
                    # portavano le durate pre-riparazione (--review tagliava i
                    # frame proprio lì). I verdetti di contenuto vanno
                    # ricalcolati sulle finestre nuove, non ereditati.
                    if anomalous:
                        anomalous = [(pos, s, durations[pos]) for pos, s, _ in anomalous]
                        verdicts = _validate_anomalous_segments(
                            anomalous,
                            slide_texts,
                            words_raw,
                            durations,
                            all_slide_tokens=_tokens_slide,
                        )
                    sync_report["segments"] = _build_sync_report(
                        durations, slide_ids, total_duration, verdicts
                    )["segments"]
                    # Anche i dubbi annuncio/confine vanno ricalcolati: prima
                    # restavano quelli del video VECCHIO in report, riepilogo e
                    # anteprime, mentre la timeline usava gia' il nuovo confine.
                    # Il report si contraddiceva da solo.
                    if isinstance(sync_notes.get("anchors"), dict):
                        cast("dict[str, object]", sync_notes["anchors"])["mentions_off"] = (
                            _dubbi_annunci()
                        )
                    inizio_secondo_encoding = time.time()
                    _verifica_audio_invariato(
                        sync_report, audio_path, audio_hash, Path(args.output_video), video_generato=True
                    )
                    _build_video_con_gestione(
                        sync_report,
                        slide_files,
                        durations,
                        audio_path,
                        Path(args.output_video),
                        engine=args.engine,
                        encoder=encoder_video_risolto,
                        transitions=args.transitions,
                        encoder_out=encoder_video_effettivo,
                        reused_out=video_riutilizzato,
                        # Qui i confini sono cambiati: il video da riusare
                        # sarebbe un altro, ma il riuso lo esclude da se'
                        # (l'impronta cambia coi tempi).
                        reuse=not args.no_cache,
                        video_generato=True,
                        capitoli=_capitoli_dal_video(slide_ids, durations, slide_texts or []),
                        sottotitoli=_sottotitoli_dal_video(words_raw or [], durations),
                        lingua_sottotitoli=_lingua_sottotitoli(getattr(args, "lang", "ita")),
                    )
                    # Anche il SECONDO encoding puo' durare minuti: il controllo
                    # prima del build non copre la sostituzione del podcast
                    # mentre ffmpeg ricostruisce il video riparato.
                    _verifica_audio_invariato(
                        sync_report, audio_path, audio_hash, Path(args.output_video), video_generato=True
                    )
                    # SOMMA dei due encoding: con riparazione il secondo
                    # costrutto sostituiva il tempo del primo, e la tabella
                    # nonspiegava piu' il TOTALE.
                    t_video += time.time() - inizio_secondo_encoding
                    # I frame del video precedente li rimuove la verifica stessa
                    # (``video.frame_consistency_check`` svuota la cartella prima
                    # di scrivere): qui non serve un secondo punto di pulizia.
                    # L'artefatto di verifica (letto da analysis_sync.py) deve
                    # descrivere il video NUOVO, non la timeline pre-riparazione.
                    # Salvarlo PRIMA della seconda verifica e degli abort
                    # --strict-sync: con --skip-slides i numeri si ripetono e la
                    # mappa slide->start non basta, quindi si salva la SEQUENZA
                    # mostrata (eventuali duplicati inclusi).
                    _starts_riparati: list[float] = []
                    _cursore_riparato = 0.0
                    for _dur in durations:
                        _starts_riparati.append(_cursore_riparato)
                        _cursore_riparato += float(_dur)
                    try:
                        _save_final_timeline(
                            {},
                            total_duration,
                            sequence=list(zip(slide_ids, _starts_riparati, strict=True)),
                        )
                    except OSError as e:
                        log.warning("   Timeline riparata non salvata (%s).", e)
                    # Anche la SECONDA verifica (sul video rigenerato) va nel
                    # bucket: prima non era cronometrata e il tempo spariva.
                    inizio_seconda_verifica = time.time()
                    frame_check = _frame_check_video(
                        args.output_video,
                        slide_ids,
                        durations,
                        _slide_files_per_verifica(slide_ids, slide_files),
                    )
                    t_verify += time.time() - inizio_seconda_verifica
                    mismatches = cast("list[dict[str, object]]", frame_check["mismatches"])
            sync_report["frame_check"] = frame_check
            if repairs:
                sync_report["repairs"] = repairs
            # La riparazione guidata dai frame rifà il raffinamento dei confini
            # corretti, sostituendo la voce di quella slide: la diagnostica
            # salvata e mostrata deve descrivere l'ULTIMA decisione applicata,
            # non quella della timeline pre-riparazione.
            refine_refresh = refine_diagnostics()
            if refine_refresh:
                sync_notes["refine"] = refine_refresh
                sync_report["refine"] = refine_refresh
            _save_sync_report(sync_report)
            # Riscrivere il riepilogo PRIMA di un eventuale abort
            # --strict-sync: se la riparazione ha spostato i confini e la
            # verifica resta incompleta, il file deve comunque descrivere la
            # timeline del video appena rigenerato, non quella vecchia che
            # l'utente leggerebbe dopo l'errore.
            if repairs and durations != durations_prima_riparazione:
                # La data NON puo' venire dall'mtime del video: su un rilancio il
                # vecchio e' ancora li' quando si scrive il riepilogo.
                scrivi_riepilogo(
                    sync_report,
                    Path(args.output_video),
                    data=time.strftime("%d/%m/%Y"),
                    cache_dir=CACHE_DIR,
                    dry_run=args.dry_run,
                    anteprime=_anteprime,
                )
            if args.strict_sync and frame_check.get("incomplete"):
                _abort(
                    "Verifica frame incompleta: alcune slide non erano leggibili "
                    "e i loro segmenti non hanno potuto essere controllati. Il "
                    "video esiste ma NON e' certificato (--strict-sync attivo): "
                    "controlla .cache/sync_report.json e rigenera le slide "
                    "danneggiate.",
                    # Il video e' stato generato CON QUESTA timeline: cancellarla
                    # faceva uscire analysis_sync con "nessuna timeline" invece
                    # di lasciare diagnosticare il video sospetto. Motivo stabile
                    # per --review e riepilogo.
                    timeline_valida=True,
                    motivo="verifica_frame_incompleta",
                    senza_video=False,
                )
            if mismatches and args.strict_sync:
                _abort(
                    f"Verifica frame fallita: {len(mismatches)} segmenti mostrano "
                    "una slide diversa da quella prevista dalla timeline. Il video "
                    "È stato generato ma non è affidabile: controlla "
                    ".cache/sync_report.json e i frame in .cache/verify_frames/.",
                    timeline_valida=True,
                    motivo="verifica_frame_fallita",
                    senza_video=False,
                )

        if not getattr(args, "no_accessori", False):
            _scrivi_file_accessori(args.output_video, words_raw or [], slide_ids, durations, slide_texts or [])
            _scrivi_foglio_anteprime(args.output_video, slide_ids, durations, slide_files)
        pipeline_progress.fase_completata(CACHE_DIR, "video", t_video + t_verify)

        # --- Riepilogo finale ---
        t_total = time.time() - t_total_start
        _print_timing(
            t_ocr,
            t_transcribe,
            t_sync + beam_ab_seconds,
            embed_seconds(),
            model_load_seconds(),
            0.0 if video_riutilizzato and video_riutilizzato[-1] else t_video,
            t_total,
            video_encoder=None if video_riutilizzato and video_riutilizzato[-1] else (
                encoder_video_effettivo[-1] if encoder_video_effettivo else encoder_video_risolto
            ),
            # A prescindere dal riuso, a questo punto il output video esiste:
            # dire "dry-run" qui era falso in ogni rilancio senza modifiche.
            video_presente=True,
            t_verify=t_verify,
            ocr_workers=getattr(args, "ocr_workers", None),
            whisper_batch=getattr(args, "whisper_batch", None),
            thread_overrides=bool(
                getattr(args, "ocr_workers", None)
                or os.environ.get("WHISPER_THREADS")
                or os.environ.get("EMBED_THREADS")
                or os.environ.get("VIDEO_THREADS")
            ),
        )
        _warn_sync_uncertainty(
            cast("dict[str, object] | None", sync_report.get("frame_check")),
            len(durations),
            all_anchored=_all_transitions_anchored(
                cast("dict[str, object] | None", sync_notes.get("anchors"))
            ),
        )

        # Anteprima dei confini dubbi: il dubbio nomina DUE istanti e senza il
        # foglio di controllo la verifica a mano costa trovare quei due punti in
        # un video da 13 minuti. Si genera dal video FINALE, quindi qui, dopo
        # l'eventuale riparazione e il controllo frame.
        _review_items = cast(
            "list[dict[str, object]]",
            cast("dict[str, object]", sync_notes.get("anchors") or {}).get("mentions_off")
            or [],
        )
        if _review_items:
            _write_boundary_previews(
                args.output_video, _review_items, CACHE_DIR / "review"
            )
            # _write_boundary_previews aggiunge la chiave "preview" agli stessi
            # dict che sono nel report: riscrivere report e riepilogo e'
            # obbligatorio, altrimenti --review e la pagina leggibile non
            # vedrebbero le anteprime appena create.
            _save_sync_report(sync_report)
            # La data NON puo' venire dall'mtime del video: su un rilancio il
            # vecchio e' ancora li' quando si scrive il riepilogo.
            scrivi_riepilogo(
                sync_report,
                Path(args.output_video),
                data=time.strftime("%d/%m/%Y"),
                cache_dir=CACHE_DIR,
                dry_run=args.dry_run,
                anteprime=_anteprime,
            )
        else:
            # Nessun dubbio: le anteprime della run precedente non hanno piu'
            # senso e il report non le cita. Senza questa chiamata restavano
            # sul disco per sempre (lo stesso accumulo che il batch 19 aveva
            # coperto solo nel caso "dubbi piu' numerosi").
            _write_boundary_previews(args.output_video, [], CACHE_DIR / "review")

        # Il report in memoria e' stato ricostruito piu' volte (skip-slides,
        # dubbi, offset effettivo, riparazioni). Senza questa scrittura
        # incondizionata, nei run normali senza dubbi quello su disco restava
        # quello del deck intero scritto a inizio pipeline: il riepilogo
        # parlava della sequenza mostrata, il JSON no.
        _save_sync_report(sync_report)
        # La timeline su disco deve descrivere la sequenza MOSTRATA, non il
        # deck iniziale: --skip-slides e le riparazioni frame cambiano sia i
        # tempi sia il numero di slide visualizzato.
        _starts_finali: list[float] = []
        _cursore = 0.0
        for _dur in durations:
            _starts_finali.append(_cursore)
            _cursore += float(_dur)
        try:
            _save_final_timeline(
                {},
                total_duration,
                sequence=list(zip(slide_ids, _starts_finali, strict=True)),
            )
        except OSError as e:
            log.warning("   Timeline finale non aggiornata (%s).", e)

        # Pulizia cache orfana
        cleaned = _clean_orphan_cache(active_cache_keys)
        if cleaned:
            log.info("🧹 Puliti %d file cache orfani.", cleaned)

        # Riepilogo in parole semplici: è l'ULTIMA cosa che l'utente legge,
        # così le informazioni pratiche (cosa c'è nel video, cosa dubitare) non
        # vanno cercate dentro i log tecnici.
        _log_plain_summary(
            durations,
            slide_ids,
            total_duration,
            verdicts=verdicts,
            frame_check=cast(
                "dict[str, object] | None", sync_report.get("frame_check")
            ),
            quality=quality,
            repairs=repairs,
            floor_report=floor_note,
            anchors=cast("dict[str, object] | None", sync_notes.get("anchors")),
            refine=cast("Sequence[dict[str, object]]", sync_notes.get("refine") or ()),
            never_discussed=_never_note,
            coda_senza_parole=_coda_senza_parole,
        )
        pipeline_progress.run_completata(CACHE_DIR)

    finally:
        # Cleanup garantito dell'audio_clip. `close()` puo' sollevare su una
        # clip corrotta: un errore qui non deve mascherare l'eccezione della
        # run ne' saltare la potatura della cache qui sotto.
        if audio_clip is not None:
            clip = audio_clip
            audio_clip = None
            with suppress(Exception):
                clip.close()
                log.debug("   audio_clip cleanup eseguito.")
        # Potatura esplicita a fine run. La soglia di 20 scritture dentro
        # `_salva_cache_voce` non scatta quasi mai (una run ancorata scrive ~3
        # voci, una senza ancore ~18), quindi senza questa chiamata i tetti di
        # 300 MB / 30 giorni resterebbero codice morto e la cache crescerebbe
        # a ogni run. Best-effort: e' manutenzione, non risultato della run.
        with suppress(Exception):
            potatura_cache_embedding(cache_dir=CACHE_DIR)


def _apri_pagina() -> None:
    """Apre `riepilogo.html` nel browser (`--apri-report`), se c'e'.

    `as_uri()` e non il percorso: un path con spazi o `&` passato a
    `webbrowser.open` finisce talvolta interpretato dalla shell. Un errore qui
    non deve MAI cambiare l'esito della run: e' una cortesia, non un passo.
    """
    output = getattr(_STATO_RUN, "output_path", None)
    if output is None:
        return
    pagina = Path(output).parent / "riepilogo.html"
    if not pagina.is_file():
        return
    # La pagina deve essere di QUESTA run. Se `scrivi_riepilogo` e' fallito (o
    # la run e' morta prima di scriverla) il file sul disco e' quello della run
    # precedente: aprirlo farebbe credere che racconti la run appena finita.
    # Un secondo di tolleranza copre l'arrotondamento del filesystem.
    avvio = float(getattr(_STATO_RUN, "avvio", 0.0) or 0.0)
    if avvio:
        try:
            if pagina.stat().st_mtime < avvio - 1.0:
                log.debug("   Pagina non aperta: e' della run precedente (%s).", pagina)
                return
        except OSError:
            return
    try:
        webbrowser.open(pagina.as_uri())
    except Exception as e:  # noqa: BLE001 - cortesia: non sporca l'esito
        log.debug("   Pagina non aperta: %s", e)


def main(argv: list | None = None) -> None:
    """Wrapper con rilascio garantito del blocco run.

    La pipeline vera e' `_main_impl`: se solleva e il chiamante conserva
    l'eccezione, il traceback terrebbe vivo il frame e `__del__` del blocco
    non scatterebbe mai. Qui il rilascio e' in un `finally`, indipendente
    dalla vita del traceback. Nello stesso `finally` si apre la pagina se
    `--apri-report` e' stato chiesto: e' l'UNICO punto di uscita, quindi vale
    anche per gli abort (la pagina la scrive anche `_abort`).
    """
    _STATO_RUN.blocco = None
    try:
        _main_impl(argv)
    finally:
        if not getattr(_STATO_RUN, "batch", False):
            pipeline_progress.run_interrotta(CACHE_DIR, "run terminata prima del completamento")
        blocco = getattr(_STATO_RUN, "blocco", None)
        _STATO_RUN.blocco = None
        if blocco is not None:
            blocco.release()
        if getattr(_STATO_RUN, "apri_report", False):
            _apri_pagina()
        base_lezione = getattr(_STATO_RUN, "lezione_base", None)
        if base_lezione is not None:
            with suppress(Exception):
                from lezioni import scrivi_indice

                scrivi_indice(base_lezione)


# =====================================================================
# USCITA PULITA (protezione anti-zombie)
# =====================================================================
# Un worker di concurrent.futures passa TUTTA la vita dentro _worker, e lì la
# coda dei task è quasi sempre vuota: il thread si accoda su work_queue.get e
# aspetta che nessuno gli chieda più niente. Sono thread non-daemon che restano
# vivi, ma NON bloccano l'uscita: concurrent.futures registra
# threading._register_atexit, che a fine run mette None nella coda e fa join dei
# worker. Riconoscerli serve a non confonderli con un thread impiantato.
# In un interprete "frozen" (PyInstaller, embedded) __file__ puo' essere None:
# senza il controllo, il resolve() qui a import time farebbe fallire l'import di
# main.py, e un modulo che non importa e' il modo peggiore di fallire. Senza il
# riferimento non si puo' riconoscere un worker, quindi non se ne filtra nessuno
# e la protezione resta quella di prima: filtri sbagliati si, silently di meno.
_WORKER_POOL_SRC = getattr(_futures_thread, "__file__", None)
_WORKER_POOL_FILE = Path(_WORKER_POOL_SRC).resolve() if _WORKER_POOL_SRC else None
_WORKER_POOL_FUNC = "_worker"


# Quanto si concede ai thread residui prima di dichiararli bloccanti. Serve a
# distinguere un worker che sta chiudendo da uno che è impazzito: vedi la
# chiamata in `_force_clean_exit`.
_GRACE_CHIUSURA_SECONDS = 5.0


def _aspetta_che_si_chiudano(threads: list[threading.Thread], secondi: float) -> list[threading.Thread]:
    """Rivuota `threads` di quelli che chiudono da soli entro `secondi`.

    Restituisce quelli ancora vivi dopo l'attesa: se la lista è vuota, il
    processo può uscire normalmente (atexit inclusi) invece di essere forzato.
    """
    if not threads:
        return []
    fine = time.monotonic() + secondi
    while time.monotonic() < fine:
        rimasti = [t for t in threads if t.is_alive()]
        if not rimasti:
            return []
        time.sleep(0.05)
    return [t for t in threads if t.is_alive()]


def _in_coda_su_un_pool(t: threading.Thread) -> bool:
    """True se `t` è un worker di un ThreadPoolExecutor, non un thread impiantato.

    Non basta il NOME del thread ("ThreadPoolExecutor-0_0"): è solo una
    convenzione di default, e un worker che invece sta eseguendo un task lento
    ha esattamente lo stesso nome. Si guarda il frame in cima alla pila del
    thread e lo si confronta con il file e la funzione reali di
    concurrent.futures.thread: niente numeri di riga, che cambiano da versione
    a versione.

    Il limite consapevole è che _worker è il ciclo intero del worker, quindi il
    filtro copre anche un worker fermo dentro un task. Va bene perché la
    protezione serve a fermare un processo zombie che brucia CPU, non a
    denunciare lavoro incompiuto: in quel caso os._exit(0) farebbe danno,
    mascherando l'errore con un exit code 0.
    """
    if _WORKER_POOL_FILE is None or t.ident is None:
        return False
    frame = sys._current_frames().get(t.ident)
    if frame is None or frame.f_code.co_name != _WORKER_POOL_FUNC:
        return False
    try:
        return Path(frame.f_code.co_filename).resolve() == _WORKER_POOL_FILE
    except OSError:
        return False


def _force_clean_exit() -> None:
    """Forza la terminazione del processo se thread residui ne bloccano l'uscita.

    Osservato in produzione: una run è rimasta appesa dopo "[COMPLETATO]",
    bruciando CPU per decine di minuti. Le librerie usate lungo la pipeline
    (moviepy, onnxruntime, client HTTP) possono lasciare thread non-daemon
    vivi: Python attende TUTTI i thread non-daemon prima di terminare, quindi
    il processo resta appeso anche se main() è già ritornato. Qui logghiamo i
    colpevoli (per la diagnosi) e, solo in quel caso, forziamo l'uscita dopo
    il flush dei log. Se non ci sono thread residui, l'uscita normale segue
    il suo corso (atexit inclusi).

    I worker di un ThreadPoolExecutor sono esclusi dal computo: senza il filtro
    il messaggio e l'os._exit comparivano a ogni run senza che ci fosse mai un
    hang, per colpa della telemetria OpenVINO (vedi _in_coda_su_un_pool), e il
    prezzo era saltare gli atexit e forzare l'exit code a 0.
    """
    corrente = threading.current_thread()
    bloccanti: list[threading.Thread] = []
    in_coda: list[str] = []
    for t in threading.enumerate():
        if t is corrente or t.daemon or not t.is_alive():
            continue
        if _in_coda_su_un_pool(t):
            in_coda.append(t.name)
        else:
            bloccanti.append(t)

    if in_coda:
        log.debug(
            "   %d thread in attesa su una coda di concurrent.futures (%s): "
            "chiudono da soli, non forzo l'uscita.",
            len(in_coda),
            ", ".join(in_coda),
        )
    if not bloccanti:
        return

    # Un thread che sta chiudendo non è un thread bloccante. Shutdown di un
    # pool, flush di una libreria: finiscono da sole in pochi istanti, ma il
    # thread è ancora isAlive() mentre accade. Contarlo come bloccante costava
    # due cose reali: os._exit(0) salta gli atexit (temp e risorse non chiuse
    # restano indietro) e forza l'exit code a 0, mascherando un errore.
    # Osservato proprio nel primo avvio su PC nuovo, col pool di fastembed
    # ancora in chiusura.
    #
    # Il tetto è cio' che distingue "sta chiudendo" da "e' impazzito": la run
    # che restava appesa bruciando CPU non finisce mai, quindi aspettare
    # questi pochi secondi non la reintroduce.
    bloccanti = _aspetta_che_si_chiudano(bloccanti, _GRACE_CHIUSURA_SECONDS)
    if not bloccanti:
        log.info("   I thread residui si sono chiusi da soli: l'uscita resta normale.")
        return

    # WARNING e non INFO: la calibrazione di questa riga è cambiata con il
    # filtro sopra. Prima compariva a ogni run, e "forzo l'uscita pulita" era
    # narrazione di routine; ora che scatta solo su un thread davvero bloccante,
    # è un'anomalia da leggere, e va detto anche cosa comporta (gli atexit non
    # verranno eseguiti). Il dettaglio diagnostico sta nel frame del colpevole.
    log.warning(
        "   ATTENZIONE: %d thread non-daemon ancora vivi a fine run (%s): "
        "forzo l'uscita e gli atexit NON verranno eseguiti, quindi file "
        "temporanei e risorse non chiuse restano indietro. Se la run resta "
        "appesa bruciando CPU, il colpevole è uno di questi.",
        len(bloccanti),
        ", ".join(t.name for t in bloccanti),
    )
    for t in bloccanti:
        if t.ident is None:
            continue
        frame = sys._current_frames().get(t.ident)
        if frame is not None:
            log.debug(
                "   Stack del thread %s:\n%s",
                t.name,
                "".join(traceback.format_stack(frame)),
            )
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
    _force_clean_exit()
