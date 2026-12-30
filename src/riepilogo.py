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
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

import tema
import ui
from config import atomic_write_text, log, ultime_righe
from numeri_json import float_sicuro, intero_sicuro, numero_finito
from pipeline_report import SCHEMA_REPORT, TempiPerFase, format_time


def _intero_sicuro(valore: object) -> int:
    """Un valore sporco nel report non deve cancellare l'intero riepilogo.

    `json.loads` accetta `Infinity`, e `int(float("inf"))` solleva
    OverflowError: va catturato insieme a TypeError/ValueError.
    """
    return intero_sicuro(valore, 0, stringhe=True)


def _float_sicuro(valore: object) -> float:
    """Come `_intero_sicuro`, per i secondi dei segmenti e dei dubbi.

    `float("Infinity")` non solleva: restituisce inf, che poi `format_time`
    stampa come "inf" o solleva. Un valore non finito e' sporco quanto una
    stringa, quindi va scartato qui.
    """
    return float_sicuro(valore, 0.0, stringhe=True)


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


def _e_nessun_dubbio(voci: list[str]) -> bool:
    """True quando l'elenco dice soltanto "niente da controllare"."""
    return len(voci) == 1 and voci[0].startswith(
        ("Niente", "Nessuna pagina", "Una sola pagina")
    )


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


def _dubbi_voci(anchors: dict[str, Any]) -> list[tuple[str, int, float]]:
    """I confini dubbi come ``(riga, slide, secondo_dove_guardare)``."""
    righe: list[tuple[str, int, float]] = []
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
        righe.append((riga, slide, declared))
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


_SUGGERIMENTO_REVIEW = (
    "Esegui <code>python src/main.py --review</code> per rivedere il confine "
    "con l'anteprima del fotogramma e, se serve, correggerlo scrivendo il nuovo secondo."
)
_SUGGERIMENTO_PODCAST = (
    "Rigenera l'audio chiedendo una sezione per ogni pagina (vedi "
    "<code>PROMPT_PRESENTAZIONE (PREDEFINITO).md</code>): il tempo per "
    "leggerla è stato preso alle pagine vicine."
)


def _pagine_poco_parlate(notes: dict[str, Any]) -> list[tuple[int, float, float]]:
    """Pagine che il parlato tratta poco: (pagina, secondi naturali, minimo).

    Legge ``starved_slides`` dal report. Tollerante per costruzione: un campo
    mancante o sporco non deve far fallire la pagina.
    """
    grezzo = notes.get("starved_slides")
    if not isinstance(grezzo, dict):
        return []
    minimo = _float_sicuro(grezzo.get("floor_seconds"))
    naturali = grezzo.get("natural_seconds")
    naturali = naturali if isinstance(naturali, dict) else {}
    fuori: list[tuple[int, float, float]] = []
    for valore in _lista_sicura(grezzo.get("slides")):
        slide = _intero_sicuro(valore)
        if slide <= 0:
            continue
        naturale = _float_sicuro(naturali.get(str(slide), naturali.get(slide)))
        fuori.append((slide, naturale, minimo))
    return fuori


def _pagine_mai_discusse(notes: dict[str, Any]) -> list[tuple[int, float, str]]:
    """Pagine che il parlato non cita mai: (pagina, somiglianza, titolo).

    Legge ``pagine_mai_discusse`` dal report. Tollerante come sopra.
    """
    fuori: list[tuple[int, float, str]] = []
    for voce in _lista_sicura(notes.get("pagine_mai_discusse")):
        if not isinstance(voce, dict):
            continue
        slide = _intero_sicuro(voce.get("slide"))
        if slide <= 0:
            continue
        fuori.append(
            (
                slide,
                _float_sicuro(voce.get("somiglianza")),
                str(voce.get("titolo") or ""),
            )
        )
    return fuori


def _voci_da_guardare(
    pagine: int,
    anchors: dict[str, Any],
    notes: dict[str, Any],
    video_per_link: str = "",
) -> list[tuple[str, str]]:
    """Le righe di "Cosa guardare a mano" con il suggerimento pratico.

    Ogni voce e' ``(testo, suggerimento_html)``: il testo arriva dal report e
    il renderer lo escapa; il suggerimento e' costruito qui con soli numeri
    interi e testo fisso, quindi puo' portare il markup dei comandi.
    """
    voci: list[tuple[str, str]] = []
    coda = notes.get("coda_senza_parole")
    coda_secondi = _float_sicuro(coda)
    if coda_secondi > 60 and not _tutte_ancorate(anchors):
        voci.append(
            (
                f"Il testo si ferma {format_time(coda_secondi)} prima della fine "
                "dell'audio: gli ultimi confini non sono verificabili col parlato.",
                "Guarda l'ultimo tratto del video a occhio: il parlato non lo copre.",
            )
        )
    for riga, slide, secondo in _dubbi_voci(anchors):
        suggerimento = _SUGGERIMENTO_REVIEW
        if video_per_link:
            suggerimento += (
                " <a href=\""
                + _esc_attr(_href_tempo(video_per_link, secondo))
                + "\" title=\""
                + _esc_attr(f"Apri il video al minuto {format_time(secondo)} (slide {slide})")
                + "\">"
                + _esc(f"Guarda il punto a {format_time(secondo)}")
                + "</a>."
            )
        voci.append((riga, suggerimento))
    for slide, naturale, minimo in _pagine_poco_parlate(notes):
        if naturale > 0 and minimo > 0:
            testo = (
                f"Il podcast parla poco della pagina {slide}: "
                f"{format_time(naturale)} di parlato prima del minimo di "
                f"{format_time(minimo)}."
            )
        else:
            testo = f"Il podcast parla poco della pagina {slide}."
        voci.append((testo, _SUGGERIMENTO_PODCAST))
    for slide, somiglianza, titolo in _pagine_mai_discusse(notes):
        titolo_html = f" («{titolo}»)" if titolo else ""
        testo = (
            f"La pagina {slide}{titolo_html} non viene mai discussa dal parlato "
            f"(somiglianza {somiglianza:.2f} su tutta la registrazione)."
        )
        voci.append(
            (
                testo,
                "Se il relatore l'ha saltata: <code>python src/main.py --skip-slides "
                f"{slide}</code> la toglie dal video lasciando l'audio com'è.",
            )
        )
    if pagine <= 1:
        # Con una pagina sola non esistono confini, ma la trascrizione può
        # essere troncata: in quel caso c'e' COMUNQUE qualcosa da controllare.
        if voci:
            return voci
        if pagine == 0:
            return [("Nessuna pagina: nessun confine da controllare.", "")]
        return [("Una sola pagina: non c'è nessun confine da controllare.", "")]
    if voci:
        return voci
    transitions = _intero_sicuro(anchors.get("transitions") or 0)
    anchored = _intero_sicuro(anchors.get("anchored") or 0)
    if transitions and anchored >= transitions:
        return [("Niente: tutti i confini sono quelli annunciati a voce.", "")]
    if transitions:
        return [
            (
                "Alcuni confini sono stimati dal contenuto (vedi le pagine senza annuncio).",
                "",
            )
        ]
    return [("Alcuni confini sono stimati dal contenuto.", "")]

# I token dei temi (scuro, chiaro, contrasto) stanno in `tema.py`, dove sono
# un dizionario solo per entrambe le pagine; qui resta il CSS del riepilogo.
_CSS_RIEPILOGO = tema.blocco_riepilogo() + """
* { box-sizing: border-box; }
html { scroll-behavior: smooth; -webkit-text-size-adjust: 100%; text-size-adjust: 100%; }
body {
  margin: 0; min-height: 100vh; color: var(--testo);
  -webkit-tap-highlight-color: transparent;
  background-color: var(--bg);
  background-image:
    radial-gradient(760px 460px at 96% -8%, color-mix(in srgb, var(--accento) 18%, transparent), transparent 68%),
    radial-gradient(600px 420px at -4% 6%, color-mix(in srgb, var(--accento2) 16%, transparent), transparent 64%),
    linear-gradient(165deg, var(--bg2), var(--bg) 540px);
  font: 16px/1.62 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto,
    "Helvetica Neue", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.salta { position: absolute; left: 14px; top: -64px; z-index: 20; padding: .55rem 1.1rem;
  border-radius: 999px; background: var(--testo); color: var(--bg);
  font-weight: 720; font-size: .88rem; text-decoration: none; }
/* :focus comprende :focus-visible: se il fuoco arriva senza modalita' da
   tastiera (script, ripristino del browser) il link deve comparire lo stesso,
   altrimenti la tastiera "sparisce" fuori schermo. */
.salta:focus { top: 14px; }
main { max-width: 1060px; margin: 0 auto; padding: 40px 24px 96px; }
h1 { font: 800 clamp(1.9rem, 4.4vw, 2.7rem)/1.05 ui-sans-serif, system-ui, -apple-system,
    "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; margin: 0 0 10px; letter-spacing: -.03em; }
h2 { display: flex; align-items: center; gap: 10px; font-size: .7rem; font-weight: 800;
  letter-spacing: .22em; text-transform: uppercase; color: var(--tenue); margin: 0 0 18px; }
h2::before { content: ""; flex: none; width: 9px; height: 9px; border-radius: 2px; transform: rotate(45deg);
  background: linear-gradient(135deg, var(--accento), var(--accento2)); }
h2::after { content: ""; flex: 1; height: 1px;
  background: linear-gradient(90deg, var(--bordo2), transparent); }
code { font: .88em ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace;
  background: color-mix(in srgb, var(--tenue) 14%, transparent); padding: .12em .42em;
  border-radius: 6px; overflow-wrap: break-word; overflow-wrap: anywhere; }
a { color: var(--accento); text-decoration-color: color-mix(in srgb, var(--accento) 55%, transparent);
  text-underline-offset: 2px; }
a:focus-visible, summary:focus-visible { outline: 2px solid var(--accento); outline-offset: 3px; }
.occhiello { display: flex; align-items: center; gap: 9px; margin: 0 0 10px; color: var(--accento);
  font-size: .7rem; letter-spacing: .2em; text-transform: uppercase; font-weight: 760; }
/* Marchio: una losanga in CSS (quadrato ruotato con la faccia interna), nessuna immagine. */
.marchio { flex: none; position: relative; display: inline-block; width: 15px; height: 15px;
  vertical-align: -2px; border-radius: 3px; transform: rotate(45deg);
  background: linear-gradient(135deg, var(--accento), var(--accento2)); }
.marchio::before { content: ""; position: absolute; left: 5px; top: 5px; width: 5px; height: 5px;
  border-radius: 1px; background: color-mix(in srgb, var(--bg) 72%, transparent); }
.hero { position: relative; display: grid; gap: 8px; padding: 28px 30px 26px; overflow: hidden;
  border: 1px solid var(--bordo); border-top: 4px solid var(--accento);
  border-radius: var(--raggio);
  background: linear-gradient(160deg, var(--pannello-alto), var(--pannello) 68%);
  box-shadow: var(--ombra); }
.hero::before { content: ""; position: absolute; right: -80px; top: -100px; width: 280px; height: 280px;
  pointer-events: none; transform: rotate(45deg);
  background: linear-gradient(135deg,
    color-mix(in srgb, var(--accento) 15%, transparent), transparent 60%); }
.hero::after { content: ""; position: absolute; right: 46px; bottom: 0; width: 150px; height: 3px;
  pointer-events: none; border-radius: 2px;
  background: linear-gradient(90deg, var(--accento2), transparent); }
.hero > div { position: relative; }
.hero[data-stato="ok"] { border-left-color: var(--ok); }
.hero[data-stato="prova"] { border-left-color: var(--prova); }
.hero[data-stato="manca"] { border-left-color: var(--attesa); }
.hero[data-stato="ko"] { border-left-color: var(--ko); }
.sorgenti { margin: 0 0 12px; color: var(--tenue); font-size: .95rem; }
.verdetto { margin: 0 0 8px; font-size: 1.2rem; font-weight: 650; letter-spacing: -.01em;
  line-height: 1.36; max-width: 62ch; }
.sintesi { margin: 0; color: var(--tenue); }
.sintesi b { color: var(--testo); font-weight: 740; }
.meta { margin: 14px 0 0; color: var(--tenue); font-size: .9rem; }
.meta a { color: var(--accento); font-weight: 640; text-decoration: none;
  border-bottom: 1px solid color-mix(in srgb, var(--accento) 50%, transparent); }
.meta a:hover { border-bottom-color: var(--accento); }
/* Il video e' l'artefatto principale: un pulsante, non un link fra il testo. */
.meta a.video-link { display: inline-flex; align-items: center; gap: .45rem; margin-left: .15rem;
  padding: .36rem .95rem; border: 0; border-radius: 8px; text-decoration: none;
  max-width: 100%; vertical-align: middle; overflow-wrap: break-word; overflow-wrap: anywhere;
  font-weight: 760; color: var(--su-ancora);
  background: linear-gradient(135deg, var(--accento), var(--accento2));
  box-shadow: 0 6px 0 color-mix(in srgb, var(--accento) 28%, transparent); }
.meta a.video-link::before { content: ""; width: 0; height: 0; margin-left: 1px;
  border-left: 7px solid currentColor; border-top: 4.5px solid transparent;
  border-bottom: 4.5px solid transparent; }
.meta a.video-link:hover { filter: brightness(1.06); border-bottom-color: transparent; }
.stato { display: inline-flex; align-items: center; gap: .45rem; margin: 0; padding: .34rem .8rem;
  border-radius: 8px; font-weight: 720; font-size: .84rem; border: 1px solid; line-height: 1.35; }
.stato::before { content: ""; width: 7px; height: 7px; border-radius: 1px; transform: rotate(45deg);
  background: currentColor; }
.stato.ok { color: var(--ok); background: color-mix(in srgb, var(--ok) 13%, transparent);
  border-color: color-mix(in srgb, var(--ok) 42%, transparent); }
.stato.prova { color: var(--prova); background: color-mix(in srgb, var(--prova) 13%, transparent);
  border-color: color-mix(in srgb, var(--prova) 42%, transparent); }
.stato.manca { color: var(--attesa); background: color-mix(in srgb, var(--attesa) 13%, transparent);
  border-color: color-mix(in srgb, var(--attesa) 42%, transparent); }
.stato.ko { color: var(--ko); background: color-mix(in srgb, var(--ko) 13%, transparent);
  border-color: color-mix(in srgb, var(--ko) 42%, transparent); }
.motivo { margin: 16px 0 0; padding: .75rem 1rem; border-left: 4px solid var(--ko);
  background: color-mix(in srgb, var(--ko) 10%, transparent); border-radius: 8px; font-size: .92rem; }
.avviso { margin: 16px 0 0; padding: .75rem 1rem; border-left: 4px solid var(--attesa);
  background: color-mix(in srgb, var(--attesa) 10%, transparent); border-radius: 8px; font-size: .92rem; }
/* Barra sticky: stato a sinistra, sezioni al centro, tema a destra. Una barra sola. */
.striscia { position: -webkit-sticky; position: sticky; top: 12px; z-index: 5;
  display: flex; gap: 12px; align-items: center;
  flex-wrap: wrap; margin: 22px 0 10px; padding: 10px 16px;
  background: var(--vetro);
  border: 1px solid var(--bordo); border-radius: 12px;
  box-shadow: 0 10px 24px rgba(0, 0, 0, .22); }
.striscia .stato { flex: none; }
.nav { display: flex; gap: 4px; flex-wrap: wrap; margin: 0; padding: 0; }
.nav a { color: var(--tenue); text-decoration: none; font-size: .82rem; font-weight: 660;
  padding: .28rem .68rem; border: 1px solid transparent; border-radius: 8px;
  transition: color .15s, border-color .15s, background .15s; }
.nav a:hover { color: var(--testo); border-color: var(--bordo2);
  background: color-mix(in srgb, var(--pannello-alto) 80%, transparent); }
.tema { display: flex; gap: 2px; margin-left: auto; align-items: center; padding: 3px;
  border: 1px solid var(--bordo); border-radius: 10px;
  background: color-mix(in srgb, var(--pannello) 75%, transparent); }
.tema input { position: absolute; width: 1px; height: 1px; opacity: 0; }
.tema label { cursor: pointer; font-size: .78rem; color: var(--tenue); padding: .22rem .6rem;
  border-radius: 7px; transition: color .15s, background .15s; }
.tema label:hover { color: var(--testo); }
.tema input:focus-visible + label { outline: 2px solid var(--accento); outline-offset: 2px; }
.tema input:checked + label { color: var(--su-ancora); font-weight: 720;
  background: linear-gradient(135deg, var(--accento), var(--accento2)); }
.kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; margin-top: 22px; }
.scheda { position: relative; overflow: hidden; border: 1px solid var(--bordo);
  border-radius: 12px; background: linear-gradient(170deg, var(--pannello-alto), var(--pannello) 78%);
  padding: 16px 15px 15px; box-shadow: var(--ombra); transition: border-color .16s; }
.scheda:hover { border-color: var(--bordo2); }
.scheda::before { content: ""; position: absolute; right: 14px; top: 14px; width: 18px; height: 3px;
  border-radius: 2px; background: linear-gradient(90deg, var(--accento), var(--accento2));
  opacity: .9; }
.scheda .etichetta { display: block; color: var(--tenue); font-size: .64rem; font-weight: 720;
  letter-spacing: .12em; text-transform: uppercase; }
.scheda .valore { display: block; margin-top: 5px; font-size: 1.3rem; font-weight: 800;
  letter-spacing: -.02em; font-variant-numeric: tabular-nums;
  overflow-wrap: break-word; overflow-wrap: anywhere; }
section { margin-top: 24px; }
section[id] { scroll-margin-top: 96px; }
.blocco { background: linear-gradient(180deg, var(--pannello-alto), var(--pannello) 96px);
  border: 1px solid var(--bordo); border-radius: var(--raggio);
  padding: 20px 22px; box-shadow: var(--ombra), inset 0 1px 0 color-mix(in srgb, #fff 6%, transparent);
  /* Senza min-width:0 la larghezza minima della tabella delle slide (che
     scorre dentro .elenco) allarga il blocco e la pagina sborda a destra
     sugli schermi stretti. */
  min-width: 0; }
/* Dashboard: a sinistra il tempo e la misura, a destra cosa guardare e i costi. */
.griglia { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr);
  gap: 22px; align-items: start; margin-top: 22px; }
@media (max-width: 920px) { .griglia { grid-template-columns: 1fr; } }
.colonna { display: grid; gap: 22px; align-content: start; }
.griglia section { margin-top: 0; }
.nota-vuota { margin: 0; color: var(--tenue); }
/* Quanto e' misurato: anello delle ancore e verifica del video. */
.salute { display: grid; grid-template-columns: auto 1fr; gap: 26px; align-items: center; }
@media (max-width: 560px) {
  .salute { grid-template-columns: 1fr; justify-items: start; }
  main { padding: 28px 16px 64px; }
  .hero { padding: 22px 18px; }
  /* Su schermo stretto la barra alta (stato + sezioni + tema) resterebbe
     sticky per un quinto della pagina: meglio farla scorrere via. */
  .striscia { position: static; margin-top: 18px; }
  .nav { flex: 1 1 100%; }
  .tema { margin-left: 0; }
  /* I quattro pulsanti del tema su uno schermo da 240px non stanno in una
     riga (269px): senza `flex-wrap` la pagina scorreva di lato. */
  .tema { flex-wrap: wrap; border-radius: 16px; }
  /* Su iPhone la tabella delle slide e il riquadro non devono allargare
     la pagina: il riquadro stringe i margini, la tabella scorre da sola. */
  .blocco { padding: 18px 16px; }
  .elenco { overflow-x: auto; -webkit-overflow-scrolling: touch; }
}
.anello { width: 130px; height: 130px; border-radius: 50%; position: relative; display: grid;
  place-items: center; flex: none;
  background: conic-gradient(from -90deg, var(--accento) calc(var(--pct) * 1%), var(--bordo) 0);
  box-shadow: 0 0 0 1px var(--bordo), 0 10px 24px color-mix(in srgb, var(--accento) 22%, transparent); }
.anello::before { content: ""; position: absolute; top: 14px; right: 14px; bottom: 14px; left: 14px;
  border-radius: 50%; background: var(--pannello);
  box-shadow: inset 0 0 0 1px var(--bordo); }
.anello strong { position: relative; font-size: 1.45rem; font-weight: 820; letter-spacing: -.03em;
  font-variant-numeric: tabular-nums; }
.salute p { margin: 0 0 6px; }
.salute .nota, .frame .nota { color: var(--tenue); font-size: .88rem; margin: 0; line-height: 1.5; }
.frame { margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--bordo2); }
.frame.nudo { margin-top: 0; padding: 0; border-top: 0; }
.barra-frame { height: 9px; border-radius: 999px; background: var(--bordo); overflow: hidden; margin: 10px 0; }
.barra-frame i { display: block; height: 100%; border-radius: 999px;
  background: linear-gradient(90deg, var(--accento), var(--accento2)); }
/* Riga di tempo in SVG: le posizioni sono numeri, non percentuali di flex. */
.tempo-svg { display: block; width: 100%; height: auto; margin-top: 4px; overflow: visible;
  padding: 8px 6px 2px; border: 1px solid color-mix(in srgb, var(--bordo) 75%, transparent);
  border-top: 2px solid var(--accento2);
  border-radius: 8px; background: color-mix(in srgb, var(--bg2) 62%, transparent); }
.tempo-svg .segmento { stroke: var(--bg2); stroke-width: 2; transition: opacity .15s; }
.tempo-svg .segmento.ancora { fill: var(--ancora); }
.tempo-svg .segmento.stimata { fill: var(--stimata); }
.tempo-svg a:hover .segmento, .tempo-svg .segmento:hover { opacity: .78; }
.tempo-svg .verdetto-disallineata { stroke: var(--ko); stroke-width: 3.5; }
.tempo-svg .verdetto-incerto { stroke: var(--attesa); stroke-width: 3.5; }
.tempo-svg .numero { font-size: 12.5px; font-weight: 820; fill: var(--su-ancora); pointer-events: none;
  font-variant-numeric: tabular-nums; }
.tempo-svg .numero.stimata { fill: var(--testo); }
.tempo-svg .scarto { fill: var(--ko); opacity: .95; }
.tempo-svg .marker { stroke: var(--attesa); stroke-width: 2.2; opacity: .95; }
.tempo-svg .punto { fill: var(--attesa); }
.tempo-svg line { stroke: var(--bordo2); stroke-width: 1; }
.tempo-svg text.tacca { fill: var(--tenue); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.tempo-svg a { text-decoration: none; cursor: pointer; }
.tempo-svg a:focus-visible { outline: none; }
.tempo-svg a:focus-visible rect { stroke: var(--accento); stroke-width: 3; }
.legenda-timeline { display: flex; flex-wrap: wrap; gap: 8px 20px; margin: 14px 0 0;
  color: var(--tenue); font-size: .82rem; }
.chiave { display: inline-block; width: 11px; height: 11px; border-radius: 999px;
  margin-right: 6px; vertical-align: -1px; }
.chiave.ancora { background: var(--ancora); }
.chiave.stimata { background: var(--stimata); }
.chiave.ko { background: transparent; box-shadow: inset 0 0 0 2px var(--ko); }
.chiave.attesa { background: transparent; box-shadow: inset 0 0 0 2px var(--attesa); }
/* Elenco delle slide: la stessa sequenza della riga di tempo, in tabella. */
.elenco { margin: 18px 0 0; border-top: 1px solid var(--bordo2); padding-top: 14px; }
.elenco summary { cursor: pointer; color: var(--tenue); font-size: .84rem; font-weight: 640; }
.elenco summary:hover { color: var(--testo); }
.elenco table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: .86rem;
  font-variant-numeric: tabular-nums; }
.elenco th, .elenco td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--bordo); }
.elenco tbody tr:nth-child(odd) { background: color-mix(in srgb, var(--pannello-alto) 60%, transparent); }
.elenco thead th { color: var(--tenue); font-size: .68rem; letter-spacing: .09em;
  text-transform: uppercase; font-weight: 660; }
.elenco tbody th { font-weight: 760; width: 3.2em; }
.elenco tbody tr:last-child th, .elenco tbody tr:last-child td { border-bottom: 0; }
.elenco td a { font-weight: 650; }
.elenco td img.anteprima { display: block; width: 96px; height: auto;
  border: 1px solid var(--bordo); border-radius: 8px; background: var(--pannello-alto); }
.dubbi { margin: 0; padding-left: 22px; }
.dubbi li { margin: 10px 0; }
.dubbi li:last-child { margin-bottom: 0; }
.dubbi.nessuno { list-style: none; padding: 13px 16px; color: var(--ok); font-weight: 660;
  background: color-mix(in srgb, var(--ok) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--ok) 36%, transparent); border-radius: 8px; }
.dubbi.nessuno li { margin: 0; }
.dubbi .suggerimento { display: block; margin-top: 6px; padding: 6px 10px; border-left: 3px solid var(--accento2);
  color: var(--tenue); font-size: .87rem; line-height: 1.5;
  background: color-mix(in srgb, var(--pannello-alto) 60%, transparent); border-radius: 0 8px 8px 0; }
.decisioni { margin: 0; padding-left: 22px; }
.decisioni li { margin: 8px 0; }
.decisioni li:last-child { margin-bottom: 0; }
.tempi { list-style: none; margin: 0; padding: 0; display: grid; gap: 11px; }
.tempi li { display: grid; grid-template-columns: minmax(90px, 128px) 1fr 64px; align-items: center; gap: 12px; }
.tempi .traccia { height: 9px; border-radius: 999px; background: var(--bordo); overflow: hidden; }
.tempi .barra { display: block; height: 100%; border-radius: 999px;
  background: linear-gradient(90deg, var(--accento), var(--accento2)); }
.tempi .cifra { text-align: right; color: var(--tenue); font-variant-numeric: tabular-nums; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 0; padding: 0; list-style: none; }
.chips li { background: var(--pannello-alto); border: 1px solid var(--bordo); border-radius: 999px;
  padding: .26rem .72rem; font-size: .84rem; }
.leggi { margin-top: 42px; padding: 18px 22px; border: 1px solid var(--bordo);
  border-top: 3px solid var(--accento2); border-radius: var(--raggio);
  color: var(--tenue); font-size: .86rem; background: color-mix(in srgb, var(--pannello) 55%, transparent); }
.leggi summary { cursor: pointer; color: var(--testo); font-weight: 660; margin-bottom: 8px; }
.leggi p { margin: 6px 0; max-width: 78ch; }
/* Intestazione che si ripete su OGNI pagina stampata (position: fixed). */
.stampa { display: none; }
/* Copertina di stampa: una pagina di apertura, poi il contenuto. */
.copertina { display: none; }
.copertina-meta { margin: 8px 0 16px; color: var(--tenue); font-size: 1.05rem; }
/* Alto contrasto di sistema (Windows): i colori imposti dal tema grafico
   vincono su tutto; qui si usano solo i colori di sistema, senza decorazioni. */
@media (forced-colors: active) {
  .salta, .scheda, .blocco, .stato, .nav a, .tema, .leggi, .dubbi.nessuno,
  .meta a.video-link { border: 1px solid CanvasText; }
  .meta a.video-link { background: transparent; color: CanvasText; box-shadow: none; }
  .anello { background: none; border: 3px solid Highlight; box-shadow: none; }
  .anello::before { display: none; }
  .tempo-svg .segmento.ancora { fill: Highlight; }
  .tempo-svg .segmento.stimata { fill: GrayText; }
  .tempo-svg .numero, .tempo-svg .numero.stimata { fill: CanvasText; }
  .tempi .barra, .barra-frame i, .marchio { background: Highlight; }
  .marchio::before { background: CanvasText; }
  .scheda::before, .hero::before, .hero::after { display: none; }
  .tema input:checked + label { background: Highlight; color: HighlightText; }
}
@media print {
  /* Anche col tema di sistema scuro la carta e' bianca: qui i colori tornano
     quelli del tema chiaro, o titoli e pillole restano chiari sul foglio. */
  :root, html:has(#tema-chiaro:checked), html:has(#tema-scuro:checked), html:has(#tema-contrasto:checked) {
    --bg: #fff; --bg2: #fff; --pannello: #fff; --pannello-alto: #fff;
    --bordo: #cbd5e1; --bordo2: #94a3b8;
    --testo: #000; --tenue: #475569;
    --accento: #8a2f0f; --accento2: #0e5a70;
    --ok: #166b46; --attesa: #7a5200; --ko: #a11f3a; --prova: #5335a8;
    --ancora: #8a2f0f; --su-ancora: #fff; --stimata: #cbd5e1;
    --ombra: none; --vetro: transparent;
  }
  .salta { display: none; }
  @page { margin: 15mm 14mm; }
  body { background: #fff; color: #000; }
  .stampa { display: block; position: fixed; top: 0; left: 0; right: 0;
    border-bottom: 1px solid #cbd5e1; padding-bottom: 2mm; font-size: 9pt; color: #444; }
  .copertina { display: block; break-after: page; min-height: 60vh; padding-top: 10mm; }
  /* Titolo della copertina stampata: stesso aspetto dell'h1, ma non un secondo
     titolo di primo livello (la pagina ne ha uno solo, quello della testata). */
  .copertina-titolo { margin: 0 0 10px; letter-spacing: -.03em;
    font: 800 2.5rem/1.05 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto,
      "Helvetica Neue", Arial, sans-serif; }
  main { padding-top: 10mm; max-width: none; }
  .hero { border: 0; padding: 0; border-radius: 0; background: none; box-shadow: none; }
  .hero::before, .hero::after { display: none; }
  .meta a.video-link { padding: 0; background: none; color: #000; box-shadow: none; border: 0; }
  .meta a.video-link::before { display: none; }
  .striscia { display: none; }
  .tema { display: none; }
  .elenco { display: none; }
  .leggi { border-style: solid; }
  .griglia { grid-template-columns: 1fr; }
  /* Senza questo, stampanti e "risparmia inchiostro" azzerano i riempimenti
     dell'SVG e le pillole: il foglio resterebbe senza barre e senza stato. */
  .stato, .tempo-svg, .anello, .barra-frame i, .chiave, .marchio {
    -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .blocco, .scheda, .tempo-svg, .chips li { box-shadow: none; }
  .blocco, .scheda { border-color: #ccc; }
  .hero { border-left-color: #000; }
  section { break-inside: avoid; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
  html { scroll-behavior: auto; }
}
/* Fallback per Safari/iOS prima di iOS 16.2: niente color-mix(). Le tinte
   semitrasparenti diventano colori pieni del tema, cosi' stato, avvisi,
   pulsante video e riga di tempo restano leggibili. */
@supports not (color: color-mix(in srgb, red, blue)) {
  body { background-image: linear-gradient(170deg, var(--bg2), var(--bg)); }
  h2::before { background: var(--accento); }
  code { background: var(--pannello-alto); }
  a { text-decoration-color: var(--bordo2); }
  .marchio { background: var(--accento); }
  .marchio::before { background: var(--bg); }
  .hero { background: var(--pannello); }
  .hero::before, .hero::after { display: none; }
  .meta a { border-bottom-color: var(--bordo2); }
  .meta a.video-link { box-shadow: none; }
  .meta a.video-link:hover { border-bottom-color: transparent; }
  .stato.ok { background: var(--pannello-alto); border-color: var(--ok); }
  .stato.prova { background: var(--pannello-alto); border-color: var(--prova); }
  .stato.manca { background: var(--pannello-alto); border-color: var(--attesa); }
  .stato.ko { background: var(--pannello-alto); border-color: var(--ko); }
  .motivo { background: var(--pannello-alto); }
  .avviso { background: var(--pannello-alto); }
  .striscia { box-shadow: none; }
  .nav a:hover { background: var(--pannello-alto); }
  .tema { background: var(--pannello); }
  .blocco { box-shadow: none; }
  .anello { box-shadow: 0 0 0 1px var(--bordo); }
  .tempo-svg { border-color: var(--bordo); background: var(--bg2); }
  .elenco tbody tr:nth-child(odd) { background: var(--pannello-alto); }
  .dubbi.nessuno { background: var(--pannello-alto); border-color: var(--ok); }
  .dubbi .suggerimento { background: var(--pannello-alto); }
  .leggi { background: var(--pannello); }
}
/* Safari/iOS prima del 15.4 non ha :has(): il selettore del tema non
   cambierebbe niente, quindi si nasconde e resta il tema di sistema. */
@supports not selector(:has(*)) {
  .tema { display: none; }
}
/* Stessa soglia per :focus-visible: senza di lui il link "Salta al
   contenuto" non comparirebbe mai e la tastiera non vedrebbe il fuoco. */
@supports not selector(:focus-visible) {
  .salta:focus { top: 14px; }
  a:focus, summary:focus, .tema input:focus + label {
    outline: 2px solid var(--accento); outline-offset: 3px; }
  .tempo-svg a:focus { outline: none; }
  .tempo-svg a:focus rect { stroke: var(--accento); stroke-width: 3; }
}
"""


def _decisioni_della_run(
    anchors: dict[str, Any],
    notes: dict[str, Any],
    transitions: int,
    anchored: int,
) -> list[str]:
    """Le scelte fatte dalla run, in frasi brevi, lette dal solo report.

    Risponde a "perche' questa timeline e' cosi'": confini annunciati o
    stimati, flusso assunto, motore/fallback, beam e zone recuperate, cache
    della trascrizione, override applicati. Niente dati inventati: ogni voce
    compare solo se il report porta il dato corrispondente.
    """
    decisioni: list[str] = []
    if transitions > 0:
        if _tutte_ancorate(anchors):
            decisioni.append(
                f"Tutte le {transitions} transizioni sono fissate dagli annunci del "
                "relatore: nessun confine è stimato dal contenuto."
            )
        elif anchored > 0:
            mancanti = max(0, transitions - anchored)
            decisioni.append(
                f"{anchored} transizioni su {transitions} sono fissate dagli annunci; "
                f"le altre {mancanti} sono stimate dal motore embedding locale."
            )
        else:
            decisioni.append(
                "Nessun annuncio «slide N»: tutti i confini sono stimati dal motore "
                "embedding locale (offline)."
            )
    if notes.get("engine") == "embedding_weak_signal":
        decisioni.append(
            "Il motore embedding locale ha visto un segnale debole: i confini "
            "stimati sono fragili."
        )
    flow = notes.get("flow")
    if isinstance(flow, dict) and flow.get("assumed"):
        scelto = str(flow.get("chosen") or "").strip()
        decisioni.append(
            "Flusso di sincronizzazione assunto"
            + (f" ({scelto})" if scelto else "")
            + ": nessun indizio esplicito nel testo."
        )
    beam = notes.get("beam")
    beam_dict = beam if isinstance(beam, dict) else {}
    scelta = str(beam_dict.get("chosen") or "").strip()
    if scelta == "accurate":
        da_cache = beam_dict.get("accurate_from_cache") is True
        decisioni.append(
            "Trascrizione scelta: decodifica accurata (beam alto)"
            + (", ripresa dalla cache." if da_cache else ", rifatta in questa run.")
        )
    elif scelta == "greedy":
        decisioni.append(
            "Trascrizione scelta: decodifica veloce (greedy), dopo il confronto A/B."
        )
    recuperate = _lista_sicura(beam_dict.get("recovered_slides"))
    if recuperate:
        slides = ", ".join(str(_intero_sicuro(s)) for s in recuperate)
        decisioni.append(
            f"Zone cieche recuperate con la decodifica accurata: slide {slides}."
        )
    if beam_dict.get("zones_after_accurate"):
        decisioni.append(
            "Zone cieche non rifatte dopo la decodifica accurata: copre già "
            "l'audio intero."
        )
    tr = notes.get("trascrizione")
    if isinstance(tr, dict) and scelta != "accurate":
        origine = str(tr.get("origine") or "")
        if origine == "cache_zone":
            decisioni.append(
                "Trascrizione ripresa dalla cache con le zone ricucite: nessuna decodifica."
            )
        elif origine == "cache":
            decisioni.append("Trascrizione ripresa dalla cache: nessuna decodifica.")
        elif origine == "rifatta":
            decisioni.append("Trascrizione rifatta in questa run.")
    fix = notes.get("fix_slide")
    if isinstance(fix, dict):
        slide_fix = _lista_sicura(fix.get("slides"))
        if slide_fix:
            decisioni.append(
                "Correzioni --fix-slide applicate: slide "
                + ", ".join(str(_intero_sicuro(s)) for s in slide_fix)
                + "."
            )
    override = notes.get("timeline_override")
    if isinstance(override, dict):
        mosse = _lista_sicura(override.get("moved"))
        if mosse:
            decisioni.append(
                f"Timeline override applicato: {len(mosse)} confini spostati a mano."
            )
    return decisioni


def _esc(valore: object) -> str:
    """Testo sicuro per un NODO HTML/SVG (fra `<` e `>`).

    Qui `"` e `'` restano leggibili: in un nodo di testo non possono chiudere
    niente. Il report contiene nomi di file scelti dall'utente, quindi `<` e
    `&` vanno comunque neutralizzati.
    """
    return html.escape(str(valore), quote=False)


def _avviso_schema(report: dict[str, object]) -> str:
    """Avviso quando il report e' vecchio, incompleto o di un'altra versione.

    Senza questo, un report scritto prima di un controllo nuovo non aveva i
    campi nuovi e la pagina taceva: sembrava che non ci fosse nulla da dire.
    """
    schema = report.get("schema_report")
    if isinstance(schema, int) and not isinstance(schema, bool) and schema == SCHEMA_REPORT:
        return ""
    if isinstance(schema, int) and not isinstance(schema, bool) and schema > SCHEMA_REPORT:
        testo = (
            "Report creato da una versione più nuova del programma: alcuni dati "
            "potrebbero non essere letti da questa pagina. Aggiorna il programma "
            "oppure rigenera il report con <code>python src/main.py --preview</code>."
        )
    else:
        testo = (
            "Report incompleto o creato da una versione precedente: i controlli "
            "nuovi possono mancare. Rigenera il report con "
            "<code>python src/main.py --preview</code> (oppure con una run completa)."
        )
    return f'<p class="avviso">{testo}</p>'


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


# Le anteprime delle slide viaggiano DENTRO la pagina come data URI: si
# accetta solo un'immagine bitmap in base64 (niente SVG, che puo' portare
# script, e niente schemi eseguibili), con un tetto di lunghezza per voce.
_ANTEPRIMA_RE = re.compile(r"^data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=]+$")
_ANTEPRIMA_MAX_LEN = 200_000


def _anteprime_valide(valore: object) -> dict[int, str]:
    """Solo anteprime ``data:image/...;base64`` con chiave intera positiva."""
    if not isinstance(valore, Mapping):
        return {}
    fuori: dict[int, str] = {}
    for chiave, dato in valore.items():
        if isinstance(chiave, bool):
            continue
        if isinstance(chiave, int):
            numero = chiave
        elif isinstance(chiave, str) and chiave.strip().isdigit():
            numero = int(chiave.strip())
        else:
            continue
        if numero <= 0:
            continue
        if (
            isinstance(dato, str)
            and len(dato) <= _ANTEPRIMA_MAX_LEN
            and _ANTEPRIMA_RE.match(dato)
        ):
            fuori[numero] = dato
    return fuori


# Caratteri che non possono stare in un href costruito dal nome del video:
# `:` (uno schema, es. `javascript:`), i separatori di percorso, gli apici, `#`,
# `?` e `%`. Un frozenset si confronta con la stringa senza costruire set.
_CARATTERI_VIETATI_VIDEO = frozenset(':/\\<>"\'#?%')


def _nome_video_link(nome_video: str) -> str:
    """Nome del video se e' un file semplice adatto a un link, altrimenti vuoto.

    Il report e' input: un nome con `:` (es. `javascript:`) o con separatori
    di percorso non diventa mai un href. Con le parentesi quadre, gli spazi
    e i caratteri accentati il link resta valido perche' l'href viene
    codificato con `quote`.
    """
    nome = nome_video.strip()
    if (
        nome
        and nome not in {".", ".."}
        and nome == Path(nome).name
        and _CARATTERI_VIETATI_VIDEO.isdisjoint(nome)
    ):
        return nome
    return ""


def _video_html(nome_video: str, titolo: str) -> str:
    """Il nome del video: pulsante-link se e' un file semplice, altrimenti testo."""
    nome = _nome_video_link(nome_video)
    if nome:
        return (
            f'<a class="video-link" href="{_esc_attr(quote(nome))}">'
            f"{_esc(nome)}</a>"
        )
    return f"<code>{titolo}</code>"


def _href_tempo(nome: str, secondi: float) -> str:
    """Frammento media (`#t=SECONDI`) per aprire il video a un minuto preciso."""
    return f"{quote(nome)}#t={max(0, int(secondi))}"


def _nav(voci: list[tuple[str, str]]) -> str:
    """Le pillole di navigazione: solo per le sezioni che esistono davvero."""
    if not voci:
        return ""
    link = "".join(f'<a href="#{_esc_attr(ancora)}">{_esc(testo)}</a>' for ancora, testo in voci)
    return f'<nav class="nav" aria-label="Sezioni">{link}</nav>'


def _orologio(secondi: float) -> str:
    """mm:ss per l'asse della riga di tempo (format_time dice "0s", qui serve 0:00).

    Un report sporco puo' avere tempi negativi: `-5 % 60` in Python da' 55 e
    l'etichetta diventerebbe "-1:55". Si parte da zero.
    """
    secondi = max(0.0, secondi)
    minuti = int(secondi // 60)
    return f"{minuti}:{int(secondi % 60):02d}"


def _salute(transitions: int, anchored: int, frame_check: object) -> str:
    """Il pannello "quanto e' misurato": anello delle ancore + verifica del video."""
    pezzi: list[str] = []
    if transitions:
        percentuale = max(0, min(100, round(anchored / transitions * 100)))
        pezzi.append(
            f'<div class="anello" style="--pct:{percentuale}" role="img" '
            f'aria-label="{anchored} confini su {transitions} misurati a voce">'
            f"<strong>{anchored}/{transitions}</strong></div>"
        )
        pezzi.append(
            "<div><p><strong>Confini misurati a voce</strong></p>"
            f'<p class="nota">{transitions - anchored} su {transitions} sono stimati dal '
            "contenuto: nella riga di tempo sono in verde.</p></div>"
        )
    corpo = f'<div class="salute">{"".join(pezzi)}</div>' if pezzi else ""

    controllati = (
        _intero_sicuro(frame_check.get("checked")) if isinstance(frame_check, dict) else 0
    )
    if controllati > 0 and isinstance(frame_check, dict):
        # Un report sporco non deve dire "9 frame coerenti su 4": il numero
        # dei coerenti si ferma a quelli controllati davvero.
        coerenti = max(0, min(controllati, _intero_sicuro(frame_check.get("coherent"))))
        percentuale = max(0, min(100, round(coerenti / controllati * 100)))
        brutti = frame_check.get("mismatches")
        quanti = len(brutti) if isinstance(brutti, (list, tuple)) else 0
        nota = "Ogni slide a schermo e' quella dichiarata dalla timeline."
        if quanti:
            # I frame della verifica stanno nella cache (--verify-video), non
            # in .analysis_frames/ (quelli li scrive lo strumento analysis_sync).
            verbo = "segmento non corrisponde" if quanti == 1 else "segmenti non corrispondono"
            nota = (
                f"{quanti} {verbo} alla slide dichiarata: i frame sono "
                "in .cache/verify_frames/, da guardare a occhio."
            )
        corpo += (
            f'<div class="{"frame" if pezzi else "frame nudo"}"><p><strong>Verifica del video</strong> — '
            f"{coerenti} su {controllati} frame coerenti</p>"
            f'<div class="barra-frame"><i style="width:{percentuale}%"></i></div>'
            f'<p class="nota">{_esc(nota)}</p></div>'
        )
    if not corpo:
        return ""
    return f'<section id="salute" class="blocco"><h2>Quanto è misurato</h2>{corpo}</section>'


def _timeline(
    segmenti: list[dict[str, Any]],
    senza: list[int],
    mentions_off: object,
    totale: float,
    nome_video: str = "",
    anteprime: Mapping[int, str] | None = None,
) -> str:
    """La riga di tempo in SVG: barre, tacche degli annunci, asse dei minuti.

    SVG e non flex: ogni barra comincia dove comincia DAVVERO (x in unita' di
    tempo, non "il 5% circa"), le tacche cadono al pixel giusto e la pagina
    stampa senza sorprese. Nessuno script: `<title>` nativo per l'hover.
    Se il nome del video e' sicuro, barre e orari aprono il video al minuto.

    ``anteprime`` (facoltativo): data URI per numero di slide. Quando ci sono,
    l'elenco in tabella guadagna la colonna con la miniatura di ogni pagina:
    la sequenza si controlla a occhio senza aprire il video.
    """
    if not segmenti:
        return ""
    durata_totale = totale or 1.0
    larghezza = 1000.0
    scala = larghezza / durata_totale
    altezza = 54.0
    mini = _anteprime_valide(anteprime)
    con_anteprime = bool(mini)
    colonna_anteprima = '<th scope="col">Anteprima</th>' if con_anteprime else ""
    nome_link = _nome_video_link(nome_video)
    # Il nome del video e' lo stesso per tutte le righe: `quote` si fa una
    # volta, non a ogni barra e a ogni orario (erano 2 chiamate per slide).
    quotato = quote(nome_link) if nome_link else ""

    def href_tempo(secondi: float) -> str:
        return f"{quotato}#t={max(0, int(secondi))}"

    pezzi: list[str] = []
    righe_tabella: list[str] = []
    senza_set = set(senza)
    for segmento in segmenti:
        numero = _intero_sicuro(segmento.get("slide"))
        inizio = _float_sicuro(segmento.get("start"))
        fine = _float_sicuro(segmento.get("end"))
        durata = max(0.0, fine - inizio)
        stimata = numero in senza_set
        verdetto_grezzo = segmento.get("verdict")
        # Un report scritto a mano puo' avere qui un dict o una lista:
        # `in {"disallineata", "incerto"}` su un valore non hashable
        # solleverebbe TypeError e cancellerebbe l'intera pagina.
        verdetto = verdetto_grezzo if isinstance(verdetto_grezzo, str) else ""
        # Elenco in tabella: la stessa sequenza della riga di tempo, ma in
        # numeri leggibili (anche da chi usa un lettore di schermo o stampa).
        confine = "stimata dal contenuto" if stimata else "annunciata a voce"
        if verdetto in {"disallineata", "incerto"}:
            confine += f" · verdetto: {verdetto}"
        orario_testo = _orologio(inizio)
        if quotato:
            orario = (
                f'<a href="{_esc_attr(href_tempo(inizio))}" '
                f'title="{_esc_attr(f"Apri il video al minuto {orario_testo} (slide {numero})")}">'
                f"{_esc(orario_testo)}</a>"
            )
        else:
            orario = _esc(orario_testo)
        cella_anteprima = ""
        if con_anteprime:
            dato = mini.get(numero)
            if dato:
                cella_anteprima = (
                    f'<td><img class="anteprima" src="{_esc_attr(dato)}" alt="" '
                    'width="96" height="54" loading="lazy"></td>'
                )
            else:
                cella_anteprima = "<td></td>"
        righe_tabella.append(
            f'<tr><th scope="row">{numero}</th>{cella_anteprima}<td>{orario}</td>'
            f"<td>{format_time(durata)}</td><td>{_esc(confine)}</td></tr>"
        )
        # Una barra non esce dal viewBox: con molte slide da pochi secondi la
        # larghezza minima di 2 unita' la spingerebbe oltre il bordo destro.
        x = inizio * scala
        if x < 0 or x >= larghezza:
            continue
        larghezza_barra = min(larghezza - x, max(2.0, durata * scala))
        classi = "segmento " + ("stimata" if stimata else "ancora")
        if verdetto in {"disallineata", "incerto"}:
            classi += f" verdetto-{verdetto}"
        descrizione = (
            f"Slide {numero} · {format_time(inizio)} → {format_time(fine)} "
            f"({format_time(durata)})"
        )
        rettangolo = (
            f'<rect class="{classi}" x="{x:.2f}" y="0" width="{larghezza_barra:.2f}" '
            f'height="{altezza:.0f}" rx="5"><title>{_esc(descrizione)}</title></rect>'
        )
        if verdetto in {"disallineata", "incerto"}:
            # Un click porta ai dubbi ("Cosa guardare a mano"): il sospetto si
            # spiega sotto, e senza una riga di JavaScript.
            pezzi.append(
                f'<a href="#mano" aria-label="Vai ai dubbi per la slide {numero}">'
                f"{rettangolo}</a>"
            )
        elif nome_link:
            pezzi.append(
                f'<a href="{_esc_attr(href_tempo(inizio))}" '
                f'aria-label="Apri il video al minuto {orario_testo} (slide {numero})">'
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
        x_inizio = max(0.0, min(min(annuncio, mostrato) * scala, larghezza))
        larghezza_scarto = max(0.0, min(larghezza - x_inizio, max(1.0, abs(mostrato - annuncio) * scala)))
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
        'role="group" aria-label="Sequenza delle slide e loro durata">'
        + "".join(pezzi) + "</svg>"
        '<p class="legenda-timeline">'
        '<span><span class="chiave ancora"></span>annunciata a voce</span>'
        '<span><span class="chiave stimata"></span>stimata dal contenuto</span>'
        '<span><span class="chiave ko"></span>disallineata</span>'
        '<span><span class="chiave attesa"></span>incerta</span>'
        "</p>"
        # L'elenco si apre da solo quando ci sono le anteprime: sono il motivo
        # per cui guardare quella tabella, e dentro un <details> chiuso nessuno
        # le avrebbe viste.
        f'<details class="elenco"{" open" if con_anteprime else ""}>'
        f"<summary>Elenco delle slide ({len(segmenti)})</summary>"
        # Nome accessibile della tabella: i lettori di schermo la annunciano
        # come "tabella" e basta, senza dire a cosa serve.
        '<table aria-label="Elenco delle slide"><thead><tr><th scope="col">Slide</th>'
        f"{colonna_anteprima}"
        '<th scope="col">Inizio</th>'
        '<th scope="col">Durata</th><th scope="col">Confine</th></tr></thead><tbody>'
        + "".join(righe_tabella)
        + "</tbody></table></details></section>"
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


def _anchors_condivisi(valore: object) -> object:
    """Anchors senza percorsi delle anteprime (dati locali) per la copia condivisa."""
    if not isinstance(valore, dict):
        return valore
    anchors = dict(valore)
    if isinstance(anchors.get("mentions_off"), list):
        voci: list[object] = []
        for voce in anchors["mentions_off"]:
            if isinstance(voce, dict):
                copia = dict(voce)
                copia.pop("preview", None)
                voci.append(copia)
            else:
                voci.append(voce)
        anchors["mentions_off"] = voci
    return anchors


def _note_condivise(valore: object) -> object:
    """Note senza nomi corretti e titoli delle slide per la copia condivisa."""
    if not isinstance(valore, dict):
        return valore
    note = dict(valore)
    note.pop("correzioni_nomi", None)
    note.pop("sorgenti", None)
    if "anchors" in note:
        note["anchors"] = _anchors_condivisi(note["anchors"])
    mai_discusse = note.get("pagine_mai_discusse")
    if isinstance(mai_discusse, list):
        voci: list[object] = []
        for voce in mai_discusse:
            if isinstance(voce, dict):
                copia = dict(voce)
                copia["titolo"] = ""
                voci.append(copia)
            else:
                voci.append(voce)
        note["pagine_mai_discusse"] = voci
    return note


def _report_condiviso(report: dict[str, object]) -> dict[str, object]:
    """Copia del report senza sorgenti, percorsi, nomi corretti e titoli."""
    pulito = dict(report)
    pulito.pop("sorgenti", None)
    pulito.pop("correzioni_nomi", None)
    if "anchors" in pulito:
        pulito["anchors"] = _anchors_condivisi(pulito["anchors"])
    if "notes" in pulito:
        pulito["notes"] = _note_condivise(pulito["notes"])
    mai_discusse = pulito.get("pagine_mai_discusse")
    if isinstance(mai_discusse, list):
        voci: list[object] = []
        for voce in mai_discusse:
            if isinstance(voce, dict):
                copia = dict(voce)
                copia["titolo"] = ""
                voci.append(copia)
            else:
                voci.append(voce)
        pulito["pagine_mai_discusse"] = voci
    return pulito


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
    if _e_nessun_dubbio(dubbi):
        if dubbi[0].startswith("Nessuna pagina"):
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
        "in .cache/verify_frames/."
    ),
    "verifica_frame_fallita": (
        "Il video esiste ma non è certificato: guardalo. I fotogrammi sospetti sono "
        "in .cache/verify_frames/."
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
        # Solo la coda dello storico: il file cresce a ogni run e la pagina
        # non ha bisogno di caricarlo tutto per trovare l'ultima riga valida.
        righe = ultime_righe(cache_dir / "timing_history.jsonl", 200)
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


def _confronto_confini(report: dict[str, object], cache_dir: Path | None) -> str:
    """'Rispetto alla run precedente: N confini spostati, ...' oppure ''.

    Legge il report della run precedente conservato in
    ``sync_report_precedente.json`` (scritto da ``pipeline_cache`` prima di
    sovrascrivere il report corrente). Serve a rendere visibili le regressioni
    di timeline, non solo quelle dei tempi.
    """
    if cache_dir is None:
        return ""
    try:
        precedente = json.loads((Path(cache_dir) / "sync_report_precedente.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(precedente, dict):
        return ""
    # Lo snapshot puo' essere il marcatore di una run interrotta: nessuna
    # timeline, solo `motivo_interruzione`. Tacere farebbe credere a un
    # confronto fatto, quindi la pagina dice che il confronto non c'e'.
    if not _lista_sicura(precedente.get("segments")) and (
        precedente.get("motivo_interruzione") or precedente.get("senza_video")
    ):
        motivo = str(precedente.get("motivo_interruzione") or "").strip()
        return "Nessun confronto con la run precedente: era interrotta" + (
            f" ({motivo})." if motivo else "."
        )

    def _mappa(segmenti: list[object]) -> dict[int, float]:
        risultato: dict[int, float] = {}
        for voce in segmenti:
            if not isinstance(voce, dict):
                continue
            slide = voce.get("slide")
            inizio = voce.get("start")
            if isinstance(slide, bool) or not isinstance(slide, int):
                continue
            valore = numero_finito(inizio)
            if valore is None:
                continue
            risultato[slide] = valore
        return risultato

    attuali = _mappa(_lista_sicura(report.get("segments")))
    vecchi = _mappa(_lista_sicura(precedente.get("segments")))
    if not attuali or not vecchi:
        return ""

    spostati = 0
    massimo = 0.0
    for slide, inizio in attuali.items():
        if slide not in vecchi:
            continue
        scarto = abs(inizio - vecchi[slide])
        if scarto >= 0.5:
            spostati += 1
            if scarto > massimo:
                massimo = scarto
    pezzi: list[str] = []
    if spostati:
        pezzi.append(f"{spostati} confine/i spostato/i (max {massimo:.1f}s)")
    else:
        pezzi.append("confini invariati")
    n_attuali = len(attuali)
    n_vecchi = len(vecchi)
    if n_attuali != n_vecchi:
        pezzi.append(f"slide {n_vecchi} -> {n_attuali}")
    durata_attuale = report.get("audio_duration")
    durata_vecchia = precedente.get("audio_duration")
    attuale_d = numero_finito(durata_attuale)
    vecchia_d = numero_finito(durata_vecchia)
    if attuale_d is not None and vecchia_d is not None:
        scarto_durata = attuale_d - vecchia_d
        if abs(scarto_durata) >= 0.5:
            pezzi.append(f"durata audio {scarto_durata:+.1f}s")
    return "Rispetto alla run precedente: " + ", ".join(pezzi) + "."


def _confronto_tempi(tempi: dict[str, object], cache_dir: Path | None) -> str:
    """'Rispetto alla run precedente: trascrizione -8 s, ...' oppure ''."""
    precedente = _storico_tempi(cache_dir)
    if not precedente:
        return ""
    # Nome della fase nel report -> nome della fase nello storico.
    mappa = {"ocr": "ocr", "trascrizione": "transcribe", "sincronizzazione": "sync"}
    coppie: list[tuple[str, float, float]] = []
    for nome, chiave in mappa.items():
        if nome not in tempi:
            continue
        attuale_grezzo = tempi[nome]
        prima_grezza = precedente.get(chiave)
        # Una fase assente o sporca (in questa run o nello storico) non
        # equivale a 0 secondi: inventare un delta da zero faceva dire
        # "+207 s" a ogni run nuova o un numero senza senso con NaN.
        attuale = numero_finito(attuale_grezzo)
        prima = numero_finito(prima_grezza)
        if attuale is None or prima is None:
            continue
        coppie.append((nome, attuale, prima))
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
    condiviso: bool = False,
    anteprime: Mapping[int, str] | None = None,
) -> str:
    """La pagina HTML del riepilogo: stessa sostanza del markdown, in una UI.

    Perche' un file HTML e non un'applicazione: la pipeline e' un CLI, e il
    foglio si guarda accanto al video. La pagina e' AUTOCONSISTENTE (nessun
    font, script o immagine esterna: si apre offline, anche da una chiavetta),
    segue il tema chiaro/scuro di sistema e stampa bene. Ogni valore che
    arriva dal report passa da ``html.escape``. Con ``condiviso`` escono i
    dati personali: percorsi, nomi dei file, titoli, trascrizione e allegati
    (e anche le anteprime delle slide, che sono immagini del materiale).
    """
    if condiviso:
        report = _report_condiviso(report)
        nome_video = ""
        data = ""
    # Le anteprime non entrano mai nella copia condivisibile: sono il
    # contenuto delle slide, non un numero.
    anteprime_valide = {} if condiviso else _anteprime_valide(anteprime)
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
    # I salti al minuto valgono solo se il video esiste e la pagina non e' condivisa.
    video_per_link = nome_video if (video_presente and not dry_run and not motivo and not condiviso) else ""
    if segmenti:
        timeline = _timeline(
            segmenti, senza, mentions_off, totale, video_per_link, anteprime_valide
        )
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
            f'<span class="traccia"><span class="barra" '
            f'style="width:{(valore / massimo * 100):.1f}%"></span></span>'
            f'<span class="cifra">{format_time(valore)}</span></li>'
            for nome, valore in voci_tempi
        )
        confronto = _confronto_tempi(tempi, cache_dir)
        confronto_confini = _confronto_confini(report, cache_dir)
        note_confronto = [c for c in (confronto, confronto_confini) if c]
        nota_confronto = "".join(
            f'<p class="nota">{_esc(c)}</p>' for c in note_confronto
        )
        tempi_html = (
            f'<section id="tempi" class="blocco"><h2>Tempi della run</h2>'
            f'<ul class="tempi">{righe_tempi}</ul>{nota_confronto}</section>'
        )

    # "Cosa guardare a mano": verde quando non c'e' nulla da controllare.
    voci_da_guardare = _voci_da_guardare(pagine, anchors, notes, video_per_link)
    da_guardare = [riga for riga, _ in voci_da_guardare]
    classe_dubbi = "dubbi nessuno" if _e_nessun_dubbio(da_guardare) else "dubbi"
    elenco_dubbi = "".join(
        f"<li>{_esc(riga)}"
        + (f'<span class="suggerimento">{sug}</span>' if sug else "")
        + "</li>"
        for riga, sug in voci_da_guardare
    )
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

    decisioni = _decisioni_della_run(anchors, notes, transitions, anchored)
    decisioni_html = ""
    if decisioni:
        voci_decisioni = "".join(f"<li>{_esc(d)}</li>" for d in decisioni)
        decisioni_html = (
            '<section id="decisioni" class="blocco"><h2>Decisioni della run</h2>'
            f'<ul class="decisioni">{voci_decisioni}</ul></section>'
        )

    sorgenti = report.get("sorgenti")
    pezzi: list[str] = []
    if condiviso:
        sorgenti_html = "sorgenti e nomi dei file omessi in questa copia"
    else:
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
    if decisioni:
        voci_nav.append(("decisioni", "Decisioni"))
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
            f"{dubbi_html}{decisioni_html}{tempi_html}{correzioni_html}"
        )
    else:
        corpo_html = (
            f'<div class="kpi">{schede_html}</div>'
            '<div class="griglia">'
            f'<div class="colonna">{salute}{timeline}</div>'
            f'<div class="colonna">{dubbi_html}{decisioni_html}{tempi_html}{correzioni_html}</div>'
            "</div>"
        )

    titolo = _esc(nome_video or "Riepilogo della lezione")
    video_link = "non incluso in questa copia" if condiviso else _video_html(nome_video, titolo)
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
    avviso_html = _avviso_schema(report)
    if condiviso:
        avviso_html = (
            '<p class="avviso">Versione condivisibile: percorsi, nomi dei file, '
            "titoli delle slide e trascrizione omessi.</p>"
        ) + avviso_html
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="sync-video">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="{tema.SCURO['bg']}" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="{tema.CHIARO['bg']}" media="(prefers-color-scheme: light)">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>Riepilogo · {titolo}</title>
<style>{_CSS_RIEPILOGO}</style>
</head>
<body>
<a class="salta" href="#contenuto">Salta al contenuto</a>
<main id="contenuto">
<div class="stampa"><span class="marchio" aria-hidden="true"></span>Sync Video · Riepilogo · <span>{titolo}</span></div>
<section class="copertina">
<p class="occhiello"><span class="marchio" aria-hidden="true"></span>Sync Video · riepilogo della lezione</p>
<p class="copertina-titolo">Riepilogo della lezione</p>
<p class="copertina-meta">{meta_html}</p>
<p class="verdetto">{_esc(verdetto)}</p>
<p class="sintesi">{sintesi}</p>
<p class="meta">Video: {video_link}</p>
<p class="stato {stato}">{_esc(_testo_stato(motivo, dry_run, video_presente))}</p>
</section>
<header class="hero" data-stato="{stato}">
<div>
<p class="occhiello"><span class="marchio" aria-hidden="true"></span>Sync Video · riepilogo della lezione</p>
<h1>Riepilogo della lezione</h1>
<p class="sorgenti">{sorgenti_html}</p>
<p class="verdetto">{_esc(verdetto)}</p>
<p class="sintesi">{sintesi}</p>
<p class="meta">Video: {video_link}{meta_finale}</p>
</div>
</header>
{motivo_html}
{avviso_html}
<div class="striscia">
<p class="stato {stato}">{_esc(_testo_stato(motivo, dry_run, video_presente))}</p>
{_nav(voci_nav)}
<div class="tema" role="group" aria-label="Tema della pagina">
<input type="radio" name="tema" id="tema-auto" checked><label for="tema-auto">Auto</label>
<input type="radio" name="tema" id="tema-chiaro"><label for="tema-chiaro">Chiaro</label>
<input type="radio" name="tema" id="tema-scuro"><label for="tema-scuro">Scuro</label>
<input type="radio" name="tema" id="tema-contrasto"><label for="tema-contrasto">Contrasto</label>
</div>
</div>
{corpo_html}
<details class="leggi" open>
<summary>Come si legge questo foglio</summary>
<p><strong>Le schede</strong> in alto sono i numeri della lezione; <strong>la riga
di tempo</strong> mostra la sequenza delle slide (segno pieno = annunciata a voce,
verde = stimata dal contenuto, bordo rosso o giallo = verdetto sospetto).</p>
<p>Le tacche gialle sono i punti in cui l'annuncio è stato pronunciato; la
barretta rossa è lo scarto rispetto a dove la slide appare.</p>
<p><strong>«Cosa guardare a mano»</strong> elenca le uniche cose che chiedono un
occhio umano: se è verde, non c'è niente da controllare.</p>
<p>Sotto la riga di tempo, <strong>«Elenco delle slide»</strong> riporta per ogni
pagina l'inizio, la durata e il tipo di confine, con l'eventuale verdetto (e,
quando la pagina nasce dalla run, anche la miniatura della slide).
Un clic su una barra o su un orario apre il video a quel minuto.</p>
<p>Il selettore del tema offre <strong>Contrasto</strong> per chi preferisce lettere
e bordi piu' netti; in stampa la pagina usa sempre i colori chiari.</p>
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
    condiviso: bool = False,
    anteprime: Mapping[int, str] | None = None,
) -> Path | None:
    """Scrive `riepilogo.html` (o `riepilogo_condiviso.html`) accanto al video.

    Non interrompe MAI la run. Qualunque errore resta un avviso, compreso un
    report malformato: il file e' una cortesia scritta DOPO il video, e un
    traceback qui rovinerebbe una run gia' riuscita.
    """
    try:
        nome_file = "riepilogo_condiviso.html" if condiviso else "riepilogo.html"
        path = output_path.parent / nome_file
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
                condiviso=condiviso,
                anteprime=anteprime,
            ),
        )
        log.info(
            "   Pagina %s: %s",
            "condivisibile" if condiviso else "della lezione",
            ui.link(str(path), path),
        )
        if not condiviso:
            # Lo stesso riepilogo in forma macchina, scritto INSIEME alla
            # pagina: chi automatizza non deve lanciare un secondo comando per
            # ogni lezione. Best-effort come la pagina: un JSON non scritto non
            # deve togliere valore all'HTML gia' fatto.
            try:
                destinazione_json = percorso_riepilogo_json(output_path)
                atomic_write_text(
                    destinazione_json,
                    json.dumps(
                        riepilogo_json(
                            report,
                            dry_run=dry_run,
                            video_presente=video_presente,
                            cache_dir=cache_dir,
                        ),
                        ensure_ascii=False,
                        indent=2,
                    ),
                )
            except Exception as e:  # noqa: BLE001 - cortesia: mai fatale
                log.warning("   Riepilogo JSON non scritto: %s", e)
        return path
    except Exception as e:  # noqa: BLE001 - cortesia: mai fatale
        log.warning("   Riepilogo non scritto (%s): %s", output_path.parent, e)
        return None


def _anteprime_da_cache(cache_dir: Path) -> dict[int, str]:
    """Le anteprime dell'ultima run salvate in cache, se ci sono.

    Serve a ``--solo-riepilogo``: la pagina rigenerata dal solo report resta
    con le miniature delle slide invece di perderle a ogni rigenerazione.
    """
    try:
        from pipeline_cache import load_cache
    except Exception:  # noqa: BLE001 - best-effort: la pagina si scrive lo stesso
        return {}
    dati = load_cache("anteprime_slide", cache_dir)
    if not isinstance(dati, dict):
        return {}
    return _anteprime_valide(dati.get("anteprime"))


def _carica_report(cache_dir: Path) -> dict[str, object] | None:
    """Legge ``sync_report.json`` dalla cache; None (col perche' nel log) se manca.

    Una sola lettura per ``--solo-riepilogo``, ``--riepilogo-condivisibile`` e
    ``--riepilogo-json``: prima il blocco era copiato e i comandi potevano
    divergere nel messaggio d'errore o nel trattare un JSON che non e' oggetto.
    """
    report_path = cache_dir / "sync_report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.error("Nessun report da leggere in %s: %s", report_path, e)
        log.error("Lancia prima la pipeline (anche con --dry-run).")
        return None
    if not isinstance(report, dict):
        log.error("%s non contiene un report.", report_path)
        return None
    return report


def _dry_run_dal_report(report: Mapping[str, object]) -> bool:
    """True se il report descrive una run senza video (dry-run o anteprima).

    Un abort (``motivo_interruzione``) NON e' un dry-run: il video non c'e' per
    un altro motivo, e chiamarlo "prova a secco" sarebbe falso (vedi il
    commento storico dentro ``rigenera``).
    """
    interrotto = bool(report.get("motivo_interruzione"))
    return bool(report.get("senza_video") or report.get("anteprima")) and not interrotto


def rigenera(cache_dir: Path, output_path: Path, *, condiviso: bool = False) -> int:
    """Riscrive `riepilogo.html` dal report dell'ultima run (`--solo-riepilogo`).

    Esce 0 se il file e' scritto, 1 se manca il report: la pipeline non gira,
    quindi costa un secondo invece di una trascrizione.
    """
    report = _carica_report(cache_dir)
    if report is None:
        return 1
    # `--solo-riepilogo` NON deve cancellare il verdetto "video non creato"
    # di un --dry-run/--preview: il report lo dice, e un video vecchio che
    # sta ancora nella cartella non lo rende valido per quella timeline.
    # Se il video manca SENZA che il report sia un dry-run, resta il messaggio
    # diverso ("assente dalla cartella"): sono due situazioni distinte.
    dry_run = _dry_run_dal_report(report)
    anteprime = {} if condiviso else _anteprime_da_cache(cache_dir)
    return 0 if scrivi_riepilogo(
        report,
        output_path,
        dry_run=dry_run,
        video_presente=output_path.exists(),
        cache_dir=cache_dir,
        condiviso=condiviso,
        anteprime=anteprime,
    ) is not None else 1


# Schema del riepilogo macchina (riepilogo.json): cambia solo se cambiano i
# campi in modo incompatibile. Chi legge il file controlla questo numero.
SCHEMA_JSON = 1


def _testo_semplice(testo: str) -> str:
    """Testo nudo: via i tag HTML dei suggerimenti, spazi compattati."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", testo)).strip()


def _stato_macchina(motivo: str, dry_run: bool, video_presente: bool) -> str:
    """Lo stato in una parola per gli strumenti (la pagina ha la sua frase)."""
    if motivo:
        return "interrotta"
    if dry_run:
        return "dry_run"
    if not video_presente:
        return "video_assente"
    return "video_pronto"


def riepilogo_json(
    report: dict[str, object],
    *,
    dry_run: bool = False,
    video_presente: bool = True,
    cache_dir: Path | None = None,
) -> dict[str, object]:
    """Il riepilogo dell'ultima run in forma macchina-leggibile.

    Stessa sostanza della pagina (stato, verdetto, numeri, confini, voci da
    guardare, verifica del video) ma senza HTML: serve a chi vuole controllare
    molte lezioni in blocco o ripescare un numero da uno script. Le derivazioni
    sono quelle di ``riepilogo_html`` (``_dati``, ``_voci_da_guardare``,
    ``_verdetto``): due fonti darebbero due verita' diverse.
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
        _mentions_off,
    ) = _dati(report, dry_run)
    # video_per_link vuoto: i suggerimenti con il link al minuto sono per la
    # pagina, qui non serve un href (resta la frase).
    voci_da_guardare = _voci_da_guardare(pagine, anchors, notes, "")
    da_guardare = [riga for riga, _ in voci_da_guardare]
    verdetto = _verdetto(
        motivo=motivo,
        dry_run=dry_run,
        video_presente=video_presente,
        transitions=transitions,
        anchored=anchored,
        dubbi=da_guardare,
    )
    tempi_grezzi = notes.get("tempi")
    tempi = tempi_grezzi if isinstance(tempi_grezzi, dict) else {}
    correzioni_grezze = notes.get("correzioni_nomi")
    correzioni = (
        list(correzioni_grezze) if isinstance(correzioni_grezze, (list, tuple)) else []
    )
    verifica: dict[str, object] | None = None
    if isinstance(frame_check, dict):
        controllati = _intero_sicuro(frame_check.get("checked"))
        if controllati > 0:
            brutti = frame_check.get("mismatches")
            verifica = {
                "controllati": controllati,
                "coerenti": max(
                    0, min(controllati, _intero_sicuro(frame_check.get("coherent")))
                ),
                "disallineati": len(brutti) if isinstance(brutti, (list, tuple)) else 0,
            }
    return {
        "schema": SCHEMA_JSON,
        "versione": str(report.get("versione") or ""),
        "stato": _stato_macchina(motivo, dry_run, video_presente),
        "motivo": motivo,
        "dry_run": bool(dry_run),
        "verdetto": verdetto,
        "pagine": pagine,
        "parlato_sec": round(totale, 3),
        "durata_media_sec": round(media, 3),
        "pagina_piu_breve": {
            "slide": _intero_sicuro(corto.get("slide")),
            "durata_sec": round(minima, 3),
        },
        "ancore": {
            "transizioni": transitions,
            "misurate": anchored,
            "senza_annuncio": senza,
        },
        "segmenti": [
            {
                "slide": _intero_sicuro(s.get("slide")),
                "inizio_sec": _float_sicuro(s.get("start")),
                "fine_sec": _float_sicuro(s.get("end")),
                "durata_sec": _float_sicuro(s.get("duration")),
                "verdetto": str(s.get("verdict") or ""),
            }
            for s in segmenti
        ],
        "da_guardare": [
            {"voce": _testo_semplice(riga), "suggerimento": _testo_semplice(sug)}
            for riga, sug in voci_da_guardare
        ],
        "decisioni": [
            _testo_semplice(d)
            for d in _decisioni_della_run(anchors, notes, transitions, anchored)
        ],
        "tempi": {
            nome: _float_sicuro(tempi[nome])
            for nome in TempiPerFase.__annotations__
            if nome in tempi
        },
        "verifica_video": verifica,
        "correzioni_nomi": [str(c) for c in correzioni],
        # Stessa frase della pagina ("1 confine/i spostato/i..."): stringa
        # vuota quando non c'e' uno snapshot della run precedente o quando lo
        # snapshot e' il marcatore di una run interrotta.
        "confronto_precedente": _confronto_confini(report, cache_dir),
    }


def percorso_riepilogo_json(output_path: Path) -> Path:
    """``riepilogo.json`` accanto al video, come ``riepilogo.html``."""
    return output_path.parent / "riepilogo.json"


def rigenera_json(cache_dir: Path, output_path: Path) -> int:
    """Scrive ``riepilogo.json`` dal report dell'ultima run (``--riepilogo-json``).

    Come ``rigenera`` per la pagina: niente pipeline, esce 0 se il file e'
    scritto e 1 se il report manca o non e' leggibile.
    """
    report = _carica_report(cache_dir)
    if report is None:
        return 1
    dry_run = _dry_run_dal_report(report)
    dati = riepilogo_json(
        report, dry_run=dry_run, video_presente=output_path.exists(), cache_dir=cache_dir
    )
    destinazione = percorso_riepilogo_json(output_path)
    try:
        atomic_write_text(destinazione, json.dumps(dati, ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 - cortesia: mai fatale
        log.warning("   Riepilogo JSON non scritto (%s): %s", destinazione.parent, e)
        return 1
    log.info("   Riepilogo JSON: %s", ui.link(str(destinazione), destinazione))
    return 0
