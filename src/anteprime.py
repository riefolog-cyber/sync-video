#!/usr/bin/env python3
"""Foglio di anteprime della lezione: tutte le slide in un PNG unico.

Serve a guardare in un colpo d'occhio il contenuto del video (e a
documentarlo): una griglia con il numero di slide e il minuto di inizio.
Best-effort come gli altri accessori: se Pillow non c'e', se una slide e'
illeggibile o se il file non si scrive, si salta senza fermare la run.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from config import log

COLONNE = 4
LARGHEZZA_CELLA = 480
MAX_SLIDE = 60
ALTEZZA_DIDASCALIA = 34
# Oltre questi pixel una slide non e' un'immagine di presentazione ma un
# possibile "decompression bomb" (un PNG che si apre in centinaia di MB di
# memoria). Si controlla l'intestazione PRIMA di decodificare: il controllo
# costa niente e vale per ogni immagine che finisce nel foglio.
MAX_PIXEL_SLIDE = 60_000_000
SFONDO = (255, 255, 255)
TESTO = (20, 20, 20)


def _minuto(secondi: float) -> str:
    """``m:ss`` del minuto di inizio (come i capitoli)."""
    try:
        valore = max(0.0, float(secondi))
    except (TypeError, ValueError, OverflowError):
        valore = 0.0
    if not math.isfinite(valore):
        valore = 0.0
    return f"{int(valore // 60)}:{int(valore % 60):02d}"


def foglio_anteprime(
    slide_files: Sequence[str],
    out_path: Path,
    *,
    slide_ids: Sequence[int] | None = None,
    durations: Sequence[float] | None = None,
    colonne: int = COLONNE,
    larghezza_cella: int = LARGHEZZA_CELLA,
    max_slide: int = MAX_SLIDE,
    max_pixel: int = MAX_PIXEL_SLIDE,
) -> Path | None:
    """Scrive la griglia in ``out_path`` (PNG) e ne restituisce il percorso.

    Ogni cella ha la slide e la didascalia ``Slide N · m:ss`` (il minuto di
    inizio viene dalle durate della sequenza MOSTRATA, cosi' con
    ``--skip-slides`` i minuti sono quelli del video). Restituisce ``None`` se
    non c'e' niente di leggibile o se il file non si scrive: un foglio
    mancante non deve mai interrompere la run.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError
    except Exception:  # noqa: BLE001 - anteprime: mai fatali
        return None
    files = [str(f) for f in slide_files][: max(0, int(max_slide))]
    if not files:
        return None
    colonne = max(1, int(colonne))
    larghezza_cella = max(64, int(larghezza_cella))
    ids = list(slide_ids) if slide_ids is not None else []
    durate = list(durations) if durations is not None else []
    tiles: list[tuple[str, Any]] = []
    inizio = 0.0
    for pos, percorso in enumerate(files):
        numero = int(ids[pos]) if pos < len(ids) else pos + 1
        didascalia = f"Slide {numero}"
        if pos < len(durate):
            try:
                didascalia += f" · {_minuto(inizio)}"
                inizio += float(durate[pos])
            except (TypeError, ValueError, OverflowError):
                pass
        try:
            with Image.open(percorso) as img:
                # `Image.open` legge solo l'intestazione: il controllo sui pixel
                # costa niente e scarta la bomba PRIMA che `convert` la decodifichi
                # tutta in memoria.
                if img.width * img.height > max(1, int(max_pixel)):
                    log.debug(
                        "   [Foglio] Slide troppo grande (%dx%d): %s",
                        img.width,
                        img.height,
                        percorso,
                    )
                    continue
                tile = img.convert("RGB")
                altezza = max(1, round(tile.height * larghezza_cella / tile.width))
                tile = tile.resize((larghezza_cella, altezza))
        except (UnidentifiedImageError, OSError, ValueError, ZeroDivisionError) as e:
            log.debug("   [Foglio] Slide non leggibile (%s): %s", percorso, e)
            continue
        tiles.append((didascalia, tile))
    if not tiles:
        return None
    altezza_cella = max(tile.height for _, tile in tiles)
    righe = math.ceil(len(tiles) / colonne)
    altezza = altezza_cella + ALTEZZA_DIDASCALIA
    foglio = Image.new("RGB", (colonne * larghezza_cella, righe * altezza), SFONDO)
    disegno = ImageDraw.Draw(foglio)
    try:
        font = ImageFont.load_default(size=20)
    except (TypeError, ValueError):  # Pillow troppo vecchia per load_default(size=)
        font = ImageFont.load_default()
    for indice, (didascalia, tile) in enumerate(tiles):
        riga, colonna = divmod(indice, colonne)
        x = colonna * larghezza_cella
        y = riga * altezza
        foglio.paste(tile, (x, y))
        disegno.text((x + 10, y + altezza_cella + 8), didascalia, fill=TESTO, font=font)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        foglio.save(out_path, format="PNG", optimize=True)
    except (OSError, ValueError):
        return None
    return out_path
