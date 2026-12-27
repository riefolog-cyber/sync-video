#!/usr/bin/env python3
"""Sottotitoli e capitoli ricavati dalla trascrizione e dalla timeline.

Sono due file di testo accanto al video, senza dipendenze e senza rete:

- ``<video>.srt``: i sottotitoli, raggruppando le parole gia' trascritte in
  didascalie corte (pausa, punteggiatura, lunghezza massima);
- ``<video>.capitoli.txt``: i capitoli nel formato che accettano YouTube e i
  lettori comuni (``MM:SS Titolo``), uno per cambio di slide; la stessa
  sequenza diventa ``FFmetadata`` per i capitoli incorporati nell'MP4.

Qui si calcolano solo i testi: scriverli e' compito di main (i due file) e di
video (i capitoli dentro il contenitore). Se un file non si puo' scrivere,
chi chiama avvisa e la run resta valida.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from numeri_json import numero_finito

MAX_CARATTERI_RIGA = 84
# Una riga di sottotitolo leggibile sta entro ~42 caratteri (lo standard delle
# didascalie televisive): 84 e' il massimo su DUE righe. Il testo resta
# raggruppato a 84, ma nel file .srt si manda a capo, altrimenti il lettore
# rimpicciolisce il testo o lo taglia ai bordi dello schermo.
MAX_CARATTERI_RIGA_SRT = 42
MAX_DURATA_DIDASCALIA = 6.0
PAUSA_SECONDI = 0.8

# Parole che si attaccano alla precedente senza spazio (punteggiatura chiusa).
_ATTACCATE = frozenset({".", ",", ";", ":", "!", "?", ")", "]", "}", "%", "»", '"'})


def _numero(valore: object) -> float | None:
    """Secondo finito e non negativo, oppure None se il dato e' sporco."""
    numero = numero_finito(valore, stringhe=True)
    if numero is None or numero < 0.0:
        return None
    return numero


def _parole_pulite(words: Sequence[Mapping[str, Any]]) -> list[tuple[float, float, str]]:
    """(inizio, fine, testo) per ogni parola utilizzabile, in ordine di tempo.

    Whisper mette spesso lo spazio iniziale nelle parole; qui si conserva il
    testo grezzo (senza newline) e si calcola la fine dal timestamp della
    parola stessa, se c'e', altrimenti dalla parola successiva.
    """
    grezze: list[tuple[float, float | None, str]] = []
    for w in words:
        if not isinstance(w, Mapping):
            continue
        testo = " ".join(str(w.get("word", "")).split())
        if not testo:
            continue
        inizio = _numero(w.get("start"))
        if inizio is None:
            continue
        fine = _numero(w.get("end"))
        grezze.append((inizio, fine, testo))
    grezze.sort(key=lambda voce: voce[0])
    fuori: list[tuple[float, float, str]] = []
    for i, (inizio, fine, testo) in enumerate(grezze):
        prossimo = grezze[i + 1][0] if i + 1 < len(grezze) else None
        if fine is None or fine <= inizio:
            fine = prossimo if prossimo is not None and prossimo > inizio else inizio + 0.25
        if prossimo is not None and fine > prossimo:
            fine = max(inizio + 0.05, prossimo)
        fuori.append((inizio, fine, testo))
    return fuori


def _incolla(testo: str, pezzo: str) -> str:
    """Aggiunge una parola a ``testo`` rispettando punteggiatura e spazi."""
    if not pezzo:
        return testo
    if not testo:
        return pezzo
    # `_ATTACCATE` contiene solo caratteri singoli: basta il primo.
    if pezzo[0] in _ATTACCATE:
        return testo + pezzo
    return testo + " " + pezzo


def _unisci_parole(parole: Sequence[str]) -> str:
    """Unisce pezzi di parola rispettando punteggiatura e spazio iniziale."""
    testo = ""
    for pezzo in parole:
        testo = _incolla(testo, pezzo)
    return " ".join(testo.split())


def _tempo_srt(secondi: float) -> str:
    """``HH:MM:SS,mmm`` per il formato SubRip."""
    millisecondi = max(0, round(secondi * 1000))
    ore, resto = divmod(millisecondi, 3_600_000)
    minuti, resto = divmod(resto, 60_000)
    sec, ms = divmod(resto, 1000)
    return f"{ore:02d}:{minuti:02d}:{sec:02d},{ms:03d}"


def _tempo_vtt(secondi: float) -> str:
    """``HH:MM:SS.mmm`` per WebVTT: stessi numeri dell'SRT, punto al posto
    della virgola (il separatore decimale di SubRip il WebVTT non lo accetta)."""
    return _tempo_srt(secondi).replace(",", ".")


def _tempo_capitolo(secondi: float) -> str:
    """``M:SS`` (o ``H:MM:SS`` oltre l'ora) per i capitoli."""
    interi = max(0, int(secondi))
    ore, resto = divmod(interi, 3600)
    minuti, sec = divmod(resto, 60)
    if ore:
        return f"{ore}:{minuti:02d}:{sec:02d}"
    return f"{minuti:02d}:{sec:02d}"


def didascalie_da_parole(
    words: Sequence[Mapping[str, Any]],
    durata: float | None = None,
) -> list[tuple[float, float, str]]:
    """Raggruppa le parole in didascalie leggibili: (inizio, fine, testo)."""
    parole = _parole_pulite(words)
    if not parole:
        return []
    limite = _numero(durata)
    didascalie: list[tuple[float, float, str]] = []

    def _aggiungi(gruppo: list[tuple[float, float, str]]) -> None:
        if not gruppo:
            return
        inizio = gruppo[0][0]
        fine = max(gruppo[-1][1], inizio + 0.25)
        if limite is not None and limite > 0.0:
            if inizio >= limite:
                # Parola oltre la durata dichiarata (l'ASR sborda sull'audio,
                # oppure la durata e' sbagliata): non c'e' un istante in cui
                # mostrarla. Prima inizio e fine venivano entrambi clampati a
                # `limite` e il file .srt riceveva una cue di durata zero
                # (`00:00:10,000 --> 00:00:10,000`), che i lettori o saltano o
                # mostrano per un fotogramma.
                return
            fine = min(max(fine, inizio + 0.05), limite)
        testo = _unisci_parole([p[2] for p in gruppo])
        if testo and fine > inizio:
            didascalie.append((inizio, fine, testo))

    gruppo: list[tuple[float, float, str]] = []
    testo_gruppo = ""
    for inizio, fine, testo in parole:
        if gruppo:
            inizio_gruppo = gruppo[0][0]
            fine_gruppo = gruppo[-1][1]
            testo_con = _incolla(testo_gruppo, testo)
            if (
                inizio - fine_gruppo >= PAUSA_SECONDI
                or fine - inizio_gruppo > MAX_DURATA_DIDASCALIA
                or len(testo_con) > MAX_CARATTERI_RIGA
            ):
                _aggiungi(gruppo)
                gruppo = []
                testo_gruppo = ""
            elif testo_gruppo and testo_gruppo[-1] in ".!?" and len(testo_gruppo) >= 20:
                # Fine frase: la didascalia si chiude qui, la prossima riparte.
                gruppo.append((inizio, fine, testo))
                _aggiungi(gruppo)
                gruppo = []
                testo_gruppo = ""
                continue
        gruppo.append((inizio, fine, testo))
        testo_gruppo = _incolla(testo_gruppo, testo)
        # Fine frase raggiunta con questa parola: chiude la didascalia.
        if testo_gruppo and testo_gruppo[-1] in ".!?" and len(testo_gruppo) >= 20:
            _aggiungi(gruppo)
            gruppo = []
            testo_gruppo = ""
    _aggiungi(gruppo)
    # Il minimo di 0,25s di `_aggiungi` puo' spingere la fine OLTRE l'inizio
    # della didascalia successiva (parole molto ravvicinate): due cue
    # sovrapposte si vedono insieme e i lettori le gestiscono male. La fine di
    # una non supera mai l'inizio della prossima, quando questo lascia un
    # intervallo valido. Una cue con inizio uguale alla fine si scarta: un
    # lettore non puo' mostrarla.
    fuori: list[tuple[float, float, str]] = []
    for inizio, fine, testo in didascalie:
        if fine <= inizio:
            continue
        if fuori and fuori[-1][0] < inizio < fuori[-1][1]:
            fuori[-1] = (fuori[-1][0], inizio, fuori[-1][2])
        fuori.append((inizio, fine, testo))
    return fuori


def _a_capo_srt(testo: str, larghezza: int = MAX_CARATTERI_RIGA_SRT) -> str:
    """Manda a capo una didascalia lunga su DUE righe, al confine di parola.

    Una riga sola da 84 caratteri esce dallo schermo o viene rimpicciolita dai
    lettori: si spezza vicino alla meta' preferendo un taglio che rispetti
    ``larghezza`` su entrambe le righe. Il testo e' gia' limitato a
    ``MAX_CARATTERI_RIGA``, quindi due righe bastano sempre; una parola unica
    piu' lunga della soglia resta intera (non si spezza a meta' parola).
    """
    testo = testo.strip()
    if larghezza < 1 or len(testo) <= larghezza:
        return testo
    spazi = [i for i, ch in enumerate(testo) if ch == " "]
    if not spazi:
        return testo
    meta = len(testo) / 2.0
    validi = [i for i in spazi if i <= larghezza and len(testo) - i - 1 <= larghezza]
    taglio = min(validi or spazi, key=lambda i: (abs(i - meta), i))
    prima, dopo = testo[:taglio].rstrip(), testo[taglio + 1 :].lstrip()
    if not prima or not dopo:
        return testo
    return prima + "\n" + dopo


def srt_da_parole(
    words: Sequence[Mapping[str, Any]],
    durata: float | None = None,
) -> str:
    """Contenuto completo di un file ``.srt`` (stringa vuota senza parole)."""
    didascalie = didascalie_da_parole(words, durata)
    blocchi: list[str] = []
    for numero, (inizio, fine, testo) in enumerate(didascalie, start=1):
        blocchi.append(
            f"{numero}\n{_tempo_srt(inizio)} --> {_tempo_srt(fine)}\n{_a_capo_srt(testo)}\n"
        )
    return "\n".join(blocchi)


def vtt_da_parole(
    words: Sequence[Mapping[str, Any]],
    durata: float | None = None,
) -> str:
    """Contenuto completo di un file ``.vtt`` (WebVTT), stringa vuota senza parole.

    Stesse didascalie e stesso a-capo dell'SRT (una sola raggruppatura: se le
    due versioni dicessero cose diverse, l'una sarebbe la sbagliata). In piu'
    c'e' l'intestazione ``WEBVTT`` obbligatoria e i millisecondi col punto, che
    il WebVTT richiede. I browser leggono il VTT nativamente con ``<track>``;
    l'SRT resta per i programmi che vogliono solo quello.
    """
    didascalie = didascalie_da_parole(words, durata)
    if not didascalie:
        return ""
    blocchi: list[str] = []
    for numero, (inizio, fine, testo) in enumerate(didascalie, start=1):
        blocchi.append(
            f"{numero}\n{_tempo_vtt(inizio)} --> {_tempo_vtt(fine)}\n{_a_capo_srt(testo)}\n"
        )
    return "WEBVTT\n\n" + "\n".join(blocchi)


def capitoli_da_segmenti(
    segmenti: Sequence[Mapping[str, Any]],
    titoli: Mapping[int, str] | None = None,
) -> list[tuple[float, str]]:
    """Capitoli del video: (inizio in secondi, titolo) da ``slide``/``start``.

    L'elenco e' sempre crescente nel tempo, con un capitolo solo per istante:
    e' la stessa regola che ``capitoli_ffmetadata`` applica ai capitoli
    incorporati nell'MP4. Prima l'ordine era quello dei segmenti in ingresso:
    con due segmenti allo stesso secondo il file ``.capitoli.txt`` elencava due
    capitoli su un istante solo, mentre dentro il video ne restava uno, e i due
    artefatti dicevano cose diverse.
    """
    titoli = titoli or {}
    grezzi: list[tuple[float, str]] = []
    for seg in segmenti:
        if not isinstance(seg, Mapping):
            continue
        inizio = _numero(seg.get("start"))
        if inizio is None:
            continue
        try:
            slide = int(seg.get("slide"))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            continue
        if slide <= 0:
            continue
        titolo = " ".join(str(titoli.get(slide, "")).split())
        grezzi.append((inizio, f"Slide {slide}" + (f" — {titolo}" if titolo else "")))
    if not grezzi:
        return []
    # Ordinamento stabile: a parita' di istante resta l'ordine dei segmenti.
    grezzi.sort(key=lambda voce: voce[0])
    capitoli: list[tuple[float, str]] = []
    if grezzi[0][0] > 0.05:
        capitoli.append((0.0, "Introduzione"))
    for inizio, etichetta in grezzi:
        # Un capitolo per istante (il secondo episodio sarebbe indistinguibile
        # nella descrizione e verrebbe scartato nell'MP4).
        if capitoli and inizio <= capitoli[-1][0] + 1e-6:
            continue
        # Con --skip-slides la stessa slide puo' ripetersi in segmenti
        # consecutivi: un capitolo per volta, non uno per segmento.
        if capitoli and capitoli[-1][1] == etichetta:
            continue
        capitoli.append((inizio, etichetta))
    return capitoli


# Regole dei capitoli di YouTube (guida ufficiale): il primo marcatore a
# 0:00, almeno tre marcatori, ogni capitolo lungo almeno 10 secondi. Non sono
# regole nostre: se non valgono, YouTube ignora la descrizione come capitoli.
YOUTUBE_MIN_CAPITOLI = 3
YOUTUBE_MIN_SECONDI_CAPITOLO = 10.0
YOUTUBE_PRIMO_CAPITOLO_MAX = 0.5


def problemi_capitoli_youtube(
    capitoli: Sequence[tuple[float, str]],
    durata_totale: float,
) -> list[str]:
    """Cosa impedirebbe a YouTube di mostrare questi capitoli (frasi pronte).

    Solo diagnosi: nessun capitolo viene aggiunto, tolto o spostato. Una lista
    vuota significa che, dalle regole note, la descrizione puo' funzionare.
    Se la durata non e' nota si controllano solo i tempi di inizio.
    """
    if not capitoli:
        return []
    problemi: list[str] = []
    inizio_primo = _numero(capitoli[0][0])
    if inizio_primo is None or inizio_primo > YOUTUBE_PRIMO_CAPITOLO_MAX:
        problemi.append("il primo capitolo non parte da 0:00")
    if len(capitoli) < YOUTUBE_MIN_CAPITOLI:
        problemi.append(
            f"servono almeno {YOUTUBE_MIN_CAPITOLI} capitoli, ce ne sono {len(capitoli)}"
        )
    durata = _numero(durata_totale)
    if durata is None or durata <= 0.0:
        return problemi
    for i, (inizio, titolo) in enumerate(capitoli):
        inizio_valido = _numero(inizio)
        fine = _numero(capitoli[i + 1][0]) if i + 1 < len(capitoli) else durata
        if inizio_valido is None or fine is None:
            continue
        if fine - inizio_valido < YOUTUBE_MIN_SECONDI_CAPITOLO - 1e-9:
            problemi.append(
                f"il capitolo «{titolo}» dura meno di {YOUTUBE_MIN_SECONDI_CAPITOLO:.0f} secondi"
            )
    return problemi


def formatta_capitoli(capitoli: Sequence[tuple[float, str]]) -> str:
    """Testo dei capitoli (formato ``MM:SS Titolo``), pronto per la descrizione."""
    righe = [f"{_tempo_capitolo(inizio)} {titolo}" for inizio, titolo in capitoli]
    return "\n".join(righe) + ("\n" if righe else "")


def capitoli_txt(
    segmenti: Sequence[Mapping[str, Any]],
    titoli: Mapping[int, str] | None = None,
) -> str:
    """Testo dei capitoli (formato ``MM:SS Titolo``), pronto per la descrizione."""
    return formatta_capitoli(capitoli_da_segmenti(segmenti, titoli))


def capitoli_da_sequenza(
    slide_ids: Sequence[int],
    durations: Sequence[float],
    titoli: Mapping[int, str] | None = None,
) -> list[tuple[float, str]]:
    """Capitoli del video dalla SEQUENZA mostrata (slide, durata) e dai titoli.

    La sequenza e' quella realmente montata (con ``--skip-slides`` la stessa
    slide puo' ripetersi): i tempi di inizio si accumulano dalle durate, come
    nel report. E' una sorgente sola per il ``.capitoli.txt`` e per i capitoli
    incorporati nell'MP4: due calcoli diversi darebbero due verita'.
    """
    segmenti: list[dict[str, object]] = []
    inizio = 0.0
    for slide, durata in zip(slide_ids, durations, strict=True):
        segmenti.append({"slide": int(slide), "start": round(inizio, 3)})
        inizio += float(durata)
    return capitoli_da_segmenti(segmenti, titoli)


def _escape_ffmetadata(testo: str) -> str:
    """Valore sicuro per il formato FFmetadata (``ffmpeg`` ``-map_chapters``).

    Nel formato i caratteri ``\\``, ``=``, ``;`` e ``#`` vanno preceduti da
    backslash, e un a capo chiuderebbe il campo: qui diventa uno spazio (i
    titoli sono gia' su una riga sola).
    """
    fuori: list[str] = []
    for ch in str(testo):
        if ch in "\\=;#":
            fuori.append("\\" + ch)
        elif ch in "\r\n":
            fuori.append(" ")
        else:
            fuori.append(ch)
    return "".join(fuori)


def capitoli_ffmetadata(
    capitoli: Sequence[tuple[float, str]],
    durata_totale: float,
) -> str:
    """Contenuto FFmetadata dei capitoli, da passare a ``ffmpeg -map_chapters``.

    Formato: ``;FFMETADATA1`` e un blocco ``[CHAPTER]`` per capitolo con tempi
    in millisecondi. Lo leggono ffmpeg e i lettori che mostrano i capitoli
    (VLC, IINA, QuickTime, YouTube dopo l'upload). ``durata_totale`` chiude
    l'ultimo capitolo; inizio non valido/negativo, fuori durata, titolo vuoto
    si scartano e due capitoli con lo stesso inizio si fondono (resta il
    primo). Stringa vuota se non resta niente di valido.
    """
    limite = _numero(durata_totale)
    if limite is None or limite <= 0.0 or not capitoli:
        return ""
    grezzi: list[tuple[float, str]] = []
    for inizio_grezzo, titolo_grezzo in capitoli:
        inizio = _numero(inizio_grezzo)
        titolo = " ".join(str(titolo_grezzo or "").split())
        if inizio is None or not titolo or inizio >= limite:
            continue
        grezzi.append((inizio, titolo))
    grezzi.sort(key=lambda voce: voce[0])
    validi: list[tuple[float, str]] = []
    for inizio, titolo in grezzi:
        if validi and inizio <= validi[-1][0] + 1e-6:
            continue
        validi.append((inizio, titolo))
    if not validi:
        return ""
    righe = [";FFMETADATA1"]
    for i, (inizio, titolo) in enumerate(validi):
        fine = validi[i + 1][0] if i + 1 < len(validi) else limite
        inizio_ms = max(0, round(inizio * 1000))
        fine_ms = max(inizio_ms + 1, round(fine * 1000))
        righe.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={inizio_ms}",
                f"END={fine_ms}",
                f"title={_escape_ffmetadata(titolo)}",
            ]
        )
    return "\n".join(righe) + "\n"


def nomi_file_accessori(output_path: Path) -> tuple[Path, Path]:
    """I due file accanto al video: ``video.srt`` e ``video.capitoli.txt``."""
    return (
        output_path.with_name(output_path.stem + ".srt"),
        output_path.with_name(output_path.stem + ".capitoli.txt"),
    )


def percorso_vtt(output_path: Path) -> Path:
    """Il WebVTT accanto al video: ``video.vtt`` (stesse didascalie dell'SRT)."""
    return output_path.with_name(output_path.stem + ".vtt")


# Codici ISO 639-2 per la traccia sottotitoli dentro l'MP4: i lettori
# mostrano "Italiano"/"Inglese" leggendo questo tag, non il nome del file.
_LINGUE_MUX = {
    "it": "ita",
    "en": "eng",
    "fr": "fra",
    "de": "deu",
    "es": "spa",
    "pt": "por",
}


def codice_lingua_sottotitoli(lang: str) -> str:
    """Codice a tre lettere per la traccia sottotitoli (``ita`` se non noto).

    ``--lang`` puo' essere ``auto``, un codice a due lettere o una coppia
    ``ita+eng``: per il tag della traccia si prende la prima lingua. Un
    valore gia' a tre lettere resta com'e'; qualunque altra cosa ricade su
    ``ita``, il default del progetto.
    """
    prima = str(lang or "").split("+", 1)[0].strip().lower()
    if prima in _LINGUE_MUX:
        return _LINGUE_MUX[prima]
    lettere = "".join(ch for ch in prima if "a" <= ch <= "z")
    if len(lettere) == 3:
        return lettere
    return "ita"
