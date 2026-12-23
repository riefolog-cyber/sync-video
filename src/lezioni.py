#!/usr/bin/env python3
"""Elenco delle lezioni create con ``--lezione``.

Non avvia la pipeline e non importa nulla di pesante: legge solo la cartella
``lezioni/`` e dice, per ogni lezione, se ci sono video, riepilogo e report.
Serve a ritrovare le lezioni senza aprire il file explorer.
"""

from __future__ import annotations

import html
import time
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import config
import ui


class LezioneInfo(NamedTuple):
    nome: str
    video: str | None
    riepilogo: bool
    report: bool
    data: str = ""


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
        try:
            if voce.is_symlink() or not voce.is_dir():
                continue
        except OSError:
            continue
        fuori.append(
            LezioneInfo(
                nome=voce.name,
                video=_video_della_lezione(voce),
                riepilogo=_esiste(voce / "riepilogo.html"),
                report=_esiste(voce / ".cache" / "sync_report.json"),
                data=_data_cartella(voce),
            )
        )
    return fuori


def _nome_breve(nome: str, larghezza: int = 24) -> str:
    return nome if len(nome) <= larghezza else nome[: larghezza - 1] + "…"


_CSS_INDICE = """
/* Tema "Inchiostro", gli stessi token del riepilogo: carta chiara e inchiostro
   caldo, filetti sottili e titoli in serif, luce dal tema di sistema, niente
   risorse esterne. Le schede si dispongono da sole su una griglia che scende
   di colonna quando lo schermo si stringe. */
:root {
  color-scheme: dark light;
  --bg: #100e0b;
  --bg2: #17140f;
  --pannello: #1d1913;
  --pannello-alto: #262019;
  --bordo: #40382c;
  --bordo2: #6a5c48;
  --testo: #f5f0e4;
  --tenue: #c2b6a0;
  --accento: #e9b44c;
  --accento2: #7cc4c9;
  --ok: #79d99a;
  --attesa: #f0c860;
  --ok-sfondo: rgba(121, 217, 154, .14);
  --attesa-sfondo: rgba(240, 200, 96, .14);
}
@media (prefers-color-scheme: light) {
  :root {
    --bg: #faf7f0; --bg2: #f2ecdf; --pannello: #ffffff; --pannello-alto: #f7f2e8;
    --bordo: #ded4c1; --bordo2: #b0a288;
    --testo: #1a1611; --tenue: #554e3f;
    --accento: #a03a12; --accento2: #0e5f6b;
    --ok: #14683f; --attesa: #7a5200;
    --ok-sfondo: #e2f1e8; --attesa-sfondo: #f9efd9;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 34px 18px 56px; color: var(--testo);
  background-color: var(--bg);
  background-image: linear-gradient(180deg, var(--bg2), var(--bg) 420px);
  font: 16px/1.58 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto,
    "Helvetica Neue", Arial, sans-serif;
  -webkit-text-size-adjust: 100%; -webkit-font-smoothing: antialiased;
}
main { max-width: 900px; margin: 0 auto; }
.testa { margin: 0 0 24px; padding-bottom: 14px; border-bottom: 3px double var(--bordo2); }
.occhiello { margin: 0 0 8px; display: flex; align-items: center; gap: 8px; color: var(--accento);
  font-size: .7rem; font-weight: 760; letter-spacing: .22em; text-transform: uppercase; }
.marchio { flex: none; position: relative; display: inline-block; width: 15px; height: 15px;
  background: linear-gradient(135deg, var(--accento), var(--accento2));
  border-radius: 50% 50% 50% 3px; }
.marchio::before { content: ""; position: absolute; left: 6px; top: 5px; width: 3px; height: 3px;
  border-radius: 50%; background: var(--bg); }
h1 { margin: 0 0 4px; font: 700 clamp(1.8rem, 4.2vw, 2.4rem)/1.06 ui-serif, "Iowan Old Style",
    "Palatino Linotype", Palatino, Georgia, serif; letter-spacing: -.02em; }
.nota { margin: 0 0 4px; color: var(--tenue); }
.legenda { margin: 0; color: var(--tenue); font-size: .84rem; }
.lezioni { list-style: none; margin: 0; padding: 0; display: grid; gap: 14px;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); }
.lezione { position: relative; display: flex; flex-direction: column; gap: 7px;
  padding: 16px 18px 14px; border: 1px solid var(--bordo); border-left: 3px solid var(--accento);
  border-radius: 2px; background: var(--pannello); box-shadow: 0 1px 0 rgba(0, 0, 0, .25); }
.lezione:hover { border-left-color: var(--accento2); background: var(--pannello-alto); }
.lezione::before { content: ""; position: absolute; right: 12px; top: 12px; width: 6px; height: 6px;
  background: var(--accento2); transform: rotate(45deg); opacity: .8; }
.lezione h2 { margin: 0; padding-right: 16px; font: 700 1.08rem/1.25 ui-serif, "Iowan Old Style",
    "Palatino Linotype", Palatino, Georgia, serif; letter-spacing: -.01em;
  overflow-wrap: break-word; overflow-wrap: anywhere; }
.quando { margin: 0; color: var(--tenue); font-size: .8rem; font-variant-numeric: tabular-nums; }
.stato { margin: 0; display: flex; flex-wrap: wrap; gap: 6px; }
.badge { padding: 1px 8px; border-radius: 2px; font-size: .74rem; font-weight: 660;
  border: 1px solid currentColor; }
.si { color: var(--ok); background: var(--ok-sfondo); }
.no { color: var(--attesa); background: var(--attesa-sfondo); }
.link { margin: 3px 0 0; display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: .9rem; }
a { color: var(--accento); font-weight: 640; text-underline-offset: 2px; }
a:focus-visible { outline: 2px solid var(--accento); outline-offset: 2px; border-radius: 2px; }
.vuoto { margin: 18px 0 0; padding: 15px 17px; border: 1px dashed var(--bordo2); border-radius: 2px;
  color: var(--tenue); }
@media (max-width: 520px) {
  body { padding: 24px 14px 44px; }
  .lezione { padding: 14px 15px 13px; }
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
    ``quote``. Tema "Inchiostro" come il riepilogo: gli stessi token, chiaro e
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
        schede.append(
            '<li class="lezione">'
            f"<h2>{nome}</h2>"
            f"{quando}"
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
    return (
        "<!DOCTYPE html>\n"
        '<html lang="it">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="dark light">\n'
        '<meta name="theme-color" content="#100e0b" media="(prefers-color-scheme: dark)">\n'
        '<meta name="theme-color" content="#faf7f0" media="(prefers-color-scheme: light)">\n'
        '<meta http-equiv="Content-Security-Policy" '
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

    Stesso riquadro del tema Inchiostro usato da ``print_timing``: bordo verde
    mare, intestazione in evidenza, righe larghe esattamente ``ui.LARGHEZZA``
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
    return "\n".join(righe)
