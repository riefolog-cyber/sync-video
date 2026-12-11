#!/usr/bin/env python3
"""Riepilogo leggibile di una lezione, accanto al video.

Il referto tecnico (`sync_report.json`) vive nella cache ed e' pensato per gli
strumenti (`analysis_sync.py`, `--review`). Chi produce una lezione vuole una
pagina da leggere: quante pagine, con quante ancore, la sezione piu' corta e
cosa conviene guardare a mano.

Due renderer, una sola derivazione (`_dati`): `riepilogo.md` (testo, il
contratto letto da test e `--solo-riepilogo`) e `riepilogo.html` (la pagina
web autoconsistente, con l'anello dei confini misurati, la riga di tempo e la
verifica del video). Stanno entrambi nella cartella del video: una cartella =
una lezione, quindi non serve un nome per lezione.
"""

from __future__ import annotations

import html
import json
import math
import time
from pathlib import Path
from typing import Any, NamedTuple, cast

from config import atomic_write_text, log
from pipeline_report import TempiPerFase, format_time


def _intero_sicuro(valore: object) -> int:
    """Un valore sporco nel report non deve cancellare l'intero riepilogo.

    `json.loads` accetta `Infinity`, e `int(float("inf"))` solleva
    OverflowError: va catturato insieme a TypeError/ValueError.
    """
    try:
        return int(cast("str | int | float", valore))
    except (TypeError, ValueError, OverflowError):
        return 0


def _float_sicuro(valore: object) -> float:
    """Come `_intero_sicuro`, per i secondi dei segmenti e dei dubbi.

    `float("Infinity")` non solleva: restituisce inf, che poi `format_time`
    stampa come "inf" o solleva. Un valore non finito e' sporco quanto una
    stringa, quindi va scartato qui.
    """
    try:
        numero = float(cast("str | int | float", valore))
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return numero if math.isfinite(numero) else 0.0


def _numeri(segmenti: list[dict[str, Any]]) -> tuple[int, float, float, dict[str, Any]]:
    """Pagine, durata totale, durata minima e il segmento piu' corto."""
    pagine = len(segmenti)
    if not pagine:
        return 0, 0.0, 0.0, {}
    totale = max(_float_sicuro(seg.get("end")) for seg in segmenti)
    corto = min(segmenti, key=lambda s: _float_sicuro(s.get("duration")))
    return pagine, totale, _float_sicuro(corto.get("duration")), corto


def _lista_sicura(valore: object) -> list[Any]:
    """Una lista, anche se il report e' stato scritto a mano con un numero.

    `or []` non protegge da valori truthy non iterabili (5, 1.5, True): il
    `TypeError` successivo faceva sparire l'intero riepilogo.
    """
    return list(valore) if isinstance(valore, (list, tuple)) else []


def _tutte_ancorate(anchors: object) -> bool:
    """Stessa regola di `main._all_transitions_anchored`, senza importare main.

    Se ogni cambio di slide e' stato pronunciato, la coda senza parlato e' solo
    musica/intro: i confini sono verificabili dalle ancore e non e' un dubbio.
    """
    if not isinstance(anchors, dict):
        return False
    # Stessa regola di `main._all_transitions_anchored`, inclusi i tipi
    # accettati (solo `list`) e la conversione sicura: un report può contenere
    # `Infinity` (json.loads lo accetta) e `int(inf)` solleva OverflowError.
    anchored = _intero_sicuro(anchors.get("anchored") or 0)
    transitions = _intero_sicuro(anchors.get("transitions") or 0)
    elencate = anchors.get("unanchored_slides")
    senza = elencate if isinstance(elencate, list) else []
    return transitions > 0 and anchored >= transitions and not senza


def _dubbi(anchors: dict[str, Any]) -> list[str]:
    """I confini in cui l'annuncio e il video non coincidono."""
    righe: list[str] = []
    for item in _lista_sicura(anchors.get("mentions_off")):
        if not isinstance(item, dict):
            continue
        slide = _intero_sicuro(item.get("slide"))
        mention = _float_sicuro(item.get("mention"))
        declared = _float_sicuro(item.get("declared"))
        if mention == declared:
            continue  # non e' un dubbio: annuncio e video coincidono
        verso = "in ritardo" if mention < declared else "in anticipo"
        riga = (
            f"- slide {slide}: annunciata a {format_time(mention)} ma mostrata da "
            f"{format_time(declared)} — il video è {verso} sull'annuncio"
        )
        if item.get("preview"):
            riga += f" (anteprima: {item['preview']})"
        righe.append(riga)
    return righe


def _data_lezione(output_path: Path) -> str:
    """Il giorno in cui la lezione e' stata prodotta (mtime del video)."""
    try:
        return time.strftime("%d/%m/%Y", time.localtime(output_path.stat().st_mtime))
    except OSError:
        return ""


def _testo_stato(motivo: str, dry_run: bool, video_presente: bool) -> str:
    """Lo stato in una riga, senza markdown: lo usano il foglio e la pagina."""
    if motivo:
        return "❌ run interrotta — vedi «Cosa guardare a mano»"
    if dry_run:
        return "🧪 dry-run — nessun video generato"
    if not video_presente:
        return "⚠️ video assente dalla cartella"
    return "✅ video generato"


def _badge_stato(motivo: str, dry_run: bool, video_presente: bool) -> str:
    """La riga di stato del foglio markdown: `**Stato:** …`.

    Prima lo stato andava dedotto dalla tabella (la riga "Esito" o "Video"):
    un dry-run senza quelle righe sembrava una run riuscita. Ora c'e' una riga
    sola che lo dice, e l'emoji la rende riconoscibile a colpo d'occhio.
    """
    return "**Stato:** " + _testo_stato(motivo, dry_run, video_presente)


def _etichetta_motivo(motivo: str) -> str:
    """La causa di un abort in parole leggibili (una sola mappa, due renderer)."""
    return {
        "audio_sostituito_durante_la_run": "interrotto: podcast sostituito durante la run",
        "trascrizione_troncata": "interrotto: trascrizione incompleta",
        "allineamento_sospetto": "interrotto: allineamento sospetto",
        "prima_sezione_disallineata": "interrotto: prima sezione disallineata",
        "encoding_fallito": "interrotto: generazione del video fallita",
        "verifica_frame_incompleta": "interrotto: verifica frame incompleta (video generato, non certificato)",
        "verifica_frame_fallita": "interrotto: verifica frame fallita (video generato, non certificato)",
    }.get(motivo, f"interrotto: {motivo}")


def _cosa_guardare(
    pagine: int, anchors: dict[str, Any], notes: dict[str, Any]
) -> list[str]:
    """Le righe di "Cosa guardare a mano": le STESSE per markdown e HTML.

    Stava dentro `riepilogo_markdown`; la pagina HTML mostra la stessa lista,
    e due copie della logica sarebbero derivate al primo ritocco. Le frasi
    sono quelle fissate dai test: cambiarle qui le cambia in entrambi i fogli.
    """
    dubbi = _dubbi(anchors)
    coda = notes.get("coda_senza_parole")
    coda_secondi = _float_sicuro(coda)
    if coda_secondi > 60 and not _tutte_ancorate(anchors):
        dubbi = [
            f"Il testo si ferma {format_time(coda_secondi)} prima della fine dell'audio: "
            "gli ultimi confini non sono verificabili col parlato.",
            *dubbi,
        ]
    if pagine <= 1:
        # Con una pagina sola non esistono confini, ma la trascrizione può
        # essere troncata: in quel caso c'e' COMUNQUE qualcosa da controllare.
        if dubbi:
            return dubbi
        if pagine == 0:
            return ["Nessuna pagina: nessun confine da controllare."]
        return ["Una sola pagina: non c'è nessun confine da controllare."]
    if dubbi:
        return dubbi
    transitions = _intero_sicuro(anchors.get("transitions") or 0)
    anchored = _intero_sicuro(anchors.get("anchored") or 0)
    if transitions and anchored >= transitions:
        return ["Niente: tutti i confini sono quelli annunciati a voce."]
    if transitions:
        return ["Alcuni confini sono stimati dal contenuto (vedi le pagine senza annuncio)."]
    return ["Alcuni confini sono stimati dal contenuto."]


_CSS_RIEPILOGO = """
:root {
  color-scheme: dark light;
  --bg: #0b1220; --pannello: #111a2e; --bordo: #223050;
  --testo: #e6edf7; --tenue: #93a4bf;
  --accento: #38bdf8; --ok: #34d399; --attesa: #fbbf24; --ko: #f87171; --prova: #a78bfa;
  --ancora: #38bdf8; --stimata: #3f5170;
  --raggio: 14px;
  --ombra: 0 8px 24px rgba(0, 0, 0, .28);
}
@media (prefers-color-scheme: light) {
  :root {
    --bg: #f6f8fb; --pannello: #ffffff; --bordo: #dde5f0;
    --testo: #0f172a; --tenue: #5b6b84;
    --stimata: #cbd5e1;
    --ombra: 0 8px 24px rgba(15, 23, 42, .08);
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--testo);
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, sans-serif;
  -webkit-font-smoothing: antialiased; }
main { max-width: 960px; margin: 0 auto; padding: 40px 24px 72px; }
h1 { font-size: clamp(1.7rem, 4vw, 2.5rem); line-height: 1.15; margin: 0 0 10px; letter-spacing: -.02em; }
h2 { font-size: .82rem; letter-spacing: .12em; text-transform: uppercase; color: var(--tenue);
  margin: 40px 0 14px; }
code { font: .9em ui-monospace, SFMono-Regular, Consolas, monospace;
  background: rgba(148, 163, 184, .16); padding: .1em .4em; border-radius: 6px; }
.occhiello { margin: 0 0 8px; color: var(--accento); font-size: .76rem;
  letter-spacing: .16em; text-transform: uppercase; font-weight: 700; }
.sorgenti { margin: 0 0 16px; color: var(--tenue); }
.stato { display: inline-block; margin: 0; padding: .38rem .85rem; border-radius: 999px;
  font-weight: 600; font-size: .92rem; border: 1px solid; }
.stato.ok { color: var(--ok); background: rgba(52, 211, 153, .12); border-color: rgba(52, 211, 153, .45); }
.stato.prova { color: var(--prova); background: rgba(167, 139, 250, .12); border-color: rgba(167, 139, 250, .45); }
.stato.manca { color: var(--attesa); background: rgba(251, 191, 36, .12); border-color: rgba(251, 191, 36, .45); }
.stato.ko { color: var(--ko); background: rgba(248, 113, 113, .12); border-color: rgba(248, 113, 113, .45); }
.meta { margin: 14px 0 0; color: var(--tenue); font-size: .92rem; }
.kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-top: 26px; }
.scheda { background: var(--pannello); border: 1px solid var(--bordo); border-radius: var(--raggio);
  padding: 14px 16px; box-shadow: var(--ombra); }
.scheda .etichetta { display: block; color: var(--tenue); font-size: .78rem;
  letter-spacing: .06em; text-transform: uppercase; }
.scheda .valore { display: block; margin-top: 4px; font-size: 1.45rem; font-weight: 700; letter-spacing: -.01em; }
.timeline { display: flex; gap: 2px; height: 52px; padding: 0; margin: 0;
  border: 1px solid var(--bordo); border-radius: 10px; overflow: hidden; background: var(--pannello); }
.segmento { display: flex; align-items: center; justify-content: center; min-width: 2px;
  overflow: hidden; font-size: .7rem; font-weight: 700; color: #04121f; background: var(--ancora); }
.segmento.stimata { background: var(--stimata); color: var(--testo); }
.legenda-timeline { display: flex; gap: 18px; margin: 10px 0 0; color: var(--tenue); font-size: .85rem; }
.chiave { display: inline-block; width: 12px; height: 12px; border-radius: 3px;
  margin-right: 6px; vertical-align: -1px; }
.chiave.ancora { background: var(--ancora); }
.chiave.stimata { background: var(--stimata); }
.dubbi { margin: 0; padding-left: 20px; }
.dubbi li { margin: 6px 0; }
.dubbi.nessuno { list-style: none; padding-left: 0; color: var(--ok); }
.tempi { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }
.tempi li { display: grid; grid-template-columns: 130px 1fr 70px; align-items: center; gap: 12px; }
.tempi .barra { height: 9px; border-radius: 999px; background: linear-gradient(90deg, var(--accento), var(--prova)); }
.tempi .cifra { text-align: right; color: var(--tenue); font-variant-numeric: tabular-nums; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 0; padding: 0; list-style: none; }
.chips li { background: var(--pannello); border: 1px solid var(--bordo); border-radius: 999px;
  padding: .28rem .7rem; font-size: .86rem; }
footer { margin-top: 44px; padding-top: 18px; border-top: 1px solid var(--bordo);
  color: var(--tenue); font-size: .86rem; }
footer p { margin: 6px 0; }
/* --- restyling batch 114: hero, navigazione, anello, marker --- */
body { background:
  radial-gradient(1100px 520px at 10% -10%, rgba(56, 189, 248, .14), transparent 60%),
  radial-gradient(900px 500px at 95% -5%, rgba(129, 140, 248, .12), transparent 55%), var(--bg); }
main { max-width: 1000px; }
h1 { font-size: clamp(1.8rem, 4.4vw, 2.7rem); line-height: 1.1; letter-spacing: -.025em; }
h2 { display: flex; align-items: center; gap: 10px; margin: 0 0 16px; }
h2::after { content: ""; flex: 1; height: 1px; background: var(--bordo); }
.hero { display: grid; grid-template-columns: 1fr auto; gap: 26px; align-items: start; }
@media (max-width: 640px) { .hero { grid-template-columns: 1fr; } }
.sintesi { margin: 0; color: var(--tenue); }
.sintesi b { color: var(--testo); }
.nav { position: sticky; top: 0; z-index: 5; display: flex; gap: 8px; flex-wrap: wrap;
  margin: 24px 0 6px; padding: 10px 0; background: linear-gradient(var(--bg) 72%, transparent); }
.nav a { color: var(--tenue); text-decoration: none; font-size: .84rem; font-weight: 600;
  padding: .3rem .7rem; border: 1px solid var(--bordo); border-radius: 999px; background: var(--pannello); }
.nav a:hover { color: var(--testo); border-color: var(--bordo2, var(--bordo)); }
section { margin-top: 30px; }
.blocco { background: var(--pannello); border: 1px solid var(--bordo);
  border-radius: var(--raggio); padding: 22px 24px; box-shadow: var(--ombra); }
.scheda { position: relative; overflow: hidden; }
.scheda::before { content: ""; position: absolute; inset: 0 auto 0 0; width: 3px;
  background: linear-gradient(var(--accento), #818cf8); opacity: .6; }
.salute { display: grid; grid-template-columns: auto 1fr; gap: 26px; align-items: center; }
@media (max-width: 560px) { .salute { grid-template-columns: 1fr; } }
.anello { width: 124px; height: 124px; border-radius: 50%; position: relative; display: grid; place-items: center;
  background: conic-gradient(var(--ok) calc(var(--pct) * 1%), var(--bordo) 0); }
.anello::before { content: ""; position: absolute; inset: 13px; border-radius: 50%; background: var(--pannello); }
.anello strong { position: relative; font-size: 1.35rem; font-weight: 800; letter-spacing: -.03em; }
.salute p { margin: 0 0 6px; }
.salute .nota, .frame .nota { color: var(--tenue); font-size: .9rem; margin: 0; }
.frame { margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--bordo); }
.frame.nudo { margin-top: 0; padding-top: 0; border-top: 0; }
.barra-frame { height: 8px; border-radius: 999px; background: var(--bordo); overflow: hidden; margin: 8px 0 6px; }
.barra-frame i { display: block; height: 100%; border-radius: 999px; background: var(--ok); }
.timeline { position: relative; height: 58px; border-radius: 12px; }
.segmento.verdetto-disallineata { outline: 2px solid var(--ko); outline-offset: -2px; }
.segmento.verdetto-incerto { outline: 2px solid var(--attesa); outline-offset: -2px; }
.marker { position: absolute; top: 0; bottom: 0; width: 2px; background: var(--attesa); opacity: .85; }
.scarto { position: absolute; top: 4px; height: 4px; border-radius: 2px; background: var(--ko); opacity: .8; }
.asse { display: flex; justify-content: space-between; margin-top: 8px; color: var(--tenue);
  font-size: .76rem; font-variant-numeric: tabular-nums; }
.chiave.ko { background: transparent; box-shadow: inset 0 0 0 2px var(--ko); }
.chiave.attesa { background: transparent; box-shadow: inset 0 0 0 2px var(--attesa); }
.dubbi li { margin: 8px 0; }
.dubbi.nessuno { font-weight: 600; }
@media print {
  @page { margin: 16mm; }
  body { background: #fff; color: #000; }
  .nav { display: none; }
  .blocco, .scheda, .timeline, .chips li { box-shadow: none; }
  section { break-inside: avoid; }
}
"""


def _esc(valore: object) -> str:
    """Testo sicuro per HTML e per gli attributi.

    Il report contiene nomi di file scelti dall'utente: senza escape, un file
    chiamato `<img onerror=...>.pdf` inietterebbe markup nella pagina.
    """
    return html.escape(str(valore), quote=True)


def _stato_css(motivo: str, dry_run: bool, video_presente: bool) -> str:
    """La classe CSS dello stato: le stesse quattro situazioni del badge."""
    if motivo:
        return "ko"
    if dry_run:
        return "prova"
    if not video_presente:
        return "manca"
    return "ok"


def _nav(voci: list[tuple[str, str]]) -> str:
    """Le pillole di navigazione: solo per le sezioni che esistono davvero."""
    if not voci:
        return ""
    link = "".join(f'<a href="#{_esc(ancora)}">{_esc(testo)}</a>' for ancora, testo in voci)
    return f'<nav class="nav" aria-label="Sezioni">{link}</nav>'


def _orologio(secondi: float) -> str:
    """mm:ss per l'asse della riga di tempo (format_time dice "0s", qui serve 0:00)."""
    minuti = int(secondi // 60)
    return f"{minuti}:{int(secondi % 60):02d}"


def _salute(transitions: int, anchored: int, frame_check: object) -> str:
    """Il pannello "quanto e' misurato": anello delle ancore + verifica del video."""
    pezzi: list[str] = []
    if transitions:
        percentuale = round(anchored / transitions * 100)
        pezzi.append(
            f'<div class="anello" style="--pct:{percentuale}" role="img" '
            f'aria-label="{anchored} confini su {transitions} misurati a voce">'
            f"<strong>{anchored}/{transitions}</strong></div>"
        )
        pezzi.append(
            "<div><p><strong>Confini misurati a voce</strong></p>"
            f'<p class="nota">{transitions - anchored} su {transitions} sono stimati dal '
            "contenuto: nella riga di tempo sono grigi.</p></div>"
        )
    corpo = f'<div class="salute">{"".join(pezzi)}</div>' if pezzi else ""

    if isinstance(frame_check, dict) and _intero_sicuro(frame_check.get("checked")):
        controllati = _intero_sicuro(frame_check.get("checked"))
        coerenti = _intero_sicuro(frame_check.get("coherent"))
        percentuale = round(coerenti / controllati * 100)
        brutti = frame_check.get("mismatches")
        quanti = len(brutti) if isinstance(brutti, (list, tuple)) else 0
        nota = "Ogni slide a schermo e' quella dichiarata dalla timeline."
        if quanti:
            nota = (
                f"{quanti} segmenti non corrispondono alla slide dichiarata: i frame sono "
                "in .analysis_frames/, da guardare a occhio."
            )
        corpo += (
            f'<div class="{"frame" if pezzi else "frame nudo"}"><p><strong>Verifica del video</strong> — '
            f"{coerenti} su {controllati} frame coerenti</p>"
            f'<div class="barra-frame"><i style="width:{percentuale}%"></i></div>'
            f'<p class="nota">{_esc(nota)}</p></div>'
        )
    if not corpo:
        return ""
    return f'<section id="salute" class="blocco"><h2>Quanto e\' misurato</h2>{corpo}</section>'


def _timeline(
    segmenti: list[dict[str, Any]],
    senza: list[int],
    mentions_off: object,
    totale: float,
) -> str:
    """La riga di tempo: barre proporzionali, tacche degli annunci, asse dei minuti."""
    if not segmenti:
        return ""
    durata_totale = totale or 1.0
    barre: list[str] = []
    for segmento in segmenti:
        numero = _intero_sicuro(segmento.get("slide"))
        inizio = _float_sicuro(segmento.get("start"))
        fine = _float_sicuro(segmento.get("end"))
        durata = max(0.0, fine - inizio)
        classi = "stimata" if numero in senza else "ancora"
        verdetto = segmento.get("verdict")
        if verdetto in {"disallineata", "incerto"}:
            classi += f" verdetto-{verdetto}"
        descrizione = (
            f"Slide {numero} · {format_time(inizio)} → {format_time(fine)} "
            f"({format_time(durata)})"
        )
        # Il numero dentro la barra solo se ci sta: su 15 slide una da 3s
        # sarebbe una macchia illeggibile.
        etichetta = f"<span>{numero}</span>" if durata / durata_totale >= 0.05 else ""
        barre.append(
            f'<div class="segmento {classi}" style="flex:{durata:.3f}" '
            f'title="{_esc(descrizione)}">{etichetta}</div>'
        )
    tacche: list[str] = []
    for item in _lista_sicura(mentions_off):
        if not isinstance(item, dict):
            continue
        numero = _intero_sicuro(item.get("slide"))
        annuncio = _float_sicuro(item.get("mention"))
        mostrato = _float_sicuro(item.get("declared"))
        if annuncio == mostrato:
            continue
        inizio = min(annuncio, mostrato) / durata_totale * 100
        larghezza = abs(mostrato - annuncio) / durata_totale * 100
        descrizione = (
            f"Slide {numero}: annunciata a {format_time(annuncio)}, "
            f"mostrata da {format_time(mostrato)}"
        )
        tacche.append(
            f'<span class="scarto" style="left:{inizio:.2f}%;width:{larghezza:.2f}%" '
            f'title="{_esc(descrizione)}"></span>'
            f'<span class="marker" style="left:{inizio:.2f}%" title="{_esc(descrizione)}"></span>'
        )
    asse = "".join(
        f"<span>{_orologio(durata_totale * frazione)}</span>"
        for frazione in (0.0, 0.25, 0.5, 0.75, 1.0)
    )
    return (
        '<section id="tempo" class="blocco"><h2>La lezione in una riga di tempo</h2>'
        '<div class="timeline" role="img" aria-label="Sequenza delle slide e loro durata">'
        + "".join(barre) + "".join(tacche) + "</div>"
        f'<div class="asse">{asse}</div>'
        '<p class="legenda-timeline">'
        '<span><span class="chiave ancora"></span>annunciata a voce</span>'
        '<span><span class="chiave stimata"></span>stimata dal contenuto</span>'
        '<span><span class="chiave ko"></span>disallineata</span>'
        '<span><span class="chiave attesa"></span>incerta</span>'
        "</p></section>"
    )


class DatiFoglio(NamedTuple):
    """I numeri che il foglio (markdown) e la pagina (HTML) devono dire uguali.

    Erano calcolati due volte, uno per renderer: bastava un ritocco a uno dei
    due per far raccontare al foglio e alla pagina due cose diverse. Qui la
    derivazione e' una sola; i renderer cambiano solo il modo di scriverla.
    """

    segmenti: list[dict[str, Any]]
    anchors: dict[str, Any]
    notes: dict[str, Any]
    motivo: str
    dry_run: bool
    pagine: int
    totale: float
    minima: float
    corto: dict[str, Any]
    media: float
    transitions: int
    anchored: int
    senza: list[int]
    frame_check: object
    mentions_off: object


def _dati(report: dict[str, object], dry_run: bool) -> DatiFoglio:
    """Deriva dai dati grezzi tutto cio' che serve a scrivere un riepilogo."""
    segmenti = [s for s in _lista_sicura(report.get("segments")) if isinstance(s, dict)]
    anchors_grezzi = report.get("anchors")
    anchors: dict[str, Any] = anchors_grezzi if isinstance(anchors_grezzi, dict) else {}
    # ATTENZIONE: `_build_sync_report` fa `report.update(notes)`, quindi nel
    # report VERO le note (tempi, sorgenti, ripresa) stanno in cima, non sotto
    # "notes". Cercarle solo annidate rendeva invisibili i tempi nei riepiloghi
    # reali (i test passavano perché il report finto era annidato). Si parte
    # dall'annidata e si sovrappongono i campi veri, che sono autorevoli.
    notes: dict[str, Any] = dict(report)
    annidate = report.get("notes")
    if isinstance(annidate, dict):
        notes = {**annidate, **notes}
    # Un abort per audio sostituito / trascrizione troncata NON e' un dry-run:
    # dirlo nel riepilogo e' importante quanto non generare il video.
    motivo = str(report.get("motivo_interruzione") or "").strip()
    if motivo:
        dry_run = False
    pagine, totale, minima, corto = _numeri(segmenti)
    return DatiFoglio(
        segmenti=segmenti,
        anchors=anchors,
        notes=notes,
        motivo=motivo,
        dry_run=dry_run,
        pagine=pagine,
        totale=totale,
        minima=minima,
        corto=corto,
        media=totale / pagine if pagine else 0.0,
        transitions=_intero_sicuro(anchors.get("transitions") or 0),
        anchored=_intero_sicuro(anchors.get("anchored") or 0),
        senza=sorted(_intero_sicuro(s) for s in _lista_sicura(anchors.get("unanchored_slides"))),
        frame_check=report.get("frame_check"),
        mentions_off=anchors.get("mentions_off"),
    )


def riepilogo_html(
    report: dict[str, object],
    nome_video: str = "",
    data: str = "",
    dry_run: bool = False,
    video_presente: bool = True,
) -> str:
    """La pagina HTML del riepilogo: stessa sostanza del markdown, in una UI.

    Perche' un file HTML e non un'applicazione: la pipeline e' un CLI, e il
    foglio si guarda accanto al video. La pagina e' AUTOCONSISTENTE (nessun
    font, script o immagine esterna: si apre offline, anche da una chiavetta),
    segue il tema chiaro/scuro di sistema e stampa bene. Ogni valore che
    arriva dal report passa da ``html.escape``.
    """
    (
        segmenti,
        anchors,
        notes,
        motivo,
        dry_run,
        pagine,
        totale,
        minima,
        corto,
        media,
        transitions,
        anchored,
        senza,
        frame_check,
        mentions_off,
    ) = _dati(report, dry_run)
    stato = _stato_css(motivo, dry_run, video_presente)

    schede: list[tuple[str, str]] = [("Pagine", str(pagine)), ("Parlato", format_time(totale))]
    if pagine:
        schede.append(("Durata media", format_time(media)))
        schede.append(
            ("Pagina più breve", f"{_intero_sicuro(corto.get('slide'))} · {format_time(minima)}")
        )
    if transitions:
        schede.append(("Ancore usate", f"{anchored} su {transitions}"))
        schede.append(("Pagine senza annuncio", ", ".join(str(s) for s in senza) or "nessuna"))
    dpi = notes.get("dpi_effettivo")
    if dpi:
        schede.append(("DPI effettivo", str(_intero_sicuro(dpi))))
    ripresa = notes.get("ripresa_da")
    if ripresa:
        schede.append(("Trascrizione ripresa", format_time(_float_sicuro(ripresa))))
    schede_html = "\n".join(
        f'<div class="scheda"><span class="etichetta">{_esc(etichetta)}</span>'
        f'<span class="valore">{_esc(valore)}</span></div>'
        for etichetta, valore in schede
    )

    # Timeline: barre proporzionali, tacche degli annunci e asse dei minuti.
    timeline = _timeline(segmenti, senza, mentions_off, totale)

    # Tempi: barra proporzionale alla fase piu' lenta.
    tempi_html = ""
    tempi_grezzi = notes.get("tempi")
    tempi = tempi_grezzi if isinstance(tempi_grezzi, dict) else {}
    voci_tempi = [
        (nome, _float_sicuro(tempi[nome]))
        for nome in TempiPerFase.__annotations__
        if nome in tempi
    ]
    if voci_tempi:
        massimo = max(valore for _, valore in voci_tempi) or 1.0
        righe_tempi = "\n".join(
            f'<li><span>{_esc(nome)}</span>'
            f'<span class="barra" style="width:{(valore / massimo * 100):.1f}%"></span>'
            f'<span class="cifra">{format_time(valore)}</span></li>'
            for nome, valore in voci_tempi
        )
        tempi_html = (
            f'<section id="tempi" class="blocco"><h2>Tempi della run</h2>'
            f'<ul class="tempi">{righe_tempi}</ul></section>'
        )

    # "Cosa guardare a mano": stessa lista del markdown, verde quando e' vuota.
    da_guardare = _cosa_guardare(pagine, anchors, notes)
    nessun_dubbio = len(da_guardare) == 1 and da_guardare[0].startswith(
        ("Niente", "Nessuna pagina", "Una sola pagina")
    )
    classe_dubbi = "dubbi nessuno" if nessun_dubbio else "dubbi"
    elenco_dubbi = "".join(f"<li>{_esc(riga)}</li>" for riga in da_guardare)
    dubbi_html = (
        f'<section id="mano" class="blocco"><h2>Cosa guardare a mano</h2>'
        f'<ul class="{classe_dubbi}">{elenco_dubbi}</ul></section>'
    )

    correzioni_grezze = notes.get("correzioni_nomi")
    correzioni = correzioni_grezze if isinstance(correzioni_grezze, (list, tuple)) else []
    correzioni_html = ""
    if correzioni:
        voci = "".join(f"<li><code>{_esc(c)}</code></li>" for c in correzioni[:20])
        correzioni_html = (
            '<section id="nomi" class="blocco"><h2>Nomi corretti nella trascrizione</h2>'
            f'<ul class="chips">{voci}</ul></section>'
        )

    sorgenti = report.get("sorgenti")
    pezzi: list[str] = []
    if isinstance(sorgenti, dict):
        if sorgenti.get("pdf"):
            pezzi.append(f"slide da <code>{_esc(sorgenti['pdf'])}</code>")
        if sorgenti.get("audio"):
            pezzi.append(f"voce da <code>{_esc(sorgenti['audio'])}</code>")
    sorgenti_html = " · ".join(pezzi) or "sorgenti non dichiarate"
    versione = report.get("versione")
    meta_pezzi: list[str] = []
    if data:
        meta_pezzi.append(f"Lezione del {_esc(data)}")
    if versione:
        meta_pezzi.append(f"versione <code>{_esc(versione)}</code>")
    meta_html = " · ".join(meta_pezzi)
    meta_finale = f" · {meta_html}" if meta_html else ""

    # "Quanto e' misurato" e navigazione: si costruiscono solo i pezzi che
    # hanno dati (un anello a 0/0 o una pillola verso una sezione assente
    # sarebbero rumore).
    salute = _salute(transitions, anchored, frame_check)
    sintesi_pezzi = [f"<b>{pagine}</b> pagine", f"<b>{format_time(totale)}</b> di parlato"]
    if transitions:
        sintesi_pezzi.append(f"<b>{anchored}/{transitions}</b> confini annunciati a voce")
    if video_presente and not dry_run and not motivo:
        sintesi_pezzi.append("video pronto")
    sintesi = " · ".join(sintesi_pezzi)

    voci_nav: list[tuple[str, str]] = []
    if segmenti:
        voci_nav.append(("tempo", "Tempo"))
    if salute:
        voci_nav.append(("salute", "Misurato"))
    voci_nav.append(("mano", "Da guardare"))
    if tempi:
        voci_nav.append(("tempi", "Tempi"))
    if correzioni:
        voci_nav.append(("nomi", "Nomi"))

    titolo = _esc(nome_video or "Riepilogo della lezione")
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="sync-video">
<meta name="color-scheme" content="dark light">
<title>Riepilogo · {titolo}</title>
<style>{_CSS_RIEPILOGO}</style>
</head>
<body>
<main>
<header class="hero">
<div>
<p class="occhiello">Sync Video · riepilogo della lezione</p>
<h1>Riepilogo della lezione</h1>
<p class="sorgenti">{sorgenti_html}</p>
<p class="sintesi">{sintesi}</p>
<p class="meta">Video: <code>{titolo}</code>{meta_finale}</p>
</div>
<p class="stato {stato}">{_esc(_testo_stato(motivo, dry_run, video_presente))}</p>
</header>
{_nav(voci_nav)}
<div class="kpi">
{schede_html}
</div>
{salute}
{timeline}
{dubbi_html}
{tempi_html}
{correzioni_html}
<footer>
<p><strong>Come si legge questo foglio.</strong> Le schede in alto sono i numeri
della lezione; la riga di tempo mostra la sequenza delle slide (blu = annunciata
a voce, grigio = stimata dal contenuto, bordo rosso o giallo = verdetto sospetto).</p>
<p>Le tacche gialle sulla riga di tempo sono i punti in cui l'annuncio è stato
pronunciato; la barretta rossa è lo scarto rispetto a dove la slide appare.</p>
<p>«Cosa guardare a mano» elenca le uniche cose che chiedono un occhio umano:
se è verde, non c'è niente da controllare.</p>
</footer>
</main>
</body>
</html>
"""


def riepilogo_markdown(
    report: dict[str, object],
    nome_video: str = "",
    data: str = "",
    dry_run: bool = False,
    video_presente: bool = True,
) -> str:
    """Il riepilogo in markdown, a partire da `sync_report.json`."""
    (
        # `segmenti` serve solo alla pagina HTML (riga di tempo): qui è il
        # resto della derivazione che conta.
        _segmenti,
        anchors,
        notes,
        motivo,
        dry_run,
        pagine,
        totale,
        minima,
        corto,
        media,
        transitions,
        anchored,
        senza,
        _frame_check,
        _mentions_off,
    ) = _dati(report, dry_run)

    righe: list[str] = ["# Riepilogo della lezione", ""]
    if nome_video:
        # Il nome c'e' ma il file puo' non esserci piu' (spostato, cancellato
        # dopo la run). Un riepilogo che dice "Video: ..." e basta faceva
        # credere che ci fosse: e' successo davvero, e il file e' l'unico
        # posto dove l'utente lo legge.
        manca = ""
        if motivo and report.get("senza_video", True):
            # Abort PRIMA del rendering: vale anche se un video VECCHIO e'
            # ancora li' accanto. Dopo il rendering (`senza_video=False`)
            # il video esiste con questa timeline, pur non essendo certificato.
            manca = " — **nessun video generato per questa timeline**"
        elif not video_presente and not dry_run:
            manca = " — **assente dalla cartella**"
        righe.append(f"Video: `{nome_video}`{manca}")
    if data:
        righe.append(f"Lezione del {data}")
    if report.get("da_run_precedente"):
        # Il marcatore e' scritto dagli abort prima del rendering: senza
        # questa riga restava nel JSON senza nessun lettore.
        righe.append("**Dati della run precedente** (quella corrente e' stata interrotta)")
    sorgenti = report.get("sorgenti")
    if isinstance(sorgenti, dict) and (sorgenti.get("pdf") or sorgenti.get("audio")):
        etichette = {"pdf": "slide da", "audio": "voce da"}
        pezzi = [
            f"{etichette[chiave]} `{sorgenti[chiave]}`"
            for chiave in ("pdf", "audio")
            if sorgenti.get(chiave)
        ]
        righe.append("Sorgenti: " + ", ".join(pezzi))
    versione = report.get("versione")
    if versione:
        righe.append(f"Versione del programma: `{versione}`")
    righe += ["", _badge_stato(motivo, dry_run, video_presente), ""]
    righe += ["| Cosa | Valore |", "|---|---|"]
    if motivo:
        etichetta = _etichetta_motivo(motivo)
        righe.append(f"| Esito | **{etichetta}** |")
    righe.append(f"| Pagine | {pagine} |")
    righe.append(f"| Parlato | {format_time(totale)} |")
    if pagine:
        righe.append(f"| Durata media per pagina | {format_time(media)} |")
        righe.append(
            f"| Pagina più breve | {_intero_sicuro(corto.get('slide'))} ({format_time(minima)}) |"
        )
    if transitions:
        righe.append(f"| Ancore usate | {anchored} su {transitions} |")
        righe.append(f"| Pagine senza annuncio | {', '.join(str(s) for s in senza) or 'nessuna'} |")
    dpi = notes.get("dpi_effettivo")
    if dpi:
        righe.append(f"| DPI effettivo | {dpi} |")
    ripresa = notes.get("ripresa_da")
    if ripresa:
        righe.append(
            f"| Trascrizione ripresa da | {format_time(_float_sicuro(ripresa))} |"
        )
    if dry_run:
        righe.append("| Video | **non creato** (dry-run) |")

    righe += ["", "## Cosa guardare a mano", ""]
    righe += _cosa_guardare(pagine, anchors, notes)

    # Un report vecchio/scritto a mano puo' avere questi campi con la forma
    # sbagliata: senza i controlli di tipo, TypeError cancellava l'intero
    # riepilogo invece di saltare solo la sezione non leggibile.
    tempi_grezzi = notes.get("tempi")
    tempi = tempi_grezzi if isinstance(tempi_grezzi, dict) else {}
    if tempi:
        righe += ["", "## Tempi della run", ""]
        righe.append(
            " · ".join(
                f"{nome} {tempi[nome]}s"
                # Le chiavi vengono dal TIPO (`TempiPerFase`), non da un elenco
                # copiato qui: un rinominamento nel writer si vede subito, e
                # non resta una sezione vuota a meta' riepilogo.
                for nome in TempiPerFase.__annotations__
                if nome in tempi
            )
        )

    correzioni_grezze = notes.get("correzioni_nomi")
    correzioni = correzioni_grezze if isinstance(correzioni_grezze, (list, tuple)) else []
    if correzioni:
        righe += ["", "## Nomi corretti nella trascrizione", ""]
        righe += [f"- `{c}`" for c in correzioni[:20]]

    # Legenda in fondo: il foglio si legge fra sei mesi, quando nessuno
    # ricorda cosa vuol dire "ancore usate" o perche' una pagina non ha
    # annuncio. Sta in fondo perche' chi lo conosce non deve scorrerla, e
    # nomina SOLO le sezioni che questo foglio ha davvero: citare una riga
    # assente manda il lettore a cercarla (vedi il test del batch 38).
    legenda = ["- **Stato**: com'e' finita la run, in una riga."]
    if transitions:
        legenda.append(
            '- **Ancore usate**: quante transizioni sono state misurate a voce con un'
            ' annuncio "slide N". Le pagine senza annuncio sono stimate dal contenuto.'
        )
    legenda.append(
        "- **Cosa guardare a mano**: le uniche cose che chiedono un occhio umano."
        ' Se dice "Niente", non c\'e\' niente da controllare.'
    )
    if tempi:
        legenda.append(
            "- **Tempi della run**: quanto e' costata ogni fase; con la cache calda OCR"
            " e trascrizione scendono."
        )
    if correzioni:
        legenda.append(
            "- **Nomi corretti**: le parole dell'ASR sostituite col vocabolario della"
            " presentazione."
        )
    righe += ["", "---", "", "## Come si legge questo foglio", ""]
    righe += legenda

    righe.append("")
    return "\n".join(righe)


def scrivi_riepilogo(
    report: dict[str, object],
    output_path: Path,
    *,
    data: str | None = None,
    dry_run: bool = False,
    video_presente: bool = True,
) -> Path | None:
    """Scrive `riepilogo.md` accanto al video. Non interrompe MAI la run.

    Qualunque errore resta un avviso, compreso un report malformato: il file e'
    una cortesia scritta DOPO il video, e un traceback qui rovinerebbe una run
    gia' riuscita.
    """
    try:
        path = output_path.parent / "riepilogo.md"
        giorno = _data_lezione(output_path) if data is None else data
        if not giorno:
            # La run normale scrive il riepilogo PRIMA del video: stat fallisce
            # e il file restava senza data per sempre (nessuna scrittura dopo,
            # in assenza di dubbi/riparazioni). La data della run e' oggi.
            giorno = time.strftime("%d/%m/%Y")
        atomic_write_text(
            path,
            riepilogo_markdown(
                report,
                output_path.name,
                giorno,
                dry_run,
                # Chi sa se il video c'e' lo dice: la pipeline scrive il
                # riepilogo PRIMA di renderizzare, quindi li' il file non c'e'
                # ancora e un controllo di esistenza darebbe un falso allarme
                # ("assente" su un video creato due minuti dopo).
                video_presente=video_presente,
            ),
        )
        log.info("   Riepilogo della lezione: %s", path)
        # La pagina HTML e' la UI della lezione: si apre col browser accanto al
        # video. Un errore qui non deve togliere il markdown, che resta il
        # contratto (i test e la rigenerazione leggono quello).
        pagina = path.with_suffix(".html")
        try:
            atomic_write_text(
                pagina,
                riepilogo_html(
                    report,
                    output_path.name,
                    giorno,
                    dry_run,
                    video_presente=video_presente,
                ),
            )
            log.info("   Pagina della lezione: %s", pagina)
        except Exception as e:  # noqa: BLE001 - la pagina non e' il contratto
            log.warning("   Pagina HTML non scritta: %s", e)
        return path
    except Exception as e:  # noqa: BLE001 - cortesia: mai fatale
        log.warning("   Riepilogo non scritto (%s): %s", output_path.parent, e)
        return None


def rigenera(cache_dir: Path, output_path: Path) -> int:
    """Riscrive `riepilogo.md` dal report dell'ultima run (`--solo-riepilogo`).

    Esce 0 se il file e' scritto, 1 se manca il report: la pipeline non gira,
    quindi costa un secondo invece di una trascrizione.
    """
    report_path = cache_dir / "sync_report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.error("Nessun report da leggere in %s: %s", report_path, e)
        log.error("Lancia prima la pipeline (anche con --dry-run).")
        return 1
    if not isinstance(report, dict):
        log.error("%s non contiene un report.", report_path)
        return 1
    # `--solo-riepilogo` NON deve cancellare il verdetto "video non creato"
    # di un --dry-run/--preview: il report lo dice, e un video vecchio che
    # sta ancora nella cartella non lo rende valido per quella timeline.
    # Se il video manca SENZA che il report sia un dry-run, resta il messaggio
    # diverso ("assente dalla cartella"): sono due situazioni distinte.
    interrotto = bool(report.get("motivo_interruzione"))
    dry_run = bool(report.get("senza_video") or report.get("anteprima")) and not interrotto
    return 0 if scrivi_riepilogo(
        report, output_path, dry_run=dry_run, video_presente=output_path.exists()
    ) is not None else 1
