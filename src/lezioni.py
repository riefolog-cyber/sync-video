#!/usr/bin/env python3
"""Elenco delle lezioni create con ``--lezione``.

Non avvia la pipeline e non importa nulla di pesante: legge solo la cartella
``lezioni/`` e dice, per ogni lezione, se ci sono video, riepilogo e report.
Serve a ritrovare le lezioni senza aprire il file explorer.
"""

from __future__ import annotations

import html
import json
import time
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import config
import tema
import ui
from numeri_json import numero_finito


class LezioneInfo(NamedTuple):
    nome: str
    video: str | None
    riepilogo: bool
    report: bool
    data: str = ""
    # Esito della lezione da `riepilogo.json` (``stato:N`` con N voci da
    # guardare), vuoto se il file non c'e' o non si legge.
    esito: str = ""
    # 'confini invariati' / '1 confine spostato (max 8.5s)': confronto della
    # timeline con la run precedente della stessa lezione, vuoto se non c'e'.
    confronto: str = ""
    # Stato di `riepilogo.json`: 'ok', 'assente' o 'rotto'. Serve a --ripresa
    # per distinguere un file mai scritto da uno illeggibile: il primo e' una
    # lezione vecchia, il secondo va rigenerato con una nuova run.
    riepilogo_json: str = ""


def _mtime_sicuro(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return float("-inf")


def _data_cartella(cartella: Path) -> str:
    """Data dell'ultima modifica della cartella (gg/mm/aaaa), o stringa vuota."""
    quando = _mtime_sicuro(cartella)
    if quando == float("-inf"):
        return ""
    return time.strftime("%d/%m/%Y", time.localtime(quando))


def _video_della_lezione(cartella: Path) -> str | None:
    preferito = cartella / "video_finale.mp4"
    try:
        if preferito.is_file():
            return preferito.name
        video = max(
            (p for p in cartella.glob("*.mp4") if p.is_file() and "precedente" not in p.name),
            key=_mtime_sicuro,
            default=None,
        )
    except OSError:
        return None
    if video is None or _mtime_sicuro(video) == float("-inf"):
        return None
    return video.name


def _esiste(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _esito_e_stato_riepilogo(cartella: Path) -> tuple[str, str]:
    """Esito (``stato:N``) e stato del file (``ok``/``assente``/``rotto``).

    ``riepilogo.json`` lo scrivono la run e ``--riepilogo-json``: qui si legge
    solo, in modo tollerante (file assente, JSON rotto, campi strani -> "");
    l'indice non deve mai cadere per un file di troppo. ``N`` sono le voci in
    ``da_guardare``. Lo stato serve a --ripresa: un file mai scritto e' una
    lezione vecchia, un file illeggibile va rigenerato.
    """
    percorso = cartella / "riepilogo.json"
    try:
        testo = percorso.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "", "assente"
    except (OSError, UnicodeError):
        return "", "rotto"
    try:
        dati = json.loads(testo)
    except ValueError:
        return "", "rotto"
    if not isinstance(dati, dict):
        return "", "rotto"
    stato = dati.get("stato")
    if not isinstance(stato, str) or not stato:
        return "", "ok"
    voci = dati.get("da_guardare")
    numero = len(voci) if isinstance(voci, list) else 0
    return f"{stato}:{numero}", "ok"


def _badge_esito(esito: str) -> str:
    """Pillola del verdetto per la scheda, o "" se non c'e' un esito noto.

    Stesse classi dei badge dei file (``si`` verde, ``no`` ambra): niente CSS
    nuovo, e una lezione senza ``riepilogo.json`` resta esattamente com'era.
    """
    stato, _, numero = esito.partition(":")
    if stato == "video_pronto":
        voci = int(numero) if numero.isascii() and numero.isdigit() else 0
        if voci:
            testo, classe = f"{voci} da guardare", "no"
        else:
            testo, classe = "tutto verificato", "si"
    elif stato == "interrotta":
        testo, classe = "run interrotta", "no"
    elif stato == "dry_run":
        testo, classe = "prova a secco", "no"
    elif stato == "video_assente":
        testo, classe = "video assente", "no"
    else:
        return ""
    return f'<span class="badge {classe}">{html.escape(testo)}</span>'


def _inizi_report(percorso: Path) -> dict[int, float]:
    """Slide -> inizio in secondi dal report, o {} se non e' una timeline.

    Un report senza segmenti (o con la lista vuota) e' il marcatore di una run
    interrotta: non e' un dato con cui confrontarsi.
    """
    try:
        dati = json.loads(percorso.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(dati, dict):
        return {}
    segmenti = dati.get("segments")
    if not isinstance(segmenti, list):
        return {}
    inizi: dict[int, float] = {}
    for voce in segmenti:
        if not isinstance(voce, dict):
            continue
        slide = voce.get("slide")
        if isinstance(slide, bool) or not isinstance(slide, int):
            continue
        inizio = numero_finito(voce.get("start"))
        if inizio is not None:
            inizi[slide] = inizio
    return inizi


def _confronto_confini(cartella: Path) -> str:
    """Confronto della timeline con la run precedente della stessa lezione.

    Stessa soglia del riepilogo (0,5 s): sotto quella differenza e'
    arrotondamento, non uno spostamento. Serve a vedere dall'indice che una
    riga della timeline si e' mossa senza aprire ogni riepilogo.
    """
    cache = cartella / ".cache"
    attuali = _inizi_report(cache / "sync_report.json")
    vecchi = _inizi_report(cache / "sync_report_precedente.json")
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
            massimo = max(massimo, scarto)
    if spostati == 0:
        pezzi = ["confini invariati"]
    elif spostati == 1:
        pezzi = [f"1 confine spostato (max {massimo:.1f}s)"]
    else:
        pezzi = [f"{spostati} confini spostati (max {massimo:.1f}s)"]
    if len(attuali) != len(vecchi):
        pezzi.append(f"slide {len(vecchi)} -> {len(attuali)}")
    return ", ".join(pezzi)


def elenca(base_dir: Path) -> list[LezioneInfo]:
    """Le cartelle delle lezioni (escluse quelle nascoste e i collegamenti)."""
    radice = Path(base_dir) / "lezioni"
    try:
        voci = sorted(radice.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    fuori: list[LezioneInfo] = []
    for voce in voci:
        if voce.name.startswith("."):
            continue
        # `is_dir`/`is_symlink` non sollevano: su un errore rispondono False.
        if voce.is_symlink() or not voce.is_dir():
            continue
        esito, stato_json = _esito_e_stato_riepilogo(voce)
        fuori.append(
            LezioneInfo(
                nome=voce.name,
                video=_video_della_lezione(voce),
                riepilogo=_esiste(voce / "riepilogo.html"),
                report=_esiste(voce / ".cache" / "sync_report.json"),
                data=_data_cartella(voce),
                esito=esito,
                confronto=_confronto_confini(voce),
                riepilogo_json=stato_json,
            )
        )
    return fuori


def _nome_breve(nome: str, larghezza: int = 24) -> str:
    return nome if len(nome) <= larghezza else nome[: larghezza - 1] + "…"


# I token vengono da `tema.py`, gli stessi del riepilogo: qui resta solo il CSS
# proprio dell'indice (schede, griglia, intestazione).
_CSS_INDICE = tema.blocco_indice() + """
* { box-sizing: border-box; }
body {
  margin: 0; padding: 34px 16px 56px; color: var(--testo);
  background-color: var(--bg);
  background-image:
    radial-gradient(640px 360px at 98% -6%, color-mix(in srgb, var(--accento) 16%, transparent), transparent 68%),
    radial-gradient(420px 300px at 0% 4%, color-mix(in srgb, var(--accento2) 12%, transparent), transparent 64%),
    linear-gradient(165deg, var(--bg2), var(--bg) 440px);
  font: 16px/1.58 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto,
    "Helvetica Neue", Arial, sans-serif;
  -webkit-text-size-adjust: 100%; -webkit-font-smoothing: antialiased;
}
main { max-width: 960px; margin: 0 auto; }
.testa { margin: 0 0 22px; padding-bottom: 14px; border-bottom: 1px solid var(--bordo2); }
.occhiello { margin: 0 0 8px; display: flex; align-items: center; gap: 8px; color: var(--accento);
  font-size: .7rem; font-weight: 800; letter-spacing: .22em; text-transform: uppercase; }
.marchio { flex: none; position: relative; display: inline-block; width: 14px; height: 14px;
  border-radius: 3px; transform: rotate(45deg);
  background: linear-gradient(135deg, var(--accento), var(--accento2)); }
.marchio::before { content: ""; position: absolute; left: 4px; top: 4px; width: 5px; height: 5px;
  border-radius: 1px; background: color-mix(in srgb, var(--bg) 72%, transparent); }
h1 { margin: 0 0 4px; font: 800 clamp(1.7rem, 4.2vw, 2.3rem)/1.05 ui-sans-serif, system-ui, -apple-system,
    "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; letter-spacing: -.03em; }
.nota { margin: 0 0 4px; color: var(--tenue); }
.legenda { margin: 0; color: var(--tenue); font-size: .84rem; }
.lezioni { list-style: none; margin: 0; padding: 0; display: grid; gap: 14px;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); }
.lezione { position: relative; display: flex; flex-direction: column; gap: 8px;
  padding: 16px 18px 15px; border: 1px solid var(--bordo); border-top: 3px solid var(--accento2);
  border-radius: 14px;
  background: linear-gradient(170deg, var(--pannello-alto), var(--pannello) 76%);
  box-shadow: 0 12px 26px rgba(4, 6, 14, .3); transition: border-color .16s; }
.lezione:hover { border-color: var(--accento); background: var(--pannello-alto); }
.lezione::before { content: ""; position: absolute; right: 14px; top: 14px; width: 16px; height: 3px;
  border-radius: 2px; background: linear-gradient(90deg, var(--accento), var(--accento2));
  opacity: .9; }
.lezione h2 { margin: 0; padding-right: 22px; font-size: 1.06rem; font-weight: 780; letter-spacing: -.015em;
  overflow-wrap: break-word; overflow-wrap: anywhere; }
.quando { margin: 0; color: var(--tenue); font-size: .8rem; font-variant-numeric: tabular-nums; }
.stato { margin: 0; display: flex; flex-wrap: wrap; gap: 6px; }
.badge { padding: 1px 8px; border-radius: 7px; font-size: .74rem; font-weight: 700;
  border: 1px solid currentColor; }
.si { color: var(--ok); background: var(--ok-sfondo); }
.no { color: var(--attesa); background: var(--attesa-sfondo); }
.link { margin: 3px 0 0; display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: .9rem; }
a { color: var(--accento); font-weight: 660; text-underline-offset: 2px; }
a:focus-visible { outline: 2px solid var(--accento); outline-offset: 2px; border-radius: 7px; }
.vuoto { margin: 18px 0 0; padding: 16px 18px; border: 1px solid var(--bordo);
  border-left: 3px solid var(--attesa); border-radius: 12px;
  color: var(--tenue); }
@media (max-width: 520px) {
  body { padding: 24px 14px 44px; }
  .lezione { padding: 14px 15px 13px; }
  /* `minmax(250px, 1fr)` non scende sotto i 250px: su uno schermo da 240px la
     scheda sborderebbe di 25px. A questa larghezza la colonna e' una sola. */
  .lezioni { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
}
@media print {
  :root { --bg: #fff; --bg2: #fff; --pannello: #fff; --pannello-alto: #fff;
    --bordo: #ccc; --bordo2: #999; --testo: #000; --tenue: #444;
    --accento: #000; --ok: #000; --attesa: #000; --ok-sfondo: #fff; --attesa-sfondo: #fff; }
  body { background: #fff; color: #000; }
  .lezioni { grid-template-columns: 1fr; }
  .lezione { box-shadow: none; break-inside: avoid; }
}
"""


def indice_html(base_dir: Path) -> str:
    """Pagina statica ``lezioni/index.html``: una scheda per lezione.

    Autonoma: CSS in linea, nessun script e nessuna risorsa esterna. I nomi
    arrivano dal filesystem, quindi passano da ``html.escape`` e gli href da
    ``quote``. Tema "Quarzo" come il riepilogo: gli stessi token, chiaro e
    scuro dal sistema, e la data dell'ultima modifica di ogni lezione.
    """
    voci = elenca(base_dir)
    schede: list[str] = []
    for voce in voci:
        nome = html.escape(voce.nome, quote=True)
        stato: list[str] = []
        link: list[str] = []
        if voce.video:
            stato.append('<span class="badge si">video</span>')
            href = "/".join(quote(p, safe="") for p in (voce.nome, voce.video))
            link.append(f'<a href="{href}">Apri il video</a>')
        else:
            stato.append('<span class="badge no">video</span>')
        if voce.riepilogo:
            stato.append('<span class="badge si">riepilogo</span>')
            href = "/".join(quote(p, safe="") for p in (voce.nome, "riepilogo.html"))
            link.append(f'<a href="{href}">Riepilogo</a>')
        else:
            stato.append('<span class="badge no">riepilogo</span>')
        stato.append(
            '<span class="badge si">report</span>'
            if voce.report
            else '<span class="badge no">report</span>'
        )
        riga_link = f'<p class="link">{" · ".join(link)}</p>' if link else ""
        quando = f'<p class="quando">{html.escape(voce.data)}</p>' if voce.data else ""
        confronto = (
            f'<p class="quando">Rispetto alla run precedente: {html.escape(voce.confronto)}</p>'
            if voce.confronto
            else ""
        )
        # Verdetto della lezione (da riepilogo.json), prima dei file: chi apre
        # l'indice vuole sapere QUALI lezioni vanno guardate, non solo quali
        # file esistono. Riusa la riga e le classi dei badge dei file.
        badge_esito = _badge_esito(voce.esito)
        riga_esito = (
            f'<p class="stato" aria-label="Esito della lezione">{badge_esito}</p>'
            if badge_esito
            else ""
        )
        schede.append(
            '<li class="lezione">'
            f"<h2>{nome}</h2>"
            f"{quando}"
            f"{confronto}"
            f"{riga_esito}"
            f'<p class="stato" aria-label="File presenti nella lezione">{"".join(stato)}</p>'
            f"{riga_link}</li>"
        )
    if schede:
        elenco = '<ul class="lezioni">' + "".join(schede) + "</ul>"
        nota = f"{len(voci)} lezione/i in lezioni/."
    else:
        elenco = '<p class="vuoto">Nessuna lezione: creane una con --lezione NOME.</p>'
        nota = ""
    nota_html = f'<p class="nota">{html.escape(nota)}</p>\n' if nota else ""
    # I colori del browser vengono dagli stessi token del CSS (tema.py): se la
    # palette cambia, questi meta cambiano con lei e non possono restare indietro.
    meta_colori = (
        '<meta name="theme-color" content="'
        + tema.SCURO["bg"]
        + '" media="(prefers-color-scheme: dark)">\n'
        + '<meta name="theme-color" content="'
        + tema.CHIARO["bg"]
        + '" media="(prefers-color-scheme: light)">\n'
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="it">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="dark light">\n'
        + meta_colori
        + '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">\n"
        "<title>Lezioni · Sync Video</title>\n"
        "<style>\n"
        + _CSS_INDICE
        + "</style>\n</head>\n<body>\n<main>\n"
        '<header class="testa">\n'
        '<p class="occhiello"><span class="marchio" aria-hidden="true"></span>Sync Video</p>\n'
        "<h1>Lezioni</h1>\n"
        f"{nota_html}"
        '<p class="legenda">Badge verde = presente, ambra = assente.</p>\n'
        "</header>\n"
        f"{elenco}\n"
        "</main>\n</body>\n</html>\n"
    )


def scrivi_indice(base_dir: Path) -> Path | None:
    """Scrive ``lezioni/index.html`` (se ``lezioni/`` esiste). Best-effort."""
    radice = Path(base_dir) / "lezioni"
    try:
        if not radice.is_dir():
            return None
    except OSError:
        return None
    pagina = radice / "index.html"
    try:
        config.atomic_write_text(pagina, indice_html(base_dir))
    except OSError:
        return None
    return pagina


def formatta_elenco(base_dir: Path) -> str:
    """Testo pronto da stampare per ``--elenca-lezioni``.

    Stesso riquadro del tema Quarzo usato da ``print_timing``: bordo lavanda,
    intestazione in evidenza, righe larghe esattamente ``ui.LARGHEZZA``
    anche coi colori accesi (i codici ANSI non contano).
    """
    radice = Path(base_dir) / "lezioni"
    voci = elenca(base_dir)
    righe = [ui.sezione("LEZIONI"), f"   Cartella: {radice}"]
    if not voci:
        righe.append("   Nessuna lezione: creane una con --lezione NOME.")
        return "\n".join(righe)
    interno = ui.LARGHEZZA - 4  # "║ " + contenuto + " ║"
    bordo = ui.colora("║ ", ui.CIANO)
    coda = ui.colora(" ║", ui.CIANO)

    def riga(testo: str, *codici: str) -> str:
        return bordo + ui.colora(f"{testo:<{interno}}"[:interno], *codici) + coda

    righe.append(ui.colora("╔" + "═" * (ui.LARGHEZZA - 2) + "╗", ui.CIANO))
    righe.append(riga(f"{'LEZIONE':<24} {'VIDEO':<7} {'RIEPILOGO':<10} REPORT", ui.GRASSETTO, ui.CHIARO))
    righe.append(ui.colora("╠" + "═" * (ui.LARGHEZZA - 2) + "╣", ui.GRIGIO))
    for voce in voci:
        video = "si" if voce.video else "--"
        riepilogo = "si" if voce.riepilogo else "--"
        report = "si" if voce.report else "--"
        righe.append(
            riga(f"{_nome_breve(voce.nome):<24} {video:<7} {riepilogo:<10} {report}")
        )
    righe.append(ui.colora("╚" + "═" * (ui.LARGHEZZA - 2) + "╝", ui.CIANO))
    righe.append(f"   {len(voci)} lezione/i in {radice.name}/.")
    # Solo le lezioni in cui un confine si e' mosso: l'elenco serve a sapere
    # dove guardare, non a ripetere "invariati" per ognuna.
    # Non basta il prefisso: "confini invariati, slide 13 -> 12" e' un cambio
    # vero (una slide in meno) e con `startswith` spariva dall'elenco.
    mossi = [
        (voce.nome, voce.confronto)
        for voce in voci
        if voce.confronto and voce.confronto != "confini invariati"
    ]
    for nome, confronto in mossi:
        righe.append(
            f"   {_nome_breve(nome)}: {confronto}"
        )
    return "\n".join(righe)
