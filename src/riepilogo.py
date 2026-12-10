#!/usr/bin/env python3
"""Riepilogo leggibile di una lezione, accanto al video.

Il referto tecnico (`sync_report.json`) vive nella cache ed e' pensato per gli
strumenti (`analysis_sync.py`, `--review`). Chi produce una lezione vuole una
pagina da leggere: quante pagine, con quante ancore, la sezione piu' corta e
cosa conviene guardare a mano.

Il file e' `riepilogo.md`, nella stessa cartella del video: una cartella = una
lezione, quindi non serve un nome per lezione.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, cast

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


def _badge_stato(motivo: str, dry_run: bool, video_presente: bool) -> str:
    """La riga di stato del foglio: com'e' finita la run, in una parola.

    Prima lo stato andava dedotto dalla tabella (la riga "Esito" o "Video"):
    un dry-run senza quelle righe sembrava una run riuscita. Ora c'e' una riga
    sola che lo dice, e l'emoji la rende riconoscibile a colpo d'occhio.
    """
    if motivo:
        return "**Stato:** ❌ run interrotta — vedi «Cosa guardare a mano»"
    if dry_run:
        return "**Stato:** 🧪 dry-run — nessun video generato"
    if not video_presente:
        return "**Stato:** ⚠️ video assente dalla cartella"
    return "**Stato:** ✅ video generato"


def riepilogo_markdown(
    report: dict[str, object],
    nome_video: str = "",
    data: str = "",
    dry_run: bool = False,
    video_presente: bool = True,
) -> str:
    """Il riepilogo in markdown, a partire da `sync_report.json`."""
    segmenti = [s for s in _lista_sicura(report.get("segments")) if isinstance(s, dict)]
    anchors = cast("dict[str, Any]", report.get("anchors") or {})
    if not isinstance(anchors, dict):
        anchors = {}
    # ATTENZIONE: `_build_sync_report` fa `report.update(notes)`, quindi nel
    # report VERO le note (tempi, sorgenti, ripresa) stanno in cima, non sotto
    # "notes". Cercarle solo in `report["notes"]` rendeva invisibili i tempi e
    # la ripresa nei riepiloghi reali (i test passavano perché il report finto
    # era annidato). Si accettano entrambe le forme.
    notes: dict[str, Any] = dict(report)
    annidate = report.get("notes")
    if isinstance(annidate, dict):
        # Il report VERO ha i valori in cima (report.update(notes)); se una
        # copia annidata vecchia e' rimasta, NON deve sovrascrivere i valori
        # autorevoli. Si parte dall'annidata e si sovrappongono i campi veri.
        notes = {**annidate, **notes}
    # Un abort per audio sostituito / trascrizione troncata NON e' un dry-run:
    # dirlo nel riepilogo e' importante quanto non generare il video.
    motivo = str(report.get("motivo_interruzione") or "").strip()
    if motivo:
        dry_run = False

    pagine, totale, minima, corto = _numeri(segmenti)
    media = totale / pagine if pagine else 0.0
    transitions = _intero_sicuro(anchors.get("transitions") or 0)
    anchored = _intero_sicuro(anchors.get("anchored") or 0)
    senza = sorted(_intero_sicuro(s) for s in _lista_sicura(anchors.get("unanchored_slides")))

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
        etichetta = {
            "audio_sostituito_durante_la_run": "interrotto: podcast sostituito durante la run",
            "trascrizione_troncata": "interrotto: trascrizione incompleta",
            "allineamento_sospetto": "interrotto: allineamento sospetto",
            "prima_sezione_disallineata": "interrotto: prima sezione disallineata",
            "encoding_fallito": "interrotto: generazione del video fallita",
            "verifica_frame_incompleta": "interrotto: verifica frame incompleta (video generato, non certificato)",
            "verifica_frame_fallita": "interrotto: verifica frame fallita (video generato, non certificato)",
        }.get(motivo, f"interrotto: {motivo}")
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
    dubbi = _dubbi(anchors)
    coda = notes.get("coda_senza_parole")
    coda_secondi = _float_sicuro(coda)
    if coda_secondi > 60 and not _tutte_ancorate(anchors):
        dubbi = [f"Il testo si ferma {format_time(coda_secondi)} prima della fine dell'audio: "
                 "gli ultimi confini non sono verificabili col parlato.", *dubbi]
    if pagine <= 1:
        # Con una pagina sola non esistono confini, ma la trascrizione può
        # essere troncata: in quel caso c'e' COMUNQUE qualcosa da controllare.
        if dubbi:
            righe += dubbi
        elif pagine == 0:
            righe.append("Nessuna pagina: nessun confine da controllare.")
        else:
            righe.append("Una sola pagina: non c'è nessun confine da controllare.")
    elif dubbi:
        righe += dubbi
    elif transitions and anchored >= transitions:
        righe.append("Niente: tutti i confini sono quelli annunciati a voce.")
    elif transitions:
        righe.append("Alcuni confini sono stimati dal contenuto (vedi le pagine senza annuncio).")
    else:
        # Senza conteggio delle ancore la tabella "pagine senza annuncio" non
        # viene stampata: non puntare l'utente a una riga inesistente.
        righe.append("Alcuni confini sono stimati dal contenuto.")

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
