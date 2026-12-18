#!/usr/bin/env python3
"""Riepilogo leggibile di una lezione, accanto al video.

Il referto tecnico (`sync_report.json`) vive nella cache ed e' pensato per gli
strumenti (`analysis_sync.py`, `--review`). Chi produce una lezione vuole una
pagina da leggere: quante pagine, con quante ancore, la sezione piu' corta e
cosa conviene guardare a mano.

Un solo artefatto, `riepilogo.html`: pagina web autoconsistente (nessun font o
script esterno), con l'anello dei confini misurati, la riga di tempo e la
verifica del video. Prima esisteva anche un `riepilogo.md`: due renderer per
la stessa lezione, e la pagina era sempre un passo indietro. Il markdown e'
stato tolto (batch 117).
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
    """Le righe di "Cosa guardare a mano".

    Stavano dentro il vecchio renderer markdown: ora le usa la pagina, e le
    frasi sono fissate dai test (cambiarle qui le cambia sul foglio).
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
/* Tema scelto a mano, senza una riga di script: due radio nascosti e :has().
   Dove :has() non c'e' i pulsanti non fanno niente e resta il tema di
   sistema, che e' il default. */
html:has(#tema-chiaro:checked) {
  --bg: #f6f8fb; --pannello: #ffffff; --bordo: #dde5f0;
  --testo: #0f172a; --tenue: #5b6b84;
  --stimata: #cbd5e1;
  --ombra: 0 8px 24px rgba(15, 23, 42, .08);
}
html:has(#tema-scuro:checked) {
  --bg: #0b1220; --pannello: #111a2e; --bordo: #223050;
  --testo: #e6edf7; --tenue: #93a4bf;
  --stimata: #3f5170;
  --ombra: 0 8px 24px rgba(0, 0, 0, .28);
}
.tema { display: flex; gap: 4px; margin-left: auto; align-items: center; }
.tema input { position: absolute; width: 1px; height: 1px; opacity: 0; }
.tema label { cursor: pointer; font-size: .8rem; color: var(--tenue);
  padding: .25rem .6rem; border: 1px solid var(--bordo); border-radius: 999px; }
.tema input:focus-visible + label { outline: 2px solid var(--accento); outline-offset: 2px; }
.tema input:checked + label { color: var(--testo); border-color: var(--accento);
  background: var(--pannello); }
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
.scheda .valore { display: block; margin-top: 4px; font-size: 1.45rem; font-weight: 750; letter-spacing: -.02em; }
/* Riga di tempo in SVG: le posizioni sono numeri, non percentuali di flex. */
.tempo-svg { display: block; width: 100%; height: auto; margin-top: 4px; overflow: visible; }
.tempo-svg .segmento { stroke: var(--bg); stroke-width: 1; }
.tempo-svg .segmento.ancora { fill: var(--ancora); }
.tempo-svg .segmento.stimata { fill: var(--stimata); }
.tempo-svg .verdetto-disallineata { stroke: var(--ko); stroke-width: 3; }
.tempo-svg .verdetto-incerto { stroke: var(--attesa); stroke-width: 3; }
.tempo-svg .numero { font-size: 12px; font-weight: 750; fill: #04121f; }
.tempo-svg .numero.stimata { fill: var(--testo); }
.tempo-svg .scarto { fill: var(--ko); opacity: .85; }
.tempo-svg .marker { stroke: var(--attesa); stroke-width: 2; opacity: .9; }
.tempo-svg line { stroke: var(--bordo2); stroke-width: 1; }
.tempo-svg text.tacca { fill: var(--tenue); font-size: 12px; }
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
.leggi { margin-top: 44px; padding-top: 18px; border-top: 1px solid var(--bordo);
  color: var(--tenue); font-size: .86rem; }
.leggi summary { cursor: pointer; color: var(--tenue); font-weight: 600; margin-bottom: 8px; }
.leggi p { margin: 6px 0; }
.motivo { margin: 16px 0 0; padding: .6rem .95rem; border-left: 3px solid var(--ko);
  background: rgba(248, 113, 113, .08); border-radius: 8px; font-size: .92rem; }
/* --- restyling batch 114: hero, navigazione, anello, marker --- */
body { background:
  radial-gradient(1100px 520px at 10% -10%, rgba(56, 189, 248, .14), transparent 60%),
  radial-gradient(900px 500px at 95% -5%, rgba(129, 140, 248, .12), transparent 55%), var(--bg); }
main { max-width: 1000px; }
h1 { font-size: clamp(1.8rem, 4.4vw, 2.7rem); line-height: 1.1; letter-spacing: -.025em; }
h2 { display: flex; align-items: center; gap: 10px; margin: 0 0 16px; }
h2::after { content: ""; flex: 1; height: 1px; background: var(--bordo); }
.hero { display: grid; grid-template-columns: 1fr; gap: 8px; align-items: start;
  border-left: 3px solid var(--bordo); padding-left: 18px; }
.hero[data-stato="ok"] { border-left-color: var(--ok); }
.hero[data-stato="prova"] { border-left-color: var(--prova); }
.hero[data-stato="manca"] { border-left-color: var(--attesa); }
.hero[data-stato="ko"] { border-left-color: var(--ko); }
/* Intestazione che si ripete su OGNI pagina stampata (position: fixed). */
.stampa { display: none; }
/* Copertina di stampa: una pagina di apertura, poi il contenuto. */
.copertina { display: none; }
.copertina-meta { margin: 6px 0 14px; color: var(--tenue); font-size: 1.05rem; }
.sintesi { margin: 0; color: var(--tenue); }
.sintesi b { color: var(--testo); }
.verdetto { margin: 0 0 6px; font-size: 1.05rem; font-weight: 650; letter-spacing: -.01em;
  line-height: 1.35; }
/* Striscia sticky: stato a sinistra, sezioni a destra. Una sola barra. */
.striscia { position: sticky; top: 0; z-index: 5; display: flex; gap: 16px; align-items: center;
  flex-wrap: wrap; margin: 18px 0 4px; padding: 10px 0;
  background: linear-gradient(var(--bg) 78%, transparent); }
.striscia .stato { flex: none; }
.nav { display: flex; gap: 8px; flex-wrap: wrap; margin: 0; padding: 0; background: none; }
.nav a { color: var(--tenue); text-decoration: none; font-size: .84rem; font-weight: 600;
  padding: .3rem .7rem; border: 1px solid var(--bordo); border-radius: 999px; background: var(--pannello); }
.nav a:hover { color: var(--testo); border-color: var(--bordo2, var(--bordo)); }
section { margin-top: 30px; }
/* Dashboard: a sinistra il tempo e la misura, a destra cosa guardare e i costi. */
.griglia { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr);
  gap: 22px; align-items: start; margin-top: 26px; }
@media (max-width: 920px) { .griglia { grid-template-columns: 1fr; } }
.colonna { display: grid; gap: 22px; align-content: start; }
.griglia section { margin-top: 0; }
.nota-vuota { margin: 0; color: var(--tenue); }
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
.tempo-svg .punto { fill: var(--attesa); }
.tempo-svg a { text-decoration: none; }
.tempo-svg a:focus-visible { outline: none; }
.tempo-svg a:focus-visible rect { stroke: var(--accento); stroke-width: 3; }
.chiave.ko { background: transparent; box-shadow: inset 0 0 0 2px var(--ko); }
.chiave.attesa { background: transparent; box-shadow: inset 0 0 0 2px var(--attesa); }
.dubbi li { margin: 8px 0; }
.dubbi.nessuno { font-weight: 600; }
@media print {
  @page { margin: 14mm; }
  body { background: #fff; color: #000; }
  .stampa { display: block; position: fixed; top: 0; left: 0; right: 0;
    border-bottom: 1px solid #ccc; padding-bottom: 2mm; font-size: 9pt; color: #444; }
  .copertina { display: block; break-after: page; min-height: 55vh; padding-top: 8mm; }
  .copertina h1 { font-size: 2.4rem; }
  main { padding-top: 10mm; }
  .hero { border-left: 0; padding-left: 0; }
  .striscia { display: none; }
  .tema { display: none; }
  .griglia { grid-template-columns: 1fr; }
  /* Senza questo, stampanti e "risparmia inchiostro" azzerano i riempimenti
     dell'SVG e le pillole: il foglio resterebbe senza barre e senza stato. */
  .stato, .tempo-svg, .anello, .barra-frame i {
    -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .blocco, .scheda, .tempo-svg, .chips li { box-shadow: none; }
  section { break-inside: avoid; }
}
"""


def _esc(valore: object) -> str:
    """Testo sicuro per un NODO HTML/SVG (fra `<` e `>`).

    Qui `"` e `'` restano leggibili: in un nodo di testo non possono chiudere
    niente. Il report contiene nomi di file scelti dall'utente, quindi `<` e
    `&` vanno comunque neutralizzati.
    """
    return html.escape(str(valore), quote=False)


def _stato_css(motivo: str, dry_run: bool, video_presente: bool) -> str:
    """La classe CSS dello stato: le stesse quattro situazioni del badge."""
    if motivo:
        return "ko"
    if dry_run:
        return "prova"
    if not video_presente:
        return "manca"
    return "ok"


def _esc_attr(valore: object) -> str:
    """Testo sicuro per un VALORE DI ATTRIBUTO (fra virgolette doppie).

    A differenza di ``_esc`` (nodi di testo), qui vanno neutralizzati anche
    ``"`` e ``'``: un doppio apice in un valore chiuderebbe l'attributo e
    potrebbe iniettare altri attributi nella pagina.
    """
    return html.escape(str(valore), quote=True)


def _nav(voci: list[tuple[str, str]]) -> str:
    """Le pillole di navigazione: solo per le sezioni che esistono davvero."""
    if not voci:
        return ""
    link = "".join(f'<a href="#{_esc_attr(ancora)}">{_esc(testo)}</a>' for ancora, testo in voci)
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
    """La riga di tempo in SVG: barre, tacche degli annunci, asse dei minuti.

    SVG e non flex: ogni barra comincia dove comincia DAVVERO (x in unita' di
    tempo, non "il 5% circa"), le tacche cadono al pixel giusto e la pagina
    stampa senza sorprese. Nessuno script: `<title>` nativo per l'hover.
    """
    if not segmenti:
        return ""
    durata_totale = totale or 1.0
    larghezza = 1000.0
    scala = larghezza / durata_totale
    altezza = 54.0
    pezzi: list[str] = []
    for segmento in segmenti:
        numero = _intero_sicuro(segmento.get("slide"))
        inizio = _float_sicuro(segmento.get("start"))
        fine = _float_sicuro(segmento.get("end"))
        durata = max(0.0, fine - inizio)
        x = inizio * scala
        larghezza_barra = max(2.0, durata * scala)
        stimata = numero in senza
        classi = "segmento " + ("stimata" if stimata else "ancora")
        verdetto = segmento.get("verdict")
        if verdetto in {"disallineata", "incerto"}:
            classi += f" verdetto-{verdetto}"
        descrizione = (
            f"Slide {numero} · {format_time(inizio)} → {format_time(fine)} "
            f"({format_time(durata)})"
        )
        rettangolo = (
            f'<rect class="{classi}" x="{x:.2f}" y="0" width="{larghezza_barra:.2f}" '
            f'height="{altezza:.0f}" rx="3"><title>{_esc(descrizione)}</title></rect>'
        )
        if verdetto in {"disallineata", "incerto"}:
            # Un click porta ai dubbi ("Cosa guardare a mano"): il sospetto si
            # spiega sotto, e senza una riga di JavaScript.
            pezzi.append(
                f'<a href="#mano" aria-label="Vai ai dubbi per la slide {numero}">'
                f"{rettangolo}</a>"
            )
        else:
            pezzi.append(rettangolo)
        # Il numero solo se ci sta davvero (>= 18 unita': una slide da 3s
        # sarebbe una macchia illeggibile).
        if larghezza_barra >= 18:
            classi_numero = "numero stimata" if stimata else "numero"
            pezzi.append(
                f'<text class="{classi_numero}" x="{x + larghezza_barra / 2:.1f}" '
                f'y="{altezza / 2 + 4:.1f}" text-anchor="middle">{numero}</text>'
            )
    # Tacche degli annunci: dove e' stato pronunciato e lo scarto col video.
    for item in _lista_sicura(mentions_off):
        if not isinstance(item, dict):
            continue
        numero = _intero_sicuro(item.get("slide"))
        annuncio = _float_sicuro(item.get("mention"))
        mostrato = _float_sicuro(item.get("declared"))
        if annuncio == mostrato:
            continue
        x_inizio = min(annuncio, mostrato) * scala
        larghezza_scarto = max(1.0, abs(mostrato - annuncio) * scala)
        descrizione = (
            f"Slide {numero}: annunciata a {format_time(annuncio)}, "
            f"mostrata da {format_time(mostrato)}"
        )
        pezzi.append(
            f'<rect class="scarto" x="{x_inizio:.2f}" y="3" '
            f'width="{larghezza_scarto:.2f}" height="5" rx="2.5">'
            f"<title>{_esc(descrizione)}</title></rect>"
            f'<line class="marker" x1="{x_inizio:.2f}" y1="0" '
            f'x2="{x_inizio:.2f}" y2="{altezza:.0f}"><title>{_esc(descrizione)}</title></line>'
            f'<circle class="punto" cx="{x_inizio:.2f}" cy="2.5" r="3"></circle>'
        )
    # Asse: tacche ai quarti, etichette mm:ss sotto la barra.
    for frazione in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = larghezza * frazione
        ancora = "start" if frazione == 0 else "end" if frazione == 1 else "middle"
        pezzi.append(
            f'<line x1="{x:.1f}" y1="{altezza:.0f}" x2="{x:.1f}" y2="{altezza + 5:.0f}"></line>'
            f'<text class="tacca" x="{x:.1f}" y="{altezza + 18:.0f}" '
            f'text-anchor="{ancora}">{_orologio(durata_totale * frazione)}</text>'
        )
    altezza_totale = altezza + 26
    return (
        '<section id="tempo" class="blocco"><h2>La lezione in una riga di tempo</h2>'
        f'<svg class="tempo-svg" viewBox="0 0 {larghezza:.0f} {altezza_totale:.0f}" '
        'role="img" aria-label="Sequenza delle slide e loro durata">'
        + "".join(pezzi) + "</svg>"
        '<p class="legenda-timeline">'
        '<span><span class="chiave ancora"></span>annunciata a voce</span>'
        '<span><span class="chiave stimata"></span>stimata dal contenuto</span>'
        '<span><span class="chiave ko"></span>disallineata</span>'
        '<span><span class="chiave attesa"></span>incerta</span>'
        "</p></section>"
    )


class DatiFoglio(NamedTuple):
    """I numeri che la pagina deve raccontare, derivati una volta sola.

    Prima erano calcolati in due punti (foglio e pagina): bastava un ritocco a
    uno dei due per far dire due cose diverse. Ora la derivazione e' una sola;
    il renderer cambia solo il modo di scriverla.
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


def _verdetto(
    *,
    motivo: str,
    dry_run: bool,
    video_presente: bool,
    transitions: int,
    anchored: int,
    dubbi: list[str],
) -> str:
    """Una frase che dice cosa fare, prima dei numeri.

    La pagina risponde a "il video e' buono?" con i dati che ha: se non c'e'
    niente da guardare lo dice, altrimenti dice quante cose e quanti confini
    sono misurati a voce. E' la riga che si legge per prima.
    """
    if motivo:
        return "La run è stata interrotta: il motivo è qui sotto."
    if dry_run:
        return "Prova a secco: nessun video è stato generato."
    if not video_presente:
        return "Il video non è nella cartella: spostato o cancellato dopo la run."
    nessuno = len(dubbi) == 1 and dubbi[0].startswith(
        ("Niente", "Nessuna pagina", "Una sola pagina")
    )
    if nessuno:
        if dubbi and dubbi[0].startswith("Nessuna pagina"):
            frase = "Nessuna slide nella timeline."
        else:
            frase = "Tutto verificato: nessun confine da controllare a mano."
    else:
        # Non tutto cio' che sta in "Cosa guardare a mano" e' un CONFINE: la
        # coda senza parole e gli avvisi generici non lo sono. Contarli come
        # confini faceva dire "3 confini" quando i confini erano uno.
        confini = sum(1 for riga in dubbi if riga.startswith("- slide"))
        altre = len(dubbi) - confini
        if confini and altre:
            frase = (
                f"{len(dubbi)} cose da controllare a mano, di cui {confini} confini."
            )
        elif confini == 1:
            frase = "Un confine da controllare a mano."
        elif confini:
            frase = f"{confini} confini da controllare a mano."
        elif len(dubbi) == 1:
            frase = "Una cosa da controllare a mano."
        else:
            frase = f"{len(dubbi)} cose da controllare a mano."
    if transitions:
        frase += f" {anchored} su {transitions} misurati a voce."
    return frase


_COSA_FARE = {
    "audio_sostituito_durante_la_run": (
        "Rimetti l'audio della lezione e rilancia: un video vecchio resta accanto, "
        "ma descrive l'altro audio."
    ),
    "trascrizione_troncata": (
        "Rigenera il podcast completo, oppure rilancia senza --strict-sync per "
        "accettare la timeline stimata."
    ),
    "allineamento_sospetto": (
        "Verifica che presentazione e audio siano della stessa lezione, poi rilancia."
    ),
    "prima_sezione_disallineata": (
        "La prima slide non è quella annunciata: controlla l'ordine delle pagine e rilancia."
    ),
    "encoding_fallito": (
        "Libera spazio su disco e rilancia: OCR e trascrizione restano in cache, si "
        "riparte da lì."
    ),
    "verifica_frame_incompleta": (
        "Il video esiste ma non è certificato: guardalo. I fotogrammi sospetti sono "
        "in .analysis_frames/."
    ),
    "verifica_frame_fallita": (
        "Il video esiste ma non è certificato: guardalo. I fotogrammi sospetti sono "
        "in .analysis_frames/."
    ),
}


def _cosa_fare(motivo: str) -> str:
    """Cosa deve fare chi legge, per ogni motivo di interruzione.

    Un banner che dice "interrotto" senza dire "e adesso?" lascia l'utente a
    cercare il messaggio nella console di una run che non c'e' piu'. La pagina
    e' l'artefatto che resta: deve bastare da sola.
    """
    return _COSA_FARE.get(motivo, "Rilancia la pipeline quando il materiale è a posto.")


def _storico_tempi(cache_dir: Path | None) -> dict[str, object] | None:
    """L'ultima riga di `timing_history.jsonl` (la run precedente), o None.

    Lo storico si scrive a FINE run (`print_timing`): quando il riepilogo viene
    scritto, la run corrente non c'e' ancora, quindi l'ultima riga e' quella
    precedente. Con `--solo-riepilogo` invece c'e' gia' anche la run appena
    finita: il confronto la riconosce (stessi numeri) e tace.
    """
    if cache_dir is None:
        return None
    try:
        righe = (cache_dir / "timing_history.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for riga in reversed(righe):
        try:
            voce = json.loads(riga)
        except ValueError:
            continue
        if isinstance(voce, dict):
            return voce
    return None


def _confronto_tempi(tempi: dict[str, object], cache_dir: Path | None) -> str:
    """'Rispetto alla run precedente: trascrizione -8 s, ...' oppure ''."""
    precedente = _storico_tempi(cache_dir)
    if not precedente:
        return ""
    # Nome della fase nel report -> nome della fase nello storico.
    mappa = {"ocr": "ocr", "trascrizione": "transcribe", "sincronizzazione": "sync"}
    coppie = [
        (nome, _float_sicuro(tempi[nome]), _float_sicuro(precedente.get(chiave)))
        for nome, chiave in mappa.items()
        if nome in tempi
    ]
    if not coppie:
        return ""
    if all(attuale == prima for _, attuale, prima in coppie):
        # E' la run stessa (riepilogo rigenerato): non c'e' niente da confrontare.
        return ""
    pezzi = [
        f"{nome} {attuale - prima:+.0f} s"
        for nome, attuale, prima in coppie
        if abs(attuale - prima) >= 1.0
    ]
    if not pezzi:
        return "Rispetto alla run precedente: tempi invariati."
    return "Rispetto alla run precedente: " + ", ".join(pezzi) + "."


def riepilogo_html(
    report: dict[str, object],
    nome_video: str = "",
    data: str = "",
    dry_run: bool = False,
    video_presente: bool = True,
    *,
    cache_dir: Path | None = None,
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
    if segmenti:
        timeline = _timeline(segmenti, senza, mentions_off, totale)
    else:
        # Nessun segmento (dry-run senza presentazione, report vecchio): la
        # colonna sinistra non resta con un buco, dice cosa manca.
        timeline = (
            '<section id="tempo" class="blocco"><h2>La lezione in una riga di tempo</h2>'
            '<p class="nota-vuota">Nessuna slide nella timeline: la run non ha prodotto '
            "segmenti (dry-run senza presentazione?).</p></section>"
        )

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
        confronto = _confronto_tempi(tempi, cache_dir)
        nota_confronto = f'<p class="nota">{_esc(confronto)}</p>' if confronto else ""
        tempi_html = (
            f'<section id="tempi" class="blocco"><h2>Tempi della run</h2>'
            f'<ul class="tempi">{righe_tempi}</ul>{nota_confronto}</section>'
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
    verdetto = _verdetto(
        motivo=motivo,
        dry_run=dry_run,
        video_presente=video_presente,
        transitions=transitions,
        anchored=anchored,
        dubbi=da_guardare,
    )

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

    if motivo:
        # Run interrotta: la dashboard non ha niente da misurare (non c'e'
        # video). La pagina deve rispondere a "e adesso?": cosa fare, cosa
        # guardare, e i tempi di dove si e' fermata.
        corpo_html = (
            '<section id="esito" class="blocco"><h2>Cosa fare</h2>'
            f'<p class="nota">{_esc(_cosa_fare(motivo))}</p></section>'
            f"{dubbi_html}{tempi_html}{correzioni_html}"
        )
    else:
        corpo_html = (
            f'<div class="kpi">{schede_html}</div>'
            '<div class="griglia">'
            f'<div class="colonna">{salute}{timeline}</div>'
            f'<div class="colonna">{dubbi_html}{tempi_html}{correzioni_html}</div>'
            "</div>"
        )

    titolo = _esc(nome_video or "Riepilogo della lezione")
    # Il motivo dell'interruzione era solo nel vecchio foglio markdown: sulla
    # pagina deve stare in chiaro, non solo dentro la pillola di stato. E con
    # esso la distinzione che il foglio faceva: video NON generato, oppure
    # generato ma non certificato (abort dopo il rendering).
    motivo_html = ""
    if motivo:
        etichetta_motivo = _etichetta_motivo(motivo)
        if bool(report.get("senza_video", True)):
            etichetta_motivo += " — nessun video generato per questa timeline"
        else:
            etichetta_motivo += " — video generato, non certificato"
        motivo_html = f'<p class="motivo">{_esc(etichetta_motivo)}</p>'
    if report.get("da_run_precedente"):
        # Marcatore scritto dagli abort prima del rendering: senza questa riga
        # restava nel JSON senza nessun lettore.
        motivo_html += (
            '<p class="motivo">Dati della run precedente '
            "(quella corrente è stata interrotta)</p>"
        )
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="sync-video">
<meta name="color-scheme" content="dark light">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>Riepilogo · {titolo}</title>
<style>{_CSS_RIEPILOGO}</style>
</head>
<body>
<main>
<div class="stampa">Sync Video · Riepilogo · <span>{titolo}</span></div>
<section class="copertina">
<p class="occhiello">Sync Video · riepilogo della lezione</p>
<h1>Riepilogo della lezione</h1>
<p class="copertina-meta">{meta_html}</p>
<p class="verdetto">{_esc(verdetto)}</p>
<p class="sintesi">{sintesi}</p>
<p class="meta">Video: <code>{titolo}</code></p>
<p class="stato {stato}">{_esc(_testo_stato(motivo, dry_run, video_presente))}</p>
</section>
<header class="hero" data-stato="{stato}">
<div>
<p class="occhiello">Sync Video · riepilogo della lezione</p>
<h1>Riepilogo della lezione</h1>
<p class="sorgenti">{sorgenti_html}</p>
<p class="verdetto">{_esc(verdetto)}</p>
<p class="sintesi">{sintesi}</p>
<p class="meta">Video: <code>{titolo}</code>{meta_finale}</p>
</div>
</header>
{motivo_html}
<div class="striscia">
<p class="stato {stato}">{_esc(_testo_stato(motivo, dry_run, video_presente))}</p>
{_nav(voci_nav)}
<div class="tema" role="group" aria-label="Tema della pagina">
<input type="radio" name="tema" id="tema-auto" checked><label for="tema-auto">Auto</label>
<input type="radio" name="tema" id="tema-chiaro"><label for="tema-chiaro">Chiaro</label>
<input type="radio" name="tema" id="tema-scuro"><label for="tema-scuro">Scuro</label>
</div>
</div>
{corpo_html}
<details class="leggi" open>
<summary>Come si legge questo foglio</summary>
<p><strong>Le schede</strong> in alto sono i numeri della lezione; <strong>la riga
di tempo</strong> mostra la sequenza delle slide (blu = annunciata a voce, grigio =
stimata dal contenuto, bordo rosso o giallo = verdetto sospetto).</p>
<p>Le tacche gialle sono i punti in cui l'annuncio è stato pronunciato; la
barretta rossa è lo scarto rispetto a dove la slide appare.</p>
<p><strong>«Cosa guardare a mano»</strong> elenca le uniche cose che chiedono un
occhio umano: se è verde, non c'è niente da controllare.</p>
</details>
</main>
</body>
</html>
"""


def scrivi_riepilogo(
    report: dict[str, object],
    output_path: Path,
    *,
    data: str | None = None,
    dry_run: bool = False,
    video_presente: bool = True,
    cache_dir: Path | None = None,
) -> Path | None:
    """Scrive `riepilogo.html` accanto al video. Non interrompe MAI la run.

    Qualunque errore resta un avviso, compreso un report malformato: il file e'
    una cortesia scritta DOPO il video, e un traceback qui rovinerebbe una run
    gia' riuscita.
    """
    try:
        path = output_path.parent / "riepilogo.html"
        giorno = _data_lezione(output_path) if data is None else data
        if not giorno:
            # La run normale scrive il riepilogo PRIMA del video: stat fallisce
            # e il file restava senza data per sempre (nessuna scrittura dopo,
            # in assenza di dubbi/riparazioni). La data della run e' oggi.
            giorno = time.strftime("%d/%m/%Y")
        atomic_write_text(
            path,
            riepilogo_html(
                report,
                output_path.name,
                giorno,
                dry_run,
                # Chi sa se il video c'e' lo dice: la pipeline scrive il
                # riepilogo PRIMA di renderizzare, quindi li' il file non c'e'
                # ancora e un controllo di esistenza darebbe un falso allarme
                # ("assente" su un video creato due minuti dopo).
                video_presente=video_presente,
                # Lo storico dei tempi vive nella cache: senza, il confronto
                # con la run precedente non si puo' fare.
                cache_dir=cache_dir,
            ),
        )
        log.info("   Pagina della lezione: %s", path)
        return path
    except Exception as e:  # noqa: BLE001 - cortesia: mai fatale
        log.warning("   Riepilogo non scritto (%s): %s", output_path.parent, e)
        return None


def rigenera(cache_dir: Path, output_path: Path) -> int:
    """Riscrive `riepilogo.html` dal report dell'ultima run (`--solo-riepilogo`).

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
        report,
        output_path,
        dry_run=dry_run,
        video_presente=output_path.exists(),
        cache_dir=cache_dir,
    ) is not None else 1
