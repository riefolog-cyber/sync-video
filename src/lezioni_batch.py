#!/usr/bin/env python3
"""Esecuzione in blocco di tutte le lezioni in ``lezioni/``.

``--tutte-le-lezioni`` passa da solo su ogni cartella creata con ``--lezione``:
lancia la pipeline vera in un processo figlio per lezione (cache, blocco e
stato restano isolati come in una run normale), salta quelle che falliscono e
alla fine stampa una tabella con esito, tempo e motivo. Con ``--ripresa``
salta le lezioni già pronte (video, riepilogo e ultimo stato ``video_pronto``).

Il codice di uscita e' 0 se tutte le lezioni sono riuscite, 1 se almeno una
ha fallito (o se il blocco e' stato interrotto).
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

import lezioni
import ui

NOME_FLAG = "--tutte-le-lezioni"
_RIGHE_CODA = 200
_NOME = 16
_ESITO = 8
_TEMPO = 8
_MOTIVO = 62 - _NOME - _ESITO - _TEMPO - 3  # spazi fra le colonne


class EsitoLezione(NamedTuple):
    nome: str
    esito: str  # "ok" oppure "errore"
    secondi: float
    motivo: str


def senza_flag_blocco(argv: Sequence[str]) -> list[str]:
    """Gli argomenti da dare a ogni run di lezione (senza il flag del blocco)."""
    return [a for a in argv if a != NOME_FLAG]


def formatta_tempo(secondi: float) -> str:
    """Durata leggibile in 8 colonne: ``12.3s`` oppure ``2m05s``."""
    s = max(0.0, float(secondi))
    # Il confronto e' sul valore arrotondato: 59.96 stampava "60.0s" invece
    # di "1m00s", vicino al confine con i minuti.
    if round(s, 1) < 60.0:
        return f"{s:.1f}s"
    minuti, resto = divmod(round(s), 60)
    return f"{minuti}m{resto:02d}s"


def _tronca(testo: str, larghezza: int) -> str:
    testo = " ".join(str(testo).split())
    if larghezza <= 0:
        return ""
    if len(testo) <= larghezza:
        return testo
    return testo[: larghezza - 1] + "…"


def _cella(testo: str, larghezza: int, *, destra: bool = False) -> str:
    troncato = _tronca(testo, larghezza)
    return troncato.rjust(larghezza) if destra else troncato.ljust(larghezza)


def _motivo(righe: Sequence[str], codice: int) -> str:
    """Perche' una lezione e' fallita: l'ultima riga d'errore, o il codice."""
    for grezza in reversed(righe):
        testo = " ".join(str(grezza).split())
        if not testo:
            continue
        if "❌" in testo:
            dopo = testo.split("❌", 1)[1].strip(" .")
            if dopo:
                return dopo
        for prefisso in ("ERROR |", "CRITICAL |"):
            if testo.startswith(prefisso):
                dopo = testo[len(prefisso) :].strip()
                if dopo:
                    return dopo
        if "Traceback (most recent call last)" in testo:
            return "errore non gestito (traceback)"
    return f"codice di uscita {codice}" if codice else ""


def formatta_riepilogo(esiti: Sequence[EsitoLezione]) -> str:
    """Tabella Quarzo finale: una riga per lezione, larghezza 66 visibile."""
    righe = [ui.sezione("TUTTE LE LEZIONI")]
    if not esiti:
        righe.append("   Nessuna lezione in lezioni/: creane una con --lezione NOME.")
        return "\n".join(righe)
    interno = ui.LARGHEZZA - 4  # "║ " + contenuto + " ║"
    bordo = ui.colora("║ ", ui.CIANO)
    coda = ui.colora(" ║", ui.CIANO)

    def riga(parti: Sequence[tuple[str, tuple[str, ...]]]) -> str:
        return bordo + "".join(ui.colora(testo, *codici) for testo, codici in parti) + coda

    righe.append(ui.colora("╔" + "═" * (ui.LARGHEZZA - 2) + "╗", ui.CIANO))
    righe.append(
        riga(
            [
                (
                    f"{_cella('LEZIONE', _NOME)} {_cella('ESITO', _ESITO)} "
                    f"{_cella('TEMPO', _TEMPO, destra=True)} {_cella('MOTIVO', _MOTIVO)}",
                    (ui.GRASSETTO, ui.CHIARO),
                )
            ]
        )
    )
    righe.append(ui.colora("╠" + "═" * (ui.LARGHEZZA - 2) + "╣", ui.GRIGIO))
    for esito in esiti:
        colore = (ui.VERDE,) if esito.esito == "ok" else (ui.ROSSO,)
        nome = _cella(esito.nome, _NOME)
        stato = _cella(esito.esito, _ESITO)
        tempo = _cella(formatta_tempo(esito.secondi), _TEMPO, destra=True)
        motivo = _cella(esito.motivo, _MOTIVO)
        if len(nome) + len(stato) + len(tempo) + len(motivo) + 3 != interno:  # pragma: no cover
            raise AssertionError("riga del riepilogo fuori larghezza")
        righe.append(
            riga(
                [
                    (f"{nome} ", ()),
                    (stato, colore),
                    (f" {tempo} {motivo}", ()),
                ]
            )
        )
    righe.append(ui.colora("╚" + "═" * (ui.LARGHEZZA - 2) + "╝", ui.CIANO))
    riuscite = sum(1 for e in esiti if e.esito == "ok")
    fallite = len(esiti) - riuscite
    righe.append(f"   {len(esiti)} lezione/i: {riuscite} riuscite, {fallite} con errore.")
    return "\n".join(righe)


def _emetti(riga: str) -> None:
    sys.stdout.write(riga)
    sys.stdout.flush()


def _runner_predefinito(
    comando: list[str],
    cwd: Path,
    emetti: Callable[[str], None],
) -> tuple[int, list[str]]:
    """Avvia una run di lezione e ne mostra l'output mentre arriva."""
    proc = subprocess.Popen(
        comando,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    coda: deque[str] = deque(maxlen=_RIGHE_CODA)
    try:
        if proc.stdout is not None:
            # `with`: il tubo si chiude appena finito di leggere, anche se il
            # chiamante interrompe (prima restava aperto fino al GC).
            with proc.stdout:
                for riga in proc.stdout:
                    coda.append(riga.rstrip("\r\n"))
                    emetti(riga)
        return proc.wait(), list(coda)
    except BaseException:
        # Ctrl+C o errore durante la lettura: il figlio non resta orfano.
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise


def esegui_tutte(
    base_dir: Path,
    argv: Sequence[str] | None = None,
    *,
    runner: Callable[[list[str], Path, Callable[[str], None]], tuple[int, list[str]]] | None = None,
    orologio: Callable[[], float] = time.monotonic,
) -> int:
    """Una run per ogni cartella di ``lezioni/``, poi la tabella finale."""
    grezzi = list(sys.argv[1:] if argv is None else argv)
    # Con --ripresa (o --resume) si saltano le lezioni già pronte: video e
    # riepilogo E l'ultimo stato "video_pronto". Un video vecchio accanto a un
    # riepilogo che dice "interrotta" non è una lezione pronta.
    ripresa = any(a in ("--ripresa", "--resume") for a in grezzi)
    extra = [a for a in senza_flag_blocco(grezzi) if a not in ("--ripresa", "--resume")]
    base = Path(base_dir)
    voci = lezioni.elenca(base)
    print(ui.sezione("TUTTE LE LEZIONI"))
    if not voci:
        print("   Nessuna lezione in lezioni/: creane una con --lezione NOME.")
        return 0
    print(f"   {len(voci)} lezione/i da eseguire in {base / 'lezioni'}.")
    script = Path(__file__).resolve().with_name("main.py")
    esegui = runner or _runner_predefinito
    esiti: list[EsitoLezione] = []
    for indice, voce in enumerate(voci):
        # Una lezione vecchia senza `riepilogo.json` non ha esito: se video e
        # riepilogo HTML ci sono, la si considera pronta lo stesso. Saltarla
        # solo per un file di stato mancante rifaceva una run intera. Un JSON
        # ROTTO invece non e' pronta: la run successiva lo rigenera.
        pronta = (
            voce.video is not None
            and voce.riepilogo
            and (
                voce.esito.startswith("video_pronto")
                or (not voce.esito and voce.riepilogo_json == "assente")
            )
        )
        if ripresa and pronta:
            esiti.append(EsitoLezione(voce.nome, "ok", 0.0, "già pronta (saltata)"))
            print()
            print(ui.sezione(f"LEZIONE {voce.nome}"))
            print("   ⏭️  già pronta: saltata (--ripresa).")
            sys.stdout.flush()
            continue
        print()
        print(ui.sezione(f"LEZIONE {voce.nome}"))
        sys.stdout.flush()
        inizio = orologio()
        try:
            codice, righe = esegui(
                [sys.executable, str(script), "--lezione", voce.nome, *extra],
                base,
                _emetti,
            )
        except KeyboardInterrupt:
            esiti.append(
                EsitoLezione(voce.nome, "errore", orologio() - inizio, "interrotto dall'utente")
            )
            # Le lezioni che non sono partite restano nella tabella: prima il
            # riepilogo diceva "1 lezione/i" dopo aver annunciato "2 da
            # eseguire", e la seconda spariva senza una parola.
            esiti.extend(
                EsitoLezione(restante.nome, "errore", 0.0, "non eseguita (interrotto)")
                for restante in voci[indice + 1 :]
            )
            break
        except OSError as e:
            esiti.append(
                EsitoLezione(voce.nome, "errore", orologio() - inizio, f"avvio non riuscito: {e}")
            )
            continue
        secondi = orologio() - inizio
        if codice == 0:
            esiti.append(EsitoLezione(voce.nome, "ok", secondi, ""))
        else:
            esiti.append(EsitoLezione(voce.nome, "errore", secondi, _motivo(righe, codice)))
    print()
    print(formatta_riepilogo(esiti))
    with contextlib.suppress(Exception):
        lezioni.scrivi_indice(base)
    return 0 if all(e.esito == "ok" for e in esiti) else 1


if __name__ == "__main__":
    raise SystemExit(esegui_tutte(Path.cwd(), sys.argv[1:]))
