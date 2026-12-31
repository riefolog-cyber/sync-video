#!/usr/bin/env python3
"""
Analisi approfondita di sincronizzazione del video finale.

Verifica a 360 gradi la riuscita della sincronizzazione:

  1. Timeline: durate per slide, segmenti corti/anomali, monotonicita.
  2. Allineamento audio <-> slide: similarita embedding (MiniLM in cache,
     media su finestre da 4s) e F1 lessicale per segmento; confronto slide
     mostrata vs "best" (argmax su tutte le slide).
  3. Confini: taglio a meta parola (parola a cavallo del confine), pausa
     prima/dopo il confine (taglio naturale vs a meta frase).
  4. Ancore: delta tra timestamp ancora dichiarato e inizio segmento reale.
   5. Frame estratti: per ogni segmento estrae un frame a meta segmento dal
      video e lo confronta con le slide renderizzate (temp_slides) tramite
      similarita di immagine (coseno su grayscale downscaled) per confermare
      cosa e davvero a schermo in ogni momento.
   6. Confini: per ogni confine estrae un frame subito dopo il taglio e
      verifica che a schermo sia apparsa la slide successiva (N+1).

Non modifica nulla: legge solo cache/video e scrive i frame estratti in
`.analysis_frames/`.

Strumento standalone di verifica post-run: NON fa parte della pipeline
(main.py non lo importa). Eseguito manualmente dopo una generazione per
controllare la qualità della sincronizzazione.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

# Deve stare PRIMO: mette la radice del progetto nel sys.path, senza di lei
# i moduli core qui sotto non sono importabili da scripts/.
from _bootstrap import RADICE
from analysis_sync_args import video_da_argv

BASE = RADICE

import numpy as np

from chunks import build_windows
from config import (
    CACHE_DIR,
    DEFAULT_EMBEDDING_CACHE_DIR,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    STOPWORDS_ITA,
)
from pipeline_cache import audio_duration_drift, audio_duration_from_report, load_sync_report
from pipeline_inputs import find_audio_file
from semantic_sync import _clean_slide_text, _load_embed_model, _make_embed_fn, segment_verdict
from timeline import extract_slide_anchors
from video import _extract_frames_batch, _letterbox_references, _reference_matrix, _similarities, durata_audio

# La pipeline usa config.CACHE_DIR (spostabile con SYNC_VIDEO_CACHE_DIR):
# leggere sempre RADICE/".cache" analizzava una run vecchia, o nessuna.
CACHE = CACHE_DIR


def slide_di_altro_deck(elementi: list, n_slide: int) -> list[int]:
    """Numeri di slide che non esistono nel deck di ``n_slide`` pagine.

    La timeline finale e' una cache del CONTENUTO: sopravvive al cambio di
    materiale. Senza questo controllo, il confronto ancore/segmento produce
    numeri che sembrano misure e non lo sono: su un video verificato perfetto
    (12/12 frame, 11/11 confini) la sezione 3 riportava "delta +221.65s" e
    "slide 13 non mostrata", frammenti di un deck da 13 slide.
    """
    fuori: list[int] = []
    for e in elementi:
        if not isinstance(e, dict) or "slide" not in e:
            continue
        grezzo = e["slide"]
        if isinstance(grezzo, bool):
            continue
        try:
            n = int(grezzo)
        except (TypeError, ValueError, OverflowError):
            continue
        if not 1 <= n <= n_slide:
            fuori.append(n)
    return fuori


def main(argv: list[str] | None = None) -> int:
    """Esegue la verifica e restituisce il codice di uscita.

    Il flusso vive QUI e non a livello di modulo: prima un `import
    analysis_sync` eseguiva la verifica e chiamava `sys.exit`, quindi l'unico
    modo di provarla era un sottoprocesso (test_review_batch25). Ora il modulo
    si importa senza effetti e la verifica si chiama come una funzione: i test
    puntano CACHE/BASE a una cartella finta e leggono il codice di uscita.

    Returns:
        0 se la verifica e' stata completata, 2 se non e' verificabile
        (materiale o cache mancanti), 1 se un guasto impedisce la verifica
        (modello embedding non caricabile).
    """

    # Auto-rilevamento dei file piu recenti della run corrente.
    # Il file "timeline" ha voci con la chiave "end".
    #
    # La timeline viene dalla cache "timeline_finale.json": e' la timeline FINALE
    # validata da main.py (start/end usati davvero per il video), salvata a ogni
    # run. Va preferita perché riflette la timeline post-raffinamento, che il video
    # finale ha davvero usato; le cache grezze pre-raffinamento sarebbero stale.
    def _newest(pattern: str) -> Path | None:
        files: list[Path] = sorted(CACHE.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            # Mancano gli input, non e' un guasto del programma: stesso codice
            # 2 degli altri casi "non verificabile".
            print(
                f"NON VERIFICABILE: nessun file {pattern} in {CACHE} "
                "(cache della run assente o parziale). Rilancia main.py."
            )
            return None
        return files[0]


    # Timeline finale validata da main.py (scritta a ogni run)
    FINAL_TIMELINE = CACHE / "timeline_finale.json"
    if not FINAL_TIMELINE.exists():
        # Dopo un abort prima del rendering main.py rimuove la timeline: non e'
        # un guasto del programma ma una run da verificare, come il caso exit 2.
        report = load_sync_report(cache_dir=CACHE) or {}
        motivo = str(report.get("motivo_interruzione") or "")
        if motivo:
            # `_abort` marca SEMPRE `senza_video=True`: guardare quel flag per
            # primo faceva dire "dry-run" a un gate interrotto (trascrizione
            # mancante, sync fallita...), nascondendo la causa vera.
            spiegazione = (
                "L'ultima run e' stata interrotta prima del video: rilancia main.py "
                "con il materiale definitivo."
            )
        elif report.get("anteprima") or report.get("senza_video"):
            # --dry-run/--preview spostano apposta la timeline (nessun video la
            # corrisponde). Dire "verifica permessi e spazio" accusava una run
            # riuscita di un guasto che non c'era.
            spiegazione = (
                "L'ultima run e' un --dry-run/--preview: nessun video e' stato "
                "generato con quella timeline. Rilancia main.py senza quei flag."
            )
        else:
            spiegazione = (
                "La timeline non e' mai stata scritta: verifica permessi e spazio "
                f"nella cartella {CACHE}."
            )
        print(
            f"NON VERIFICABILE: nessuna timeline finale in {CACHE} "
            f"(timeline_finale.json). {spiegazione}"
        )
        return 2
    TIMELINE_FILE = FINAL_TIMELINE
    print(f"[Verifica] Uso timeline finale validata: {FINAL_TIMELINE.name}")

    _slides = _newest("slides_*.json")
    if _slides is None:
        return 2
    SLIDES_FILE = _slides
    _transcript = _newest("transcript_*.json")
    if _transcript is None:
        return 2
    TRANSCRIPT_FILE = _transcript
    VIDEO = BASE / "video_finale.mp4"
    try:
        VIDEO = video_da_argv(argv if argv is not None else sys.argv, VIDEO)
    except ValueError as _e:
        # Senz'argomento (o con un'altra flag presa per percorso) il vecchio
        # codice verificava silenziosamente il video di DEFAULT e riportava OK:
        # un falso positivo su un video mai controllato. La stessa guardia vale
        # per `--video=...`, forma standard di argparse prima ignorata.
        print(f"ERRORE: {_e}", file=sys.stderr)
        return 2
    if not VIDEO.is_file():
        # Senza video il controllo dei frame non puo' girare: uscire 2 (non
        # verificabile) e meglio di "0/0 frame coerenti" che fa credere che il
        # video sia stato controllato.
        print(
            f"ERRORE: video non trovato: {VIDEO}. Usa --video percorso/file.mp4 "
            "(la pipeline accetta --output con un nome diverso da video_finale.mp4).",
            file=sys.stderr,
        )
        return 2
    FRAMES_DIR = BASE / ".analysis_frames"

    # Durata audio: quella che la RUN ha usato, scritta nel report.
    # Non e' una micro-ottimizzazione: `AUDIO_DURATION` decide la fine dell'ultimo
    # segmento, le finestre di parlato e il taglio a fine audio, e il video e' stato
    # montato su QUELLA durata. Ridecodificare il file (pydub decodifica tutto:
    # secondi-minuti su un podcast) darebbe il valore del file com'è ADESSO, che se
    # e' stato sostituito descrive un altro audio. Il campo e' scritto da ogni run
    # (`_build_sync_report`); per i report vecchi restano i due ripieghi.
    _report_run = load_sync_report(cache_dir=CACHE) or {}
    _durata_run = audio_duration_from_report(_report_run)
    if _durata_run is not None:
        AUDIO_DURATION = _durata_run
        print(f"[Verifica] Durata audio dal report della run: {AUDIO_DURATION:.1f}s")
        # La verifica usa la durata del VIDEO (giusto: e' quello che si controlla),
        # ma l'audio in cartella puo' essere stato sostituito dopo la run. Qui si
        # legge solo l'header con ffmpeg (nessuna decodifica): se il file ora dura
        # altro, tanto vale dirlo — altrimenti i mismatch che ne derivano
        # sembrano un difetto della sincronizzazione.
        _file_audio = find_audio_file(BASE)
        if _file_audio is not None:
            _durata_file: float | None = None
            try:
                _durata_file = durata_audio(_file_audio)
            except (RuntimeError, OSError):
                _durata_file = None
            _scarto = audio_duration_drift(AUDIO_DURATION, _durata_file)
            if _scarto is not None:
                print(
                    f"[Verifica] ATTENZIONE: l'audio in cartella dura {_durata_file:.1f}s, "
                    f"quello della run {AUDIO_DURATION:.1f}s (differenza {_scarto:.1f}s). "
                    "Il video e' montato sull'audio della run: se l'hai sostituito, "
                    "rigenera il video."
                )
    else:
        # Ripiego storico: dal file della run se disponibile, altrimenti
        # dall'ultima parola. Il nome "podcast.m4a" era scritto a mano e faceva
        # fallire l'import su qualsiasi cartella con un audio diverso: la pipeline
        # usa `find_audio_file`, e qui si fa la stessa cosa. Le parole raw della
        # pipeline hanno solo "start" (nessun "end"): usare w["end"] faceva
        # sollevare KeyError proprio nel ripiego.
        try:
            from pydub import AudioSegment

            _audio = find_audio_file(BASE)
            if _audio is None:
                raise FileNotFoundError("nessun audio trovato")
            AUDIO_DURATION = len(AudioSegment.from_file(_audio)) / 1000.0
        except Exception:
            tmp_tc = json.loads(TRANSCRIPT_FILE.read_text(encoding="utf-8"))
            AUDIO_DURATION = (
                max(float(w.get("end") or w.get("start") or 0.0) for w in tmp_tc["words_raw"]) + 5.0
            )
    WORD_GAP_CUT = 0.4  # secondi: gap < soglia => taglio "a meta frase"
    # Il confronto frame-vs-slide non usa una dimensione propria: riusa
    # `video._reference_matrix` / `_similarities`, così ha lo stesso metro (e lo
    # stesso letterbox) di `video.frame_consistency_check`. Due implementazioni
    # divergenti dello stesso confronto sono gia' state la causa di un falso mismatch
    # sui deck con rapporti misti.

    # ----------------------------------------------------------------------
    # Caricamento dati
    # ----------------------------------------------------------------------
    timeline = json.loads(TIMELINE_FILE.read_text(encoding="utf-8"))
    slides = json.loads(SLIDES_FILE.read_text(encoding="utf-8"))
    tc = json.loads(TRANSCRIPT_FILE.read_text(encoding="utf-8"))

    words = tc["words_raw"]
    slide_texts = slides["slide_texts"]
    slide_files = [Path(p) for p in slides["slide_files"]]
    total_slides = len(slide_texts)

    # Le ancore NON si leggono da una cache: si ricalcolano dalla trascrizione.
    #
    # Prima cercavo un file di cache e lo scartavo se conteneva numeri di
    # slide fuori dal deck. Il controllo reggeva solo in un caso: deck NUOVO piu'
    # piccolo del vecchio. Con un deck di 15 slide, un file di ancore di un deck da
    # 12 (slide 4..13) entrava e la sezione 3 ha stampato "delta +200s" e "+496s"
    # su un video verificato corretto. Confronto numerico non e' sufficiente.
    #
    # La trascrizione e' gia' caricata e le ancole 'slide N' sono deterministiche:
    # non serve cercare in giro un file che potrebbe essere di ieri.
    anchors = extract_slide_anchors(words, total_slides)
    print(
        f"[Verifica] Ancore ricalcolate dalla trascrizione: {len(anchors)}"
        f" su {total_slides} pagine."
    )


    # La timeline viene invece letta da cache (main.py la scrive a ogni run) e va
    # confrontata con il deck: e' l'unico dato che distingue "misura di questo
    # podcast" da "file di un altro materiale".
    _fuori_timeline = slide_di_altro_deck(timeline, total_slides)
    if _fuori_timeline:
        print(
            f"[Verifica] ATTENZIONE: {TIMELINE_FILE.name} contiene slide fuori dal deck "
            f"corrente ({sorted(set(_fuori_timeline))} su 1..{total_slides}): e' una "
            "cache di un altro podcast, la sua sezione 3 sarebbe falsa."
        )
        # Senza fermarsi qui, la sezione 1 indicizzava `slide_texts[s-1]` con un
        # numero fuori dal deck e moriva con IndexError prima di arrivare ai
        # controlli che servono. Non e' un incidente: e' un materiale non
        # verificabile, e il codice di uscita deve dirlo (2, come "non
        # verificabile", non 1 che significa "timeline cambiata").
        print("[Verifica] MATERIALE NON VERIFICABILE: timeline di un altro deck.")
        return 2

    # Segmenti reali: end = start della slide successiva, ultimo = fine audio
    starts = [float(s["start"]) for s in timeline]
    segs: list[dict] = []
    for i, s in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else AUDIO_DURATION
        segs.append({"slide": int(timeline[i]["slide"]), "start": s, "end": end})

    # ----------------------------------------------------------------------
    # Embedding
    # ----------------------------------------------------------------------
    model = _load_embed_model(
        DEFAULT_EMBEDDING_MODEL,
        DEFAULT_EMBEDDING_CACHE_DIR,
        alternate_name=DEFAULT_EMBEDDING_MODEL_ALTERNATE,
    )
    if model is None:
        print("ERRORE: modello embedding non caricabile.")
        return 1
    embed = _make_embed_fn(model)

    slide_clean = [_clean_slide_text(t) for t in slide_texts]
    slide_emb = embed(slide_clean)

    # Finestre globali da 4s (come il pipeline)
    windows = build_windows(words, AUDIO_DURATION, 4.0)
    win_texts = [w["text"] for w in windows if w["words"]]
    win_times = [w["start"] for w in windows if w["words"]]
    win_emb = embed(win_texts)  # (W, D)


    def seg_embedding(start: float, end: float) -> np.ndarray:
        idxs = [i for i, t in enumerate(win_times) if start <= t < end]
        if not idxs:
            vec = embed([_clean_slide_text(" ".join(w["word"] for w in words
                                                    if start <= float(w["start"]) < end))])[0]
            return np.asarray(vec, dtype=np.float32)
        return np.asarray(win_emb[idxs].mean(axis=0), dtype=np.float32)


    def seg_text(start: float, end: float) -> str:
        return " ".join(w["word"] for w in words if start <= float(w["start"]) < end)


    def word_end(w: dict, idx: int) -> float:
        """Fine parola: inizio della successiva, o inizio + stima durata media."""
        end = w.get("end")
        if end is not None:
            return float(end)
        if idx + 1 < len(words):
            return float(words[idx + 1]["start"])
        return float(w["start"]) + 0.4


    def keywords(text: str) -> set[str]:
        return set(re.findall(r"[a-zàèéìòù']+", text.lower())) - STOPWORDS_ITA


    def lex_f1(a: str, b: str) -> float:
        A, B = keywords(a), keywords(b)
        if not A or not B:
            return 0.0
        inter = A & B
        p = len(inter) / len(A)
        r = len(inter) / len(B)
        return 2 * p * r / (p + r) if p + r else 0.0


    # ----------------------------------------------------------------------
    # 1+2. Tabella segmenti: durata, sim, best, F1
    # ----------------------------------------------------------------------
    print("=" * 100)
    print("1. TIMELINE + ALLINEAMENTO AUDIO <-> SLIDE (embedding + z-score + F1 lessicale)")
    print("=" * 100)
    print(f"{'sl':>3} {'inizio':>8} {'fine':>8} {'dur':>7} | {'sim':>6} {'best':>4} "
          f"{'b-z':>6} {'rank':>4} {'F1':>5} | giudizio")
    print("-" * 100)
    # Nota: 'best' e' calcolato con lo z-score per-slide (come il pipeline):
    # la similarita' coseno grezza (colonna 'sim') non e' un giudizio di sync.

    n_best = 0
    n_weak = 0
    low_sim: list[tuple[int, float, float]] = []
    shown_sims: list[float] = []

    # Cosine grezza per ogni segmento (per le metriche informative), poi giudizio
    # del "best" con la STESSA normalizzazione del pipeline (z-score per-slide):
    # senza z-score la slide-riepilogo (similarita' uniformemente alta) vincerebbe
    # quasi ovunque sulla cosine grezza, producendo falsi disallineamenti.
    raw_rows: list[np.ndarray] = []
    tbl: list[dict] = []
    for seg in segs:
        s = seg["slide"]
        st, en = seg["start"], seg["end"]
        emb = seg_embedding(st, en)
        sims = emb @ slide_emb.T
        raw_rows.append(sims)
        tbl.append(
            {
                "slide": s,
                "start": st,
                "end": en,
                "dur": en - st,
                "shown": float(sims[s - 1]),
                "f1": lex_f1(seg_text(st, en), slide_texts[s - 1]),
            }
        )
        shown_sims.append(float(sims[s - 1]))

    seg_sims = np.stack(raw_rows) if raw_rows else np.zeros((0, len(slide_texts)))
    verdicts = segment_verdict(seg_sims, shown=[t["slide"] for t in tbl]) if tbl else []

    for i, (row, v) in enumerate(zip(tbl, verdicts, strict=True)):
        s, shown = row["slide"], row["shown"]
        best_slide = int(v["best"])
        best_z = float(v["best_z"])
        order = int(v["rank"])
        if shown < 0.10:
            n_weak += 1
            low_sim.append((s, shown, float(seg_sims[i].max())))
        is_best = best_slide == s
        if is_best:
            n_best += 1
            verdict = "OK (best)"
        elif order <= 3:
            verdict = f"OK~ (best={best_slide})"
        else:
            verdict = f"<-- slide {s} vs best {best_slide}"
        print(
            f"{s:>3} {row['start']:>8.1f} {row['end']:>8.1f} {row['dur']:>7.1f} | "
            f"{shown:>6.3f} {best_slide:>4} {best_z:>6.3f} {order:>4} {row['f1']:>5.3f} | {verdict}"
        )

    print("-" * 100)
    print(f"Segmenti in cui la slide mostrata E' la migliore per contenuto: {n_best}/{len(segs)}")
    print(f"Segmenti con similarita bassa (< 0.10): {n_weak} {low_sim}")

    # ----------------------------------------------------------------------
    # 3. Confini: taglio a meta parola / a meta frase
    # ----------------------------------------------------------------------
    print()
    print("=" * 100)
    print("2. CONFINI: tagli a meta parola o a meta frase")
    print("=" * 100)
    cuts_word = 0
    cuts_phrase = 0
    cuts_pause = 0
    # Tollera il rounding delle timeline salvate (main.py arrotonda a 3 decimali,
    # le parole Whisper hanno ~16us di precisione): un confine a <50ms dall'inizio
    # di una parola e' di fatto un taglio su confine di parola, non META-PAROLA.
    BOUNDARY_SNAP_TOL = 0.05
    boundaries = starts[1:]
    # Indici e timestamp pre-calcolati: il ciclo sotto interpola TUTTE le parole a
    # ogni confine, quindi rifare gli start/fine a ogni iterazione costava un giro
    # completo del vocabolario per confine (con 20k parole e 60 confini: 1.2M di
    # conversioni float inutili). Inoltre `words.index(before[-1])` era un doppio
    # difetto: cercare il dict nell'intera lista è O(n), e `list.index` restituisce
    # il PRIMO elemento uguale, non quello trovato — con due parole identiche
    # (whisper ripete spesso la stessa parola, e il fallback `_parse_transcript_raw`
    # non scrive il campo "end") l'indice restituito è quello sbagliato e `word_end`
    # legge la parola successiva del posto sbagliato, gonfiando `gap_before`.
    # Misurato: un confine a 2.2s dentro una parola veniva riportato come "pausa"
    # (gap 2.20s) invece di "a meta frase" (gap 0.20s), cioè i tagli difettosi
    # sparivano dal referto. Si lavora quindi con gli indici veri, non con la
    # ricerca del valore.
    word_indices = list(range(len(words)))
    word_starts = [float(w["start"]) for w in words]
    word_ends = [word_end(w, i) for i, w in enumerate(words)]
    for b in boundaries:
        # parola a cavallo del confine? (con tolleranza di snap su confine di parola)
        straddle = [
            w
            for i, w in enumerate(words)
            if word_starts[i] + BOUNDARY_SNAP_TOL < b < word_ends[i] - BOUNDARY_SNAP_TOL
        ]
        before_idx = [i for i in word_indices if word_ends[i] <= b]
        after_idx = [i for i in word_indices if word_starts[i] >= b]
        gap_before = b - word_ends[before_idx[-1]] if before_idx else 999.0
        gap_after = word_starts[after_idx[0]] - b if after_idx else 999.0
        # Un solo posto per il verdetto e per il contatore: prima il verdetto
        # era una catena di ternari e i contatori ripetevano la stessa
        # condizione, con il rischio di farli divergere.
        if straddle:
            kind = "META-PAROLA"
            cuts_word += 1
        elif min(gap_before, gap_after) >= WORD_GAP_CUT:
            kind = "pausa"
            cuts_pause += 1
        else:
            kind = "a meta frase"
            cuts_phrase += 1
        prev_txt = " ".join(words[i]["word"] for i in before_idx[-8:])
        next_txt = " ".join(words[i]["word"] for i in after_idx[:8])
        print(f"  confine {b:>8.1f}s : {kind:11s} | ...{prev_txt} | {next_txt}...")

    print(f"\nTagli a META PAROLA: {cuts_word} | a meta frase: {cuts_phrase} | su pausa naturale: {cuts_pause}")

    # ----------------------------------------------------------------------
    # 4. Ancore
    # ----------------------------------------------------------------------
    print()
    print("=" * 100)
    print("3. ANCORE: delta ancora dichiarata vs inizio segmento")
    print("=" * 100)
    if not anchors:
        # Meglio dichiararlo che lasciare una sezione vuota: una sezione muta sembra
        # uno strumento rotto, e il lettore non puo' distinguere "nessuna ancora
        # salvata" da "nessuna ancora perche' le ho scartate".
        print("  (nessuna ancora utilizzabile: non e' stato salvato alcun riferimento "
              "'slide N' di questa run)")
    for a_slide, a_time in sorted(anchors.items()):
        actual = next((s["start"] for s in segs if s["slide"] == a_slide), None)
        delta = (actual - a_time) if actual is not None else float("nan")
        # Una ancora puo' non avere un segmento corrispondente (slide mai mostrata,
        # o rimappata): `delta` e' gia' protetto, ma la riga va formattata senza
        # crashare, altrimenti lo strumento muore PRIMA delle sezioni 4 e 5, cioe'
        # proprio di quelle che servono a capire il video. Il caso e' reale: con un
        # rimap di ancore la slide dichiarata puo' non comparire nella timeline.
        if actual is None:
            print(
                f"  slide {a_slide:>2}: ancora {a_time:>8.1f}s | "
                f"nessun segmento con questa slide (slide non mostrata o rimappata)"
            )
            continue
        print(f"  slide {a_slide:>2}: ancora {a_time:>8.1f}s | inizio segmento {actual:>8.1f}s | delta {delta:>+6.2f}s")

    # ----------------------------------------------------------------------
    # 5. Frame estratti: cosa c'e davvero a schermo
    # ----------------------------------------------------------------------
    print()
    print("=" * 100)
    print("4. FRAME ESTRATTI (a meta segmento) vs SLIDE RENDERIZZATE (temp_slides)")
    print("=" * 100)

    FRAMES_DIR.mkdir(exist_ok=True)


    def _extract_frame(out: Path, t: float) -> None:
        """Estrae un frame dal video AL VOLO se assente o se il video e' piu'
        nuovo del frame (run precedente): la cache dei frame puo' contenere
        immagini di un video precedente con lo STESSO nome (stesso timestamp
        di confine e stessa slide), che produrrebbero falsi mismatch.
        """
        if out.exists() and out.stat().st_mtime >= VIDEO.stat().st_mtime:
            return
        # Stesso guard della pipeline (`video._extract_frame`): un ffmpeg fallito
        # che lascia un PNG parziale non e' un frame, e un frame parziale scambiato
        # per valido produceva un falso "il video mostra la slide 1". Scrittura
        # temporanea + os.replace, controllo del codice di uscita e timeout.
        fd, nome_tmp = tempfile.mkstemp(prefix=out.name + ".", suffix=".tmp.png", dir=out.parent)
        os.close(fd)
        tmp = Path(nome_tmp)
        try:
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{t:.3f}",
                    "-i",
                    str(VIDEO),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    str(tmp),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError(f"ffmpeg non ha estratto il frame a {t:.1f}s: {res.stderr.strip()}")
            os.replace(tmp, out)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            with suppress(OSError):
                tmp.unlink()
            # Un vecchio frame parziale non resti a fare da "prova".
            with suppress(OSError):
                out.unlink()
            raise


    def _estrai_in_blocco(richieste: list[tuple[float, Path]]) -> None:
        """Estrae tutti i frame mancanti con UNA invocazione di ffmpeg.

        Un ffmpeg per frame sono decine di processi e aperture del container: su
        un video da 15 minuti, secondi. I frame gia' in cache (piu' vecchi del
        video) si saltano, come prima: la cache puo' contenere immagini di un
        video precedente e produrrebbero falsi mismatch.
        """
        mancanti = [
            (t, out)
            for t, out in richieste
            if not (out.exists() and out.stat().st_mtime >= VIDEO.stat().st_mtime)
        ]
        if not mancanti:
            return
        if not _extract_frames_batch(
            VIDEO,
            [t for t, _ in mancanti],
            [out for _, out in mancanti],
        ):
            # Ripiego: uno per uno. Un frame non estraibile si salta (viene
            # contato come non verificato), non si lascia diventare una prova.
            for t, out in mancanti:
                with suppress(OSError, RuntimeError, subprocess.TimeoutExpired):
                    _extract_frame(out, t)


    def _build_slide_paths() -> list[Path]:
        """Reference delle slide COSI' COME SONO NEL VIDEO (con letterbox).

        Stessa normalizzazione di `video.frame_consistency_check`, riusata dalla
        funzione condivisa invece di reimplementata: i due strumenti devono dare lo
        stesso verdetto sugli stessi frame, o il riepilogo di `analysis_sync.py`
        contraddirrebbe l'esito che la pipeline ha gia' scritto nel report.

        Le reference stanno in una directory fuori da `FRAMES_DIR`, che deve
        contenere solo i frame estratti dal video. Restituisce una lista VUOTA se una
        slide non e' leggibile: il chiamante salta il confronto invece di produrre
        un referto inventato.
        """
        with tempfile.TemporaryDirectory(prefix="analysis_refs_") as tmp:
            # `_letterbox_references` restituisce SEMPRE una lista: per una slide
            # illeggibile mette un PNG nero. Il vecchio controllo `if built is None`
            # era quindi codice morto, e il confronto contro un reference nero
            # produceva falsi mismatch invece di saltare la slide come fa la
            # pipeline (che usa `unreadable_out`).
            unreadable_idx: list[int] = []
            built = _letterbox_references(
                [str(sf) for sf in slide_files], Path(tmp), unreadable_out=unreadable_idx
            )
            if unreadable_idx:
                return []
            # La temporanea muore con il `with`: i PNG servono ancora, quindi si
            # copiano in una directory che sopravvive allo script.
            dest = FRAMES_DIR.parent / ".analysis_refs"
            if dest.exists():
                for stale in dest.glob("ref_*.png"):
                    with suppress(OSError):
                        stale.unlink()
            dest.mkdir(parents=True, exist_ok=True)
            out: list[Path] = []
            for src in built:
                target = dest / src.name
                shutil.copyfile(src, target)
                out.append(target)
            return out


    def _slide_matrix() -> np.ndarray:
        """Matrice (slide, 64*64) dei vettori delle slide, gia' normalizzati.

        Stessa ottimizzazione di `video._reference_matrix`: si legge ogni slide una
        volta sola e ogni frame si confronta con un prodotto matriciale, invece di
        riaprire e riconvertire ogni slide a ogni frame.

        Le reference sono le slide COSI' COME SONO NEL VIDEO, cioe' con lo stesso
        letterbox che applica l'encoder: `_letterbox_references` e' la funzione
        condivisa che lo garantisce. Prima questo script confrontava il frame (con
        le barre nere) contro il PNG originale (senza): su un deck con rapporti
        diversi — una 4:3, una pagina verticale, una tabella larga — la similarita'
        crollava sotto soglia e ogni segmento finiva fra i falsi mismatch. Misurato
        su una slide 4:3 in un deck 16:9: 0.537 (falso mismatch) contro 1.000 di
        `video.frame_consistency_check`, che applica il letterbox. Non e' solo un
        falso allarme: con la riparazione automatica attiva il confine viene
        spostato su rumore, cioe' una timeline buona viene corrotta.

        Una slide illeggibile o uniforme diventa una riga di zeri -> 0.0.
        """
        return _reference_matrix(slide_paths)


    def _frame_sims(out: Path, slide_matrix: np.ndarray) -> np.ndarray:
        """Coseno di un frame contro tutte le slide normalizzate (stesso metro di
        `video.frame_consistency_check`, così i due strumenti non divergono)."""
        return _similarities(out, slide_matrix)


    # Le slide vengono normalizzate con lo stesso letterbox dell'encoder: senza,
    # un deck con rapporti misti produce falsi mismatch (vedi _build_slide_paths).
    # Lista vuota = slide non leggibili: si salta il confronto, senza inventare un
    # referto. E` anche la forma che mypy riesce a restringere.
    slide_paths = _build_slide_paths()
    if not slide_paths:
        print("AVVISO: slide non leggibili: confronto frame-vs-slide saltato.")
    SLIDE_MATRIX = _slide_matrix()

    frame_ok = 0
    frame_esaminati = 0
    mismatches: list[tuple[int, int, float]] = []
    _richieste_frame: list[tuple[float, Path]] = []
    for i, seg in enumerate(segs if slide_paths else []):
        s = seg["slide"]
        t = (seg["start"] + seg["end"]) / 2
        out = FRAMES_DIR / f"seg{i:02d}_t{t:07.1f}_slide{s:02d}.png"
        _richieste_frame.append((t, out))
    # Tutti i frame in una invocazione sola (vedi `_estrai_in_blocco`).
    _estrai_in_blocco(_richieste_frame)
    for i, seg in enumerate(segs if slide_paths else []):
        s = seg["slide"]
        t = (seg["start"] + seg["end"]) / 2
        out = FRAMES_DIR / f"seg{i:02d}_t{t:07.1f}_slide{s:02d}.png"
        if not out.exists() or out.stat().st_size == 0:
            # Nessun frame: non si puo' dire nulla, quindi non si inventa uno
            # "slide 1" dall'argmax di un vettore di zeri.
            print(f"  seg {i:>2} (slide {s:>2}, t={t:>7.1f}s): frame non estratto — saltato")
            continue
        frame_esaminati += 1
        sims_img = _frame_sims(out, SLIDE_MATRIX)
        best_img = int(np.argmax(sims_img)) + 1
        best_sim_img = max(sims_img)
        ok = best_img == s and best_sim_img >= 0.85
        if ok:
            frame_ok += 1
        else:
            mismatches.append((s, best_img, best_sim_img))
        flag = "OK" if best_img == s else f"<-- VIDEO mostra slide {best_img}?"
        print(
            f"  seg {i:>2} (slide {s:>2}, t={t:>7.1f}s): "
            f"frame vs slide {best_img:>2} (sim {best_sim_img:.3f}) {flag}"
        )

    print(f"\nFrame coerenti con la timeline: {frame_ok}/{frame_esaminati}")
    if mismatches:
        print("DISCREPANZE:", mismatches)

    # ----------------------------------------------------------------------
    # 6. Confini: frame subito dopo ogni taglio -> slide successiva
    # ----------------------------------------------------------------------
    print()
    print("=" * 100)
    print("5. CONFINI: frame subito dopo ogni taglio (attesa slide N+1)")
    print("=" * 100)
    # I confini qui provengono da `timeline_finale.json`: la timeline FINALE
    # validata, non quella grezza pre-raffinamento. Un confine segnalato come
    # disallineato NON e' piu' un effetto atteso del raffinamento: e' un dato da
    # guardare davvero.
    boundary_ok = 0
    boundary_esaminati = 0
    _richieste_confine: list[tuple[float, Path]] = []
    for i, seg in enumerate(segs[1:] if slide_paths else [], start=1):
        s = seg["slide"]
        t = seg["start"] + 1.0  # 1s dopo il taglio
        if t >= AUDIO_DURATION:
            continue
        out = FRAMES_DIR / f"bnd{i:02d}_t{t:07.1f}_slide{s:02d}.png"
        _richieste_confine.append((t, out))
    _estrai_in_blocco(_richieste_confine)
    for i, seg in enumerate(segs[1:] if slide_paths else [], start=1):
        s = seg["slide"]
        t = seg["start"] + 1.0  # 1s dopo il taglio
        if t >= AUDIO_DURATION:
            continue
        out = FRAMES_DIR / f"bnd{i:02d}_t{t:07.1f}_slide{s:02d}.png"
        if not out.exists() or out.stat().st_size == 0:
            print(f"  confine {i}->{s}: frame non estratto — saltato")
            continue
        boundary_esaminati += 1
        sims_img = _frame_sims(out, SLIDE_MATRIX)
        best_img = int(np.argmax(sims_img)) + 1
        best_sim_img = max(sims_img)
        ok = best_img == s and best_sim_img >= 0.85
        if ok:
            boundary_ok += 1
        flag = "OK" if ok else f"<-- mostra slide {best_img}?"
        print(
            f"  confine {i}->{s} a {seg['start']:>7.1f}s: frame @{t:>7.1f}s "
            f"-> slide {best_img:>2} (sim {best_sim_img:.3f}) {flag}"
        )

    print(f"\nConfini coerenti con la timeline: {boundary_ok}/{boundary_esaminati}")

    # ----------------------------------------------------------------------
    # Riepilogo
    # ----------------------------------------------------------------------
    print()
    print("=" * 100)
    print("RIEPILOGO")
    print("=" * 100)
    durs = [s["end"] - s["start"] for s in segs]
    print(
        f"Slide totali: {total_slides} | segmenti: {len(segs)} | "
        f"tutti mostrati: {len({s['slide'] for s in segs}) == total_slides}"
    )
    print(
        f"Durata media {np.mean(durs):.1f}s | min {min(durs):.1f}s "
        f"(slide {int(segs[int(np.argmin(durs))]['slide'])}) | max {max(durs):.1f}s"
    )
    short = [(int(s["slide"]), round(s["end"] - s["start"], 1)) for s in segs if s["end"] - s["start"] < 15.0]
    print(f"Segmenti corti (<15s): {short or 'nessuno'}")
    print(f"Similarita media slide mostrata: {np.mean(shown_sims):.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
