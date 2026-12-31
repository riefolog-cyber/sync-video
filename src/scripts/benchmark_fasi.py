#!/usr/bin/env python3
"""Micro-benchmark di alcune fasi con cache fredda e cache calda.

Serve a misurare in modo riproducibile il costo delle parti che si toccano
spesso (lettura/scrittura del report, ricerca della cache di trascrizione,
generazione del riepilogo HTML). Ogni fase viene eseguita con cache vuota
(cold: miss) e con cache gia' popolata (warm: hit); per le funzioni pure i
due valori coincidono.

Uso:
    python src/scripts/benchmark_fasi.py
    python src/scripts/benchmark_fasi.py --ripetizioni 50
    python src/scripts/benchmark_fasi.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

# Deve stare PRIMO: mette radice e cartella codice nel sys.path.
from _bootstrap import CODICE

sys.path.insert(0, str(CODICE))

from pipeline_cache import load_sync_report, save_cache, save_sync_report
from pipeline_trascrizione import _trascrizione_equivalente
from riepilogo import riepilogo_html


@dataclass(frozen=True)
class Risultato:
    fase: str
    cold_ms: float
    warm_ms: float


def _misura(funzione: Callable[[], object], ripetizioni: int) -> float:
    inizio = time.perf_counter()
    for _ in range(ripetizioni):
        funzione()
    return (time.perf_counter() - inizio) * 1000.0 / ripetizioni


def _fase_riepilogo() -> tuple[Callable[[], object], Callable[[], object]]:
    report: dict[str, object] = {
        "segments": [
            {"slide": 1, "start": 0.0, "end": 10.0},
            {"slide": 2, "start": 10.0, "end": 25.0},
        ],
        "anchors": {"transitions": 1, "anchored": 1, "unanchored_slides": []},
    }

    def chiama() -> object:
        return riepilogo_html(report, "lezione.mp4")

    return chiama, chiama


def _fase_report(base: Path) -> tuple[Callable[[], object], Callable[[], object]]:
    cache = base / "report"
    report: dict[str, object] = {
        "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
        "anchors": {"transitions": 1, "anchored": 1},
    }

    def cold() -> object:
        return load_sync_report(cache_dir=cache)

    def warm() -> object:
        save_sync_report(report, cache_dir=cache)
        return load_sync_report(cache_dir=cache)

    return cold, warm


def _fase_trascrizione(base: Path) -> tuple[Callable[[], object], Callable[[], object]]:
    cache = base / "trascrizione"
    params: dict[str, str] = {"audio": "abc", "lang": "ita", "model": "small"}
    save_cache(
        "transcript_base",
        {"transcript": "ciao", "words_raw": [], "params": params},
        cache_dir=cache,
    )

    def cold() -> object:
        return _trascrizione_equivalente(
            "transcript_nuova", {"audio": "diverso"}, cache_dir=cache
        )

    def warm() -> object:
        return _trascrizione_equivalente("transcript_nuova", params, cache_dir=cache)

    return cold, warm


def esegui_benchmark(ripetizioni: int = 20) -> list[Risultato]:
    """Esegue tutte le fasi e restituisce i tempi medi in millisecondi."""
    if ripetizioni < 1:
        raise ValueError("ripetizioni deve essere almeno 1")
    with tempfile.TemporaryDirectory(prefix="benchmark-fasi-") as tmp:
        base = Path(tmp)
        fasi: list[tuple[str, tuple[Callable[[], object], Callable[[], object]]]] = [
            ("riepilogo html (pura)", _fase_riepilogo()),
            ("cache report", _fase_report(base)),
            ("cache trascrizione", _fase_trascrizione(base)),
        ]
        risultati: list[Risultato] = []
        for nome, (cold, warm) in fasi:
            risultati.append(
                Risultato(
                    fase=nome,
                    cold_ms=_misura(cold, ripetizioni),
                    warm_ms=_misura(warm, ripetizioni),
                )
            )
        return risultati


def formatta_tabella(risultati: Sequence[Risultato]) -> str:
    """Tabella testuale allineata con i tempi cold e warm."""
    larghezza = max([len("fase"), *(len(r.fase) for r in risultati)])
    righe = [
        f"{'fase'.ljust(larghezza)}  {'cold (ms)':>10}  {'warm (ms)':>10}",
        "-" * (larghezza + 26),
    ]
    righe.extend(
        f"{r.fase.ljust(larghezza)}  {r.cold_ms:10.3f}  {r.warm_ms:10.3f}"
        for r in risultati
    )
    return "\n".join(righe)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--ripetizioni",
        type=int,
        default=20,
        help="numero di esecuzioni per ogni misura (default: 20)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="stampa i risultati in JSON invece della tabella",
    )
    args = parser.parse_args(argv)
    if args.ripetizioni < 1:
        parser.error("--ripetizioni deve essere almeno 1")
    risultati = esegui_benchmark(args.ripetizioni)
    if args.json:
        print(json.dumps([asdict(r) for r in risultati], indent=2))
    else:
        print(formatta_tabella(risultati))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
