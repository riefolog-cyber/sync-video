#!/usr/bin/env python3
"""Elenco delle lezioni create con ``--lezione``.

Non avvia la pipeline e non importa nulla di pesante: legge solo la cartella
``lezioni/`` e dice, per ogni lezione, se ci sono video, riepilogo e report.
Serve a ritrovare le lezioni senza aprire il file explorer.
"""

from __future__ import annotations

import html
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


def _mtime_sicuro(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return float("-inf")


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
            )
        )
    return fuori


def _nome_breve(nome: str, larghezza: int = 24) -> str:
    return nome if len(nome) <= larghezza else nome[: larghezza - 1] + "…"


def indice_html(base_dir: Path) -> str:
    """Pagina statica ``lezioni/index.html``: una scheda per lezione.

    Autonoma: CSS in linea, nessun script e nessuna risorsa esterna. I nomi
    arrivano dal filesystem, quindi passano da ``html.escape`` e gli href da
    ``quote``.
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
        schede.append(
            '<li class="lezione">'
            f"<h2>{nome}</h2>"
            f'<p class="stato">{"".join(stato)}</p>'
            f"{riga_link}</li>"
        )
    if schede:
        elenco = '<ul class="lezioni">' + "".join(schede) + "</ul>"
        nota = f"{len(voci)} lezione/i in lezioni/."
    else:
        elenco = '<p class="vuoto">Nessuna lezione: creane una con --lezione NOME.</p>'
        nota = ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="it">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">\n"
        "<title>Lezioni · Sync Video</title>\n"
        "<style>\n"
        ":root { color-scheme: light dark; }\n"
        "body { margin: 0; padding: 24px 16px; background: #f6f4ee; color: #1d242b;\n"
        '  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }\n'
        "main { max-width: 760px; margin: 0 auto; }\n"
        "h1 { margin: 0 0 4px; font-size: 1.8rem; }\n"
        ".nota { margin: 0 0 20px; color: #52606d; }\n"
        ".lezioni { list-style: none; margin: 0; padding: 0; display: grid; gap: 12px; }\n"
        ".lezione { padding: 14px 16px; border: 1px solid #d7d2c5; border-radius: 12px;\n"
        "  background: #fffdf7; }\n"
        ".lezione h2 { margin: 0 0 6px; font-size: 1.15rem; overflow-wrap: break-word; }\n"
        ".stato { margin: 0 0 6px; display: flex; flex-wrap: wrap; gap: 6px; }\n"
        ".badge { padding: 1px 8px; border-radius: 999px; font-size: 0.78rem;\n"
        "  border: 1px solid currentColor; }\n"
        ".si { color: #14664a; background: #dff3e8; }\n"
        ".no { color: #7c5a12; background: #fbefd5; }\n"
        ".link { margin: 0; }\n"
        "a { color: #0b5a8a; }\n"
        ".vuoto { color: #52606d; }\n"
        "@media (prefers-color-scheme: dark) {\n"
        "  body { background: #14191f; color: #e8e4d9; }\n"
        "  .nota, .vuoto { color: #a9b4bf; }\n"
        "  .lezione { background: #1d252e; border-color: #34414d; }\n"
        "  .si { color: #7ee0b8; background: #173a2c; }\n"
        "  .no { color: #f2ce7a; background: #3a2f15; }\n"
        "  a { color: #8fd3ff; }\n"
        "}\n"
        "</style>\n</head>\n<body>\n<main>\n"
        "<h1>Lezioni</h1>\n"
        f'<p class="nota">{html.escape(nota)}</p>\n'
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

    Stesso riquadro del tema Faro usato da ``print_timing``: bordo verde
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
