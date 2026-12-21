#!/usr/bin/env python3
"""Revisione dei confini dubbi di una run gia' fatta (P1: fuori da main.py).

Rilegge report e trascrizione dalla cache e rigenera solo le anteprime, senza
rifare la pipeline. La cartella cache arriva esplicita (niente globale): nei
test si punta a una cartella temporanea, e main.py inietta la sua CACHE_DIR
con lo shim (stesso schema di pipeline_cache / pipeline_report).
"""

from __future__ import annotations

import contextlib
import json
import math
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import cast

from chunks import Word
from config import DEFAULT_SEMANTIC_MIN_DURATION, log
from pipeline_cache import latest_transcript_words, load_sync_report, save_sync_report
from pipeline_report import format_time as _format_time
from pipeline_report import slide_list_text as _slide_list_text

# `_intero_sicuro`/`_float_sicuro` sono un'unica difesa scritta una volta
# sola: qui ne esistevano copie identiche, e due copie della stessa difesa
# divergono (una delle due non spiegava perche' `Infinity` va scartato).
from riepilogo import _float_sicuro, _intero_sicuro, scrivi_riepilogo
from timeline import _is_page_word, announcements_off_timeline, anti_flicker_floor
from timeline_override import (
    aggiorna_file,
    applica_override,
    fissaggi_da_voci,
    leggi_override,
)


def _json_sanitizzato(obj: object, _in_corso: set[int] | None = None) -> object:
    """Copia `obj` sostituendo float non finiti (NaN/Infinity) con 0.0.

    `json.dumps(allow_nan=False)` li rifiuta: un report sporco letto da cache
    (`json.loads` accetta `Infinity`) non deve rendere `_salva...` fallita.
    Ricorre in dict/list/tuple; pulisce stringhe e CHIAVI; rifiuta cicli/collisioni.
    """
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0.0
    if isinstance(obj, str):
        return obj.encode("utf-8", "replace").decode("utf-8")
    if isinstance(obj, (dict, list, tuple)):
        in_corso = _in_corso if _in_corso is not None else set()
        oid = id(obj)
        if oid in in_corso:
            raise ValueError("riferimento ciclico nel report")
        in_corso.add(oid)
        try:
            if isinstance(obj, dict):
                result: dict[str, object] = {}
                for k, v in obj.items():
                    key = (k if isinstance(k, str) else str(k)).encode("utf-8", "replace").decode("utf-8")
                    if key in result:
                        raise ValueError(f"collisione chiave JSON: {key!r}")
                    result[key] = _json_sanitizzato(v, in_corso)
                return result
            return [_json_sanitizzato(v, in_corso) for v in obj]
        finally:
            in_corso.discard(oid)
    return obj


def _salva_report_e_riepilogo(
    report: dict[str, object], video_path: Path, cache_dir: Path
) -> bool:
    """Persistono report e pagina leggibile insieme, o nessuno dei due.

    `--review` cancella le anteprime vecchie: se la pagina non veniva
    riscritta restava con link a PNG inesistenti.
    """
    report_path = cache_dir / "sync_report.json"
    # `json.dumps(allow_nan=False)` rifiuta NaN/Infinity; sanitizza un report
    # sporco (json.loads accetta `Infinity`) invece di far fallire la review.
    try:
        report = cast("dict[str, object]", _json_sanitizzato(report))
    except (ValueError, RecursionError):
        # report ciclico / struttura patologica: "nessuno dei due", niente scritto.
        return False
    try:
        originale = report_path.read_bytes()
    except OSError:
        originale = None
    # Controllare il valore di `save_sync_report`: con un disco pieno non
    # deve comunque scrivere `riepilogo.html` su un report non aggiornato.
    try:
        scritto_report = save_sync_report(report, cache_dir=cache_dir)
    except OSError as e:
        log.error("   [Revisione] Impossibile salvare report (%s).", e)
        return False
    if not scritto_report:
        log.error("   [Revisione] Impossibile salvare report (%s).", report_path)
        return False
    riepilogo_path = video_path.parent / "riepilogo.html"
    try:
        originale_riepilogo = riepilogo_path.read_bytes()
    except OSError:
        originale_riepilogo = None
    def _rollback() -> None:
        # "Nessuno dei due": ripristina report + riepilogo, rimuovendo i file
        # appena creati se non esistevano.
        if originale is not None:
            with contextlib.suppress(OSError):
                report_path.write_bytes(originale)
        else:
            with contextlib.suppress(OSError):
                report_path.unlink(missing_ok=True)
        if originale_riepilogo is not None:
            with contextlib.suppress(OSError):
                riepilogo_path.write_bytes(originale_riepilogo)
        else:
            with contextlib.suppress(OSError):
                riepilogo_path.unlink(missing_ok=True)

    scritto = scrivi_riepilogo(report, video_path, video_presente=video_path.exists())
    if scritto is None:
        # `scrivi_riepilogo` puo' tornare None ANCHE dopo aver scritto: rollback.
        _rollback()
        log.error("   [Revisione] Riepilogo non scritto: non dichiaro successo.")
        return False
    # `json.loads` accetta NaN/Infinity e `nan != nan` e' sempre True: si
    # confronta il testo serializzato invece dell'oggetto.
    atteso = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    try:
        reale = report_path.read_text(encoding="utf-8")
    except OSError:
        _rollback()
        return False
    if reale != atteso:
        # Rollback di report + riepilogo: "nessuno dei due" richiede di non
        # lasciare riepilogo scritto su un report non confermato.
        _rollback()
        log.error("   [Revisione] Il report non e' stato aggiornato su disco.")
        return False
    return True


def _intero_o_none(valore: object) -> int | None:
    """Intero da un report sporco, o None se il valore non e' un numero."""
    try:
        return int(cast("str | int | float", valore))
    except (TypeError, ValueError, OverflowError):
        return None


def _parola_annuncio(words: Sequence[Word], momento: float) -> str:
    """La parola che il relatore ha DETTO vicino all'annuncio del numero.

    "Passiamo alla pagina 3" e' un'ancora quanto "slide 3": dire all'utente
    `annuncio 'slide 3'` citava una frase che non era stata pronunciata. Si
    guarda la trascrizione vicina al momento dell'annuncio; il default resta
    "slide" per i report scritti a mano e per le vecchie anteprime.
    """
    for w in words:
        try:
            inizio = float(w.get("start", 0.0))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(inizio) and abs(inizio - momento) <= 1.5 and _is_page_word(
            str(w.get("word", ""))
        ):
            return "pagina"
    return "slide"


def _boundary_preview_moments(item: dict[str, object]) -> list[tuple[str, float]]:
    """I due istanti di un confine dubbio: l'annuncio e il confine dichiarato.

    Sono le due cose che il dubbio mette in contraddizione. Il primo dice cosa
    c'era a schermo mentre il parlato annunciava la slide (è la domanda a cui
    rispondere: a schermo c'era già?), il secondo dove la timeline la fa
    comparire.
    """
    slide = _intero_sicuro(item.get("slide"))
    mention = _float_sicuro(item.get("mention"))
    declared = _float_sicuro(item.get("declared"))
    parola = str(item.get("parola") or "slide")
    return [
        (f"parlato: annuncio '{parola} {slide}' a {_format_time(mention)}", mention),
        (f"video: la slide {slide} compare qui ({_format_time(declared)})", declared),
    ]


def _write_boundary_previews(
    video_path: str | Path,
    items: Sequence[dict[str, object]],
    review_dir: Path,
) -> None:
    """Scrive il foglio di controllo di ogni confine dubbio e lo lega al dubbio.

    I nomi sono deterministici (``confine_slideNN_II.png``): due run di seguito
    si sovrascrivono invece di accumulare, che è il difetto costato 191 file /
    297 MB alla cartella dei frame prima che venisse ripulita a ogni verifica.
    Solo i dubbi con un'anteprima davvero scritta ricevono la chiave ``preview``:
    nel dry-run il video non esiste e il riepilogo non deve citare un file che
    non c'è.

    I nomi deterministici NON bastano a evitare l'accumulo: se la run dopo ha
    meno dubbi, le anteprime in piu' della run prima restano li' a testimoniare
    un problema gia' corretto. A ogni scrittura si rimuovono quindi tutte le
    anteprime di confine non prodotte in questa run.
    """
    scritte: set[Path] = set()
    # Creare la cartella qui (non dentro il loop) evita che una pulizia
    # successiva la trovi "appena nata" e cancelli PNG appena scritti se i
    # nomi non coincidono esattamente.
    # Non interrompere nulla: se `review` non puo' essere creata, si procede
    # senza anteprime invece di uccidere --review.
    with suppress(OSError):
        review_dir.mkdir(parents=True, exist_ok=True)
    for i, item in enumerate(items):
        slide = _intero_sicuro(item.get("slide"))
        # Import differito da main (stesso schema di cache_maintenance): evita
        # il ciclo main<->review e rispetta mock.patch("main.boundary_review_sheet")
        # dei test, che il riferimento diretto qui ignorerebbe.
        from main import boundary_review_sheet as _foglio

        try:
            sheet = _foglio(
                video_path,
                _boundary_preview_moments(item),
                review_dir / f"confine_slide{slide:02d}_{i:02d}.png",
            )
        except OSError:
            # `_compose_sheet` puo' sollevare mkdir/save; la promessa e' di
            # non interrompere nulla, e non di certificare un'anteprima che
            # non e' stata scritta.
            sheet = None
        if sheet is not None:
            item["preview"] = str(sheet)
            scritte.add(Path(sheet))
        else:
            # Una anteprime NON scritta non puo' restare citata nel report:
            # la pulizia qui sotto cancella il PNG e il collegamento verrebbe
            # lasciato appeso a un file inesistente.
            item.pop("preview", None)
    if review_dir.exists():
        for vecchia in review_dir.glob("confine_slide*.png"):
            if vecchia not in scritte:
                with suppress(OSError):
                    vecchia.unlink()


def _boundary_doubt_text(item: dict[str, object]) -> str:
    """Testo (in parole semplici) di un dubbio "annuncio contro confine".

    Estratto perché lo stampa sia il riepilogo finale sia il comando di sola
    revisione (`--review`): due copie della stessa frase prima o poi divergono,
    e la revisione deve ripetere esattamente quello che ha detto la run.
    """
    slide = _intero_sicuro(item.get("slide"))
    mention = _float_sicuro(item.get("mention"))
    declared = _float_sicuro(item.get("declared"))
    parola = str(item.get("parola") or "slide")
    preview = f" (anteprima: {item.get('preview')})" if item.get("preview") else ""
    return (
        f"nel parlato la {parola} {slide} viene annunciata a {_format_time(mention)} "
        f"ma il video la mostra da {_format_time(declared)}: "
        + (
            "il video è in ritardo sull'annuncio"
            if mention < declared
            else "il video è in anticipo sull'annuncio"
            if mention > declared
            else "l'annuncio e il video coincidono"
        )
        + " — il momento dell'annuncio è certo, quello del video è una stima: "
        "guarda lì"
        + preview
    )


def _secondi_da_testo(testo: str) -> float:
    """Un tempo scritto dall'utente: ``12.5``, ``2:05`` o ``1:02:05``."""
    ripulito = testo.strip().replace(",", ".")
    if not ripulito:
        raise ValueError("nessun tempo indicato")
    parti = ripulito.split(":")
    if len(parti) > 3:
        raise ValueError(f"'{testo}': usa secondi (12.5), minuti:secondi (2:05) o ore:minuti:secondi")
    try:
        numeri = [float(p.strip()) for p in parti]
    except ValueError:
        raise ValueError(f"'{testo}' non e' un tempo leggibile") from None
    if any(not math.isfinite(n) or n < 0 for n in numeri):
        raise ValueError(f"'{testo}': il tempo deve essere un numero finito e non negativo")
    if len(numeri) == 1:
        return numeri[0]
    if len(numeri) == 2:
        minuti, secondi = numeri
        if secondi >= 60:
            raise ValueError(f"'{testo}': i secondi dopo i minuti vanno da 0 a 59")
        return minuti * 60 + secondi
    ore, minuti, secondi = numeri
    if minuti >= 60 or secondi >= 60:
        raise ValueError(f"'{testo}': minuti e secondi vanno da 0 a 59")
    return ore * 3600 + minuti * 60 + secondi


def _correggi_confini_interattivo(
    video_path: Path,
    items: Sequence[dict[str, object]],
    starts: dict[int, float],
    total_duration: float,
    *,
    input_fn: Callable[[str], str] | None = None,
) -> dict[int, float]:
    """Chiede il nuovo secondo per ogni confine dubbio e salva l'override.

    Stesso file e stessa validazione di ``--fix-slide``: un valore che rompe
    l'ordine o il minimo leggibile viene rifiutato e richiesto di nuovo.
    Invio (vuoto) lascia il confine com'e'.
    """
    if not items or not starts or total_duration <= 0.0:
        return {}
    from main import _percorso_override

    letto = input_fn or input
    percorso = _percorso_override("", video_path)
    try:
        esistenti = leggi_override(percorso) if percorso.exists() else {}
    except ValueError as e:
        if "vuoto" in str(e):
            esistenti = {}
        else:
            log.error("   [Revisione] Override attuale non leggibile (%s): %s", percorso, e)
            return {}
    modifiche: dict[int, float] = {}
    base = dict(esistenti)
    minima = anti_flicker_floor(DEFAULT_SEMANTIC_MIN_DURATION)
    log.info(
        "\n   Correzione guidata: per ogni dubbio scrivi il nuovo secondo in cui "
        "deve comparire la slide (es. 2:05 o 125.0). Invio = lascia com'e'."
    )
    for item in items:
        slide = _intero_sicuro(item.get("slide"))
        if slide <= 1 or slide not in starts:
            continue
        declared = _float_sicuro(item.get("declared"))
        while True:
            try:
                risposta = letto(
                    f"   Slide {slide} (ora a {_format_time(declared)}): nuovo secondo? "
                )
            except (EOFError, KeyboardInterrupt):
                log.info("")
                risposta = ""
            if not risposta.strip():
                break
            try:
                secondo = _secondi_da_testo(risposta)
                candidato = dict(base)
                candidato[slide] = secondo
                # Validazione identica a --fix-slide: si rifiuta, non si aggiusta.
                applica_override(starts, candidato, total_duration, minima)
            except ValueError as e:
                log.warning("   Correzione non valida: %s. Riprova o premi Invio.", e)
                continue
            base = candidato
            modifiche[slide] = secondo
            log.info(
                "   Slide %d: da %s a %s (in sospeso, non ancora applicata).",
                slide,
                _format_time(declared),
                _format_time(secondo),
            )
            break
    if not modifiche:
        log.info("   Nessuna correzione scritta.")
        return {}
    try:
        fissaggi_da_voci([f"{s}={t}" for s, t in modifiche.items()])
        nel_file = aggiorna_file(percorso, modifiche)
    except (ValueError, OSError) as e:
        log.error("   [Revisione] Correzione non salvata: %s", e)
        return {}
    log.info(
        "   Salvate %d correzioni in %s (%d nel file). Rilancia la pipeline per "
        "applicarle al video.",
        len(modifiche),
        percorso.name,
        len(nel_file),
    )
    return modifiche


def _review_boundary_doubts(
    video_path: Path, *, cache_dir: Path, interattivo: bool = False
) -> int:
    """Rivede i confini dubbi di una run GIÀ fatta, senza rifare la pipeline.

    Il report e la trascrizione della run sono già in cache: la revisione
    legge quelli e rigenera solo le anteprime dal video che esiste. Funziona
    anche sui report scritti PRIMA del controllo incrociato (lì `mentions_off`
    non c'è e viene ricalcolato dalle parole in cache), che è il caso della run
    del 14/10: rifarla per guardare un confine sarebbe costato 8 minuti.
    """
    report_path = cache_dir / "sync_report.json"
    report = load_sync_report(cache_dir=cache_dir)
    if not report:
        log.error(
            "\n   [Revisione] Nessun report da rivedere in %s: lancia la pipeline "
            "una volta, poi ripeti con --review.",
            report_path,
        )
        return 1
    if report.get("anteprima") or report.get("senza_video"):
        # Un abort per audio sostituito / trascrizione troncata NON e' un
        # preview: il motivo e' salvato nel report e va riferito bene.
        motivo = str(report.get("motivo_interruzione") or "").strip()
        if not motivo:
            log.error(
                "\n   [Revisione] Il report in cache viene da --preview/--dry-run: "
                "nessun video e' stato generato con quella timeline. Rilancia la "
                "pipeline completa prima di rivedere i confini."
            )
            return 3
        spiegazione = {
            "audio_sostituito_durante_la_run": "il podcast e' stato sostituito durante la run",
            "trascrizione_troncata": "la trascrizione era incompleta",
            "allineamento_sospetto": "l'allineamento delle slide era sospetto",
            "prima_sezione_disallineata": "la prima sezione non parlava della slide 1",
            "encoding_fallito": "la generazione del video e' fallita",
        }.get(motivo, "la run e' stata interrotta")
        log.error(
            "\n   [Revisione] Nessun video e' stato generato con questa timeline: %s. "
            "Rilancia la pipeline con il materiale definitivo prima di rivedere i confini.",
            spiegazione,
        )
        return 3
    grezzo = report.get("segments")
    # `or []` non basta: un JSON valido puo' avere `segments: 5` (truthy ma non
    # iterabile) e sollevare TypeError invece del messaggio controllato.
    segments = [
        s for s in (grezzo if isinstance(grezzo, (list, tuple)) else []) if isinstance(s, dict)
    ]
    if not segments:
        log.error("   [Revisione] Il report non contiene segmenti leggibili.")
        return 1
    starts: dict[int, float] = {}
    tutte: dict[int, list[float]] = {}
    for seg in segments:
        slide = _intero_sicuro(seg.get("slide"))
        # Ultima occorrenza: con --skip-slides la stessa slide puo' comparire
        # piu' volte, e l'annuncio pronunciato piu' tardi parla dell'ultima.
        # Le occorrenze precedenti restano come alternative: se l'annuncio
        # combacia con una di esse non e' un dubbio (tipico: pagina saltata e
        # sostituita dalla slide precedente, mai annunciata).
        inizio = _float_sicuro(seg.get("start"))
        starts[slide] = inizio
        tutte.setdefault(slide, []).append(inizio)
    starts_alternativi = {s: ts for s, ts in tutte.items() if len(ts) > 1}
    if not starts:
        log.error("   [Revisione] Il report non contiene segmenti: niente da rivedere.")
        return 1

    # N reale del deck = numero di segmenti del report: con --skip-slides la
    # run NON elimina i segmenti ne' li mette a durata 0, sostituisce il
    # numero di slide con quello valido precedente (vedi main.py). Il vecchio
    # commento parlava di segmenti a durata 0 che in realta' non esistono.
    total_slides_review = len(segments)
    # Se il report non ha `mentions_off` e la trascrizione non c'e', il
    # controllo NON e' mai stato fatto: dirlo e' obbligatorio, altrimenti
    # "niente da rivedere" e' una falsa rassicurazione.
    controllo_non_fatto = False
    motivo_non_fatto = ""

    grezzo_anchors = report.get("anchors")
    # Un report scritto a mano puo' avere `anchors` non-dict: `riepilogo` lo
    # tollera, `--review` deve farlo senza traceback.
    anchors: dict[str, object] = (
        cast("dict[str, object]", grezzo_anchors) if isinstance(grezzo_anchors, dict) else {}
    )
    # `mentions_off=[]` e' un dato: la run ha confrontato gli annunci e non ne
    # ha trovati fuori posto. `mentions_off` assente e' un report VECCHIO, che
    # va ricalcolato. Con `if not items` i due casi coincidevano e la revisione
    # stampava "(il report non li aveva salvati...)" anche quando la run ne
    # aveva salvati 0 — facendo credere che il controllo non fosse girato.
    mentions_salvati = "mentions_off" in anchors
    grezzo_items = anchors.get("mentions_off")
    # Una chiave presente ma con un tipo sporco NON e' un controllo riuscito
    # con zero dubbi: presentarla come "niente da rivedere" era peggio del
    # TypeError che c'era prima del batch 48.
    if mentions_salvati and not isinstance(grezzo_items, (list, tuple)):
        controllo_non_fatto = True
        motivo_non_fatto = "mentions_off non leggibile nel report"
    items = [
        dict(item)
        for item in (grezzo_items if isinstance(grezzo_items, (list, tuple)) else [])
        if isinstance(item, dict)
    ]
    ricalcolati = False
    if not mentions_salvati:
        controllo_non_fatto = True
        # `main()` mette la chiave della trascrizione EFFETTIVA in cima al
        # report (tramite `report.update(notes)`), non dentro `anchors`.
        # Leggerla solo da li' faceva cadere sempre su None e rileggere la
        # trascrizione piu' recente per mtime, che dopo un escalation beam non
        # e' necessariamente quella su cui e' stata costruita la timeline.
        # Il fallback annidato serve solo ai report vecchi che la salvavano
        # dentro `anchors`.
        preferita = cast(
            "str | None",
            report.get("transcript_cache_key") or anchors.get("transcript_cache_key"),
        )
        words = cast(
            "list[Word]",
            latest_transcript_words(
                cache_dir=cache_dir,
                preferred_key=preferita,
            ),
        )
        if words:
            # Una voce di cache con la forma sbagliata (manca 'word') faceva
            # sollevare KeyError in announcements_off_timeline: --review e'
            # uno strumento diagnostico, non deve morire per un JSON sporco.
            words = [
                w
                for w in words
                if isinstance(w, dict) and isinstance(w.get("word"), str) and "start" in w
            ]
            controllo_non_fatto = False
            # Usare solo lo `spoken_offset` (correzione manuale) ignorava
            # quella automatica del mapping: i dubbi veri venivano azzerati.
            # Il report nuovo salva l'offset EFFETTIVO; sui vecchi, con
            # mapping corretto, meglio non dichiarare "tutto a posto".
            effective = anchors.get("effective_offset")
            if effective is None and anchors.get("mapping_corrected"):
                log.warning(
                    "   Report vecchio con correzione automatica del mapping: "
                    "offset non noto, non ricalcolo i dubbi per non falsarli."
                )
                motivo_non_fatto = "offset del mapping automatico non noto"
                controllo_non_fatto = True
            else:
                sorgente_offset = (
                    effective if effective is not None else (anchors.get("spoken_offset") or 0)
                )
                offset = _intero_o_none(sorgente_offset)
                if offset is None:
                    # Un report modificato a mano (o scritto da una versione
                    # diversa) puo' avere un offset non numerico: con il
                    # vecchio ``int()`` diretto, --review moriva con un
                    # ValueError. Senza un offset affidabile non si
                    # ricalcolano i dubbi: meglio dirlo che inventarli.
                    log.warning(
                        "   Offset del report non numerico (%r): non ricalcolo i dubbi.",
                        sorgente_offset,
                    )
                    motivo_non_fatto = "offset del report non numerico"
                    controllo_non_fatto = True
                else:
                    items = [
                        {
                            "slide": s,
                            "mention": m,
                            "declared": d,
                            "parola": _parola_annuncio(words, m),
                        }
                        for s, m, d in announcements_off_timeline(
                            words,
                            starts,
                            total_slides_review,
                            slide_offset=offset,
                            starts_alternativi=starts_alternativi,
                        )
                    ]
                    ricalcolati = True

    quando = ""
    with suppress(OSError):
        quando = time.strftime(" (%d/%m %H:%M)", time.localtime(report_path.stat().st_mtime))
    log.info("\n" + "=" * 70)
    log.info(" REVISIONE DEI CONFINI — nessuna pipeline rifatta")
    log.info("=" * 70)
    log.info("   Report: %s%s", report_path, quando)
    log.info(
        "   %d slide, %s di parlato.",
        len(segments),
        _format_time(max((_float_sicuro(seg.get("end")) for seg in segments), default=0.0)),
    )
    transitions = _intero_sicuro(anchors.get("transitions"))
    if transitions:
        log.info(
            "   Confini ancorati nell'ultima run: %s su %s.",
            _intero_sicuro(anchors.get("anchored")),
            transitions,
        )
    # Un confine senza annuncio è una stima, non una misura: nei dubbi sui
    # confini va detto anche quando non c'è nessuna contraddizione, altrimenti
    # "niente da rivedere" suonerebbe come "tutto misurato".
    grezzo_senza = anchors.get("unanchored_slides")
    senza_ancora = sorted(
        _intero_sicuro(s)
        for s in (grezzo_senza if isinstance(grezzo_senza, (list, tuple)) else [])
    )
    if senza_ancora:
        log.info(
            "   Confini stimati dal contenuto (nessun annuncio 'slide N'): %s.",
            _slide_list_text(senza_ancora),
        )
    if not items and controllo_non_fatto:
        # NON e' un esito pulito: il controllo non e' girato (report vecchio
        # senza la chiave e trascrizione assente/illeggibile). Dirlo evita
        # che l'utente creda che i confini siano stati verificati.
        log.warning(
            "   [Revisione] Controllo annunci/confini NON eseguito: %s. "
            "Rilancia la pipeline per ricostruire il referto.",
            motivo_non_fatto or "report senza 'mentions_off' e nessuna trascrizione leggibile in cache",
        )
        # Anche quando il controllo non e' girato, le anteprime della run
        # precedente non devono restare a indicare dubbi mai verificati.
        _write_boundary_previews(video_path, [], cache_dir / "review")
        # NON marcare `mentions_off=[]`: quello significa "controllo eseguito
        # con zero dubbi". Qui il controllo NON e' girato; lasciare la chiave
        # assente fa ricalcolare, o se era sporca va rimossa. Altrimenti una
        # `--review` successiva dichiarerebbe "niente da rivedere" con rc=0.
        anchors.pop("mentions_off", None)
        report["anchors"] = anchors
        if not _salva_report_e_riepilogo(report, video_path, cache_dir):
            return 1
        return 3
    # I dubbi salvati da una run non hanno sempre `parola` (report vecchi o
    # scritti prima che venisse aggiunta): senza questo backfill --review
    # citava "slide N" anche quando il relatore aveva detto "pagina N".
    # Va PRIMA delle anteprime: le didascalie sono cotte nelle PNG.
    if items and any(not item.get("parola") for item in items):
        preferita_backfill_raw = (
            report.get("transcript_cache_key") or anchors.get("transcript_cache_key")
        )
        preferita_backfill = preferita_backfill_raw if isinstance(preferita_backfill_raw, str) else None
        parole_cache = cast(
            "list[Word]",
            latest_transcript_words(
                cache_dir=cache_dir, preferred_key=preferita_backfill
            ),
        )
        for item in items:
            if not item.get("parola"):
                item["parola"] = _parola_annuncio(
                    parole_cache, _float_sicuro(item.get("mention"))
                )
    if not items:
        log.info(
            "   Nessuna contraddizione fra gli annunci 'slide N' e i confini "
            "dichiarati: niente da rivedere.%s",
            " (controllo ricalcolato dalle parole in cache)" if ricalcolati else "",
        )
        # Nessun dubbio anche in `--review`: le anteprime della vecchia run
        # vanno comunque via, altrimenti restano a indicare un problema che
        # non c'e' piu'.
        _write_boundary_previews(video_path, [], cache_dir / "review")
    elif video_path.exists():
        _write_boundary_previews(video_path, items, cache_dir / "review")
    else:
        log.info("   Video assente (%s): i dubbi restano, senza anteprima.", video_path)
        # Nessun video: ogni anteprime della run precedente e' di un altro
        # artefatto. Si pulisce e si tolgono i collegamenti, altrimenti il
        # comando dice "senza anteprima" e poi stampa "anteprima: <path>".
        _write_boundary_previews(video_path, [], cache_dir / "review")
        for item in items:
            item.pop("preview", None)
    if ricalcolati:
        log.info(
            "   (il report non li aveva salvati: ricalcolati dalle parole in cache)"
        )
    if items:
        log.info("   Da controllare a mano:")
        for item in items:
            log.info("     - %s", _boundary_doubt_text(item))

    # Le anteprime appena create vanno nella cache: senza questa scrittura
    # `--review` le genera ma il referto e la pagina restano quelli della run
    # precedente, senza i collegamenti ai file (proprio cio' che il commento
    # di `_write_boundary_previews` dice essere obbligatorio). Vengono salvate
    # anche le voci ricalcolate: la revisione successiva non deve rifare il
    # confronto sulle parole in cache. Il report e' quello letto all'inizio,
    # con `mentions_off` aggiornato dalle copie che hanno ricevuto `preview`.
    # Sempre: anche con zero dubbi le anteprime vecchie sono state cancellate,
    # quindi la pagina va riscritta per togliere i link ai PNG rimossi.
    anchors["mentions_off"] = items
    report["anchors"] = anchors
    if not _salva_report_e_riepilogo(report, video_path, cache_dir):
        return 1
    if interattivo and items and sys.stdin.isatty() and sys.stdout.isatty():
        durata = _float_sicuro(report.get("audio_duration"))
        if durata <= 0.0:
            durata = max((_float_sicuro(seg.get("end")) for seg in segments), default=0.0)
        _correggi_confini_interattivo(video_path, items, starts, durata)
    log.info("=" * 70)
    return 0
