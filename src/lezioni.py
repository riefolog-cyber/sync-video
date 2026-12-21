#!/usr/bin/env python3
"""Elenco delle lezioni create con ``--lezione``.

Non avvia la pipeline e non importa nulla di pesante: legge solo la cartella
``lezioni/`` e dice, per ogni lezione, se ci sono video, riepilogo e report.
Serve a ritrovare le lezioni senza aprire il file explorer.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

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
        if voce.name.startswith(".") or voce.is_symlink():
            continue
        try:
            if not voce.is_dir():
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


def formatta_elenco(base_dir: Path) -> str:
    """Testo pronto da stampare per ``--elenca-lezioni``."""
    radice = Path(base_dir) / "lezioni"
    voci = elenca(base_dir)
    righe = [ui.sezione("LEZIONI"), f"   Cartella: {radice}"]
    if not voci:
        righe.append("   Nessuna lezione: creane una con --lezione NOME.")
        return "\n".join(righe)
    righe.append(f"   {'LEZIONE':<24} {'VIDEO':<7} {'RIEPILOGO':<10} REPORT")
    for voce in voci:
        video = "si" if voce.video else "--"
        riepilogo = "si" if voce.riepilogo else "--"
        report = "si" if voce.report else "--"
        righe.append(
            f"   {_nome_breve(voce.nome):<24} {video:<7} {riepilogo:<10} {report}"
        )
    righe.append(f"   {len(voci)} lezione/i in {radice.name}/.")
    return "\n".join(righe)
