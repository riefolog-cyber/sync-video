#!/usr/bin/env python3
"""Sottotitoli SRT e capitoli dal lavoro che la pipeline ha gia' fatto.

I due file che servono per pubblicare un video non richiedono analisi nuova: la
trascrizione ha il tempo di ogni parola al decimo di secondo, la timeline sa
quando entra ogni slide. Qui c'e' solo la formattazione, e sta fuori da
``video.py`` perche' il video non li usa: chi scrive un .srt non deve
importare moviepy.

La fine di un sottotitolo e' l'inizio della parola successiva, che e' anche
il punto in cui il parlato riprende: meglio una pausa a schermo che due righe
sovrapposte. Quando la trascrizione porta anche la ``end`` della parola la si
usa per MISURARE il silenzio: un silenzio lungo chiude la riga (il testo resta
pero' visibile fino alla parola dopo, non si accorcia al primo istante di
silenzio).
"""

from __future__ import annotations

import difflib
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from config import STOPWORDS_ITA, atomic_write_text, log

# Una riga da 42 caratteri sta in un sottotitolo su schermo normale senza
# costringere l'occhio a rincorrerla; due righe sono il massimo leggibile, e
# sono quelle che stanno in un cue.
MAX_CARATTERI_RIGA = 42
MAX_CARATTERI_CUE = MAX_CARATTERI_RIGA * 2
# Un silenzio piu' lungo di cosi' chiude la riga: e' la punteggiatura che la
# trascrizione non ha.
PAUSA_TAGLIO = 0.4
# Durata da assumere per una parola quando la trascrizione non dice la fine.
DURATA_PAROLA_STIMATA = 0.30
# Oltre ~7s un sottotitolo resta a schermo mentre il parlato e' andato avanti.
MAX_SECONDI_CUE = 7.0
# Velocita' di lettura e durata minima: oltre ~20 caratteri al secondo il
# sottotitolo si legge solo fermando il video, e sotto il secondo lampeggia.
CPS_MAX = 20.0
MIN_SECONDI_CUE = 1.0
# Coda dell'ultima riga: senza, l'ultimo sottotitolo dura zero e sparisce.
CODA_ULTIMA_PAROLA = 0.8
# Quanto una riga deve sembrare testo per diventare un titolo di capitolo:
# l'OCR delle slide infografiche restituisce anche righe di soli trattini.
QUALITA_MINIMA_TITOLO = 0.6
# Attacchi consonantici italiani legittimi: «STRUTTURE», «SPRING», «SCRUM»
# non sono errori OCR, mentre «inggtanno» o «sffsite» lo sono.
_ONSET_ITALIANI = frozenset(
    {
        "str", "scr", "spr", "spl", "sfr", "sbr", "sgr", "scl", "tgl", "gli", "gnl",
        "rch",  # "marchio", "girarchia": tre consonanti legittime
        # gruppi dopo una nasale: "conFLITTO", "conFRONTO", "istanZA"...
        "nfl", "nfr", "ntr", "nst", "nsp", "ncr", "ngr", "ncl", "npl", "nsf", "nsc",
        "sch", "sce", "sci", "nch", "ngh", "ngl",
    # Gruppi che attraversano il confine di sillaba ("com-ple-ta",
    # "at-tra-ver-so", "sem-pre", "o-cchi"): senza queste voci parole
    # italiane comuni venivano dichiarate rumore OCR e il titolo
    # "Cosa succederebbe..." risultava inaffidabile.
    "mpl", "mpr", "mbr", "mpt", "ltr", "rpr", "cch", "ttr", "ppr", "ffr",
    "bbr", "ccr", "sbl", "sdr",
    }
)
# Acronimi noti (anche senza vocali) e frammenti che l'OCR inventa sulle
# slide decorative: entrambi devono essere riconosciuti, non dedotti dalla
# sola presenza di una vocale.
_ACRONIMI_NOTI = frozenset(
    {
        "ai", "cd", "tv", "ux", "ui", "pdf", "sql", "xml", "css", "gif",
        "cpu", "gpu", "ram", "api", "html", "url", "ip", "faq", "nasa",
        "gdpr", "ue",
    }
)
_RUMORI_NOTI = frozenset({"inte", "st", "rrar", "nere", "mme"})
# L'ASR emette l'elisione in DUE token ("l" + "'Unione") o con l'apostrofo
# attaccato al primo ("un'" + "azienda"). Senza ricomporli il SRT mostra
# "l 'Unione" e "un' azienda": non e' italiano, e' un artefatto del decoder.
_APOSTROFI = frozenset({"'", "’", "´"})
_CLITICI = frozenset(
    {
        "l", "d", "c", "un", "gl", "sull", "all", "dall", "dell", "nell",
        "coll", "sul", "nel", "dal", "del", "al", "col", "cos", "agl",
        "dagl", "degl", "sugl", "po'",
    }
)
# Riempitive che aprono il parlato ma non sono il titolo del capitolo.
_RIEMPITIVE_PARLATO = frozenset(
    {
        "eh", "mmh", "mh", "ok", "bene", "ecco", "assolutamente", "esatto",
        "cerissimo", "certissimo", "allora", "ora", "quindi", "cioe", "cioè",
    }
)
# Filtri e simboli che non compaiono in un titolo scritto a mano: l'OCR li
# inventa sulle slide decorative ("30T_ =I Chatbot", "teTeetTe=o=").
_SIMBOLI_RUMORE = re.compile(r"[=_|<>{}\[\]\\#&]|\d+[A-Za-z_]|[A-Za-z]+\d+[A-Za-z_]")


def _sequenza_rumorosa(parola: str) -> bool:
    """Tre vocali, o tre consonanti che non sono un attacco italiano."""
    basso = parola.lower()
    if re.search(r"[aeiou]{3,}", basso):
        return True
    return any(
        m.group(0)[:3] not in _ONSET_ITALIANI
        for m in re.finditer(r"[bcdfghjklmnpqrstvwxyz]{3,}", basso)
    )
# Titolo di capitolo: oltre ~60 caratteri YouTube lo tronca da solo, e peggio.
# YouTube accetta fino a 100 caratteri per un titolo di capitolo: serve tutto
# lo spazio per mettere argomento + sintesi senza tagliare a meta' parola.
MAX_CARATTERI_CAPITOLO = 100
# YouTube scarta i capitoli piu' corti di 10s: qui sotto si fondono con i
# consecutivi invece di scrivere un file che il sito ignorerebbe a meta'.
MIN_SECONDI_CAPITOLO = 10.0


def timestamp_srt(secondi: float) -> str:
    """``HH:MM:SS,mmm``: l'unico formato che serve (SRT).

    Si arrotonda ai millisecondi UNA volta sola e poi si divide: contare i
    millesimi a parte costringeva a gestire a mano il riporto a 1.000, e un
    ``59.9996`` diventava ``00:00:59,1000``.
    """
    # `json.loads` accetta NaN/Infinity: una cache trascrizione sporca li
    # portava fino a `round()`,che sollevava ValueError e faceva perdere SRT e
    # capitoli dell'intera run. Un tempo non finito non e' un istante: 0.
    try:
        valore = float(secondi)
    except (TypeError, ValueError, OverflowError):
        valore = 0.0
    ms = max(0, round(valore * 1000)) if math.isfinite(valore) else 0
    ore, resto = divmod(ms, 3_600_000)
    minuti, resto = divmod(resto, 60_000)
    sec, millesimi = divmod(resto, 1000)
    return f"{ore:02d}:{minuti:02d}:{sec:02d},{millesimi:03d}"


def timestamp_capitolo(secondi: float) -> str:
    """Timestamp da capitolo: ``0:00`` oppure ``1:02:03``.

    YouTube accetta anche le ore, ma solo quando servono: ``0:04:12`` funziona,
    ``00:04:12`` e' rumore per l'occhio.
    """
    # `timestamp_srt` e' gia' protetto, ma qui un tempo non finito (JSON
    # sporco) o una stringa sollevavano ValueError/OverflowError e facevano
    # perdere capitoli e riepilogo per una sola slide.
    try:
        valore = float(secondi)
    except (TypeError, ValueError, OverflowError):
        valore = 0.0
    interi = max(0, int(valore)) if math.isfinite(valore) else 0
    ore, resto = divmod(interi, 3600)
    minuti, sec = divmod(resto, 60)
    if ore:
        return f"{ore}:{minuti:02d}:{sec:02d}"
    return f"{minuti}:{sec:02d}"


def _fine_dichiarata(w: Mapping[str, Any]) -> float:
    """La ``end`` della parola se la trascrizione la porta, altrimenti 0."""
    try:
        return max(0.0, float(w["end"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0.0


def _fine_parola(w: Mapping[str, Any], inizio: float) -> float:
    """Fine della parola: la ``end`` dichiarata, o una stima ragionevole."""
    fine = _fine_dichiarata(w)
    return fine if fine > inizio else inizio + DURATA_PAROLA_STIMATA


def _due_righe(testo: str, max_riga: int) -> str:
    """Testo su al massimo due righe bilanciate (nel SRT separate da ``\\n``).

    Si cerca il taglio che lascia le due righe piu' vicine in lunghezza: un
    taglio a meta' esatto del testo puo' lasciare una riga di tre parole e una
    di otto, che si legge peggio di due righe pari.
    """
    if len(testo) <= max_riga:
        return testo
    parole = testo.split()
    migliore: tuple[int, int] | None = None
    ripiego: tuple[int, int] | None = None
    for i in range(1, len(parole)):
        sinistra = " ".join(parole[:i])
        destra = " ".join(parole[i:])
        lungo = max(len(sinistra), len(destra))
        if lungo <= max_riga:
            sbilancio = abs(len(sinistra) - len(destra))
            if migliore is None or sbilancio < migliore[0]:
                migliore = (sbilancio, i)
        # Nessun taglio sta nel limite: si tiene quello che sborda meno. Due
        # righe da 43 e 41 si leggono meglio di una riga sola da 84, che era
        # il caso dei sottotitoli lunghi rimasti interi a schermo.
        if ripiego is None or lungo < ripiego[0]:
            ripiego = (lungo, i)
    scelta = migliore or ripiego
    if scelta is None:
        # Una parola sola: non c'e' nessun confine dove tagliare.
        return testo
    i = scelta[1]
    return " ".join(parole[:i]) + "\n" + " ".join(parole[i:])


def _fine_frase(parola: str) -> bool:
    """True se chiude una frase: la riga va chiusa qui, non a meta' periodo."""
    return parola.endswith((".", "!", "?", ":", ";"))


def _inizio_parola(w: Mapping[str, Any]) -> float:
    """Inizio della parola, o 0 se il timestamp e' sporco."""
    try:
        t = float(w.get("start", 0.0))
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return t if math.isfinite(t) else 0.0


def _e_clitico(testo: str) -> bool:
    """Vero se `testo` puo' reggere un apostrofo eliso (l', c', un', dall'...)."""
    basso = testo.lower().strip(" .,;:!?\"'“”‘’")
    return basso in _CLITICI


def _unisci_apostrofi(words: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Ricompose le elisioni che il decoder ASR spezza in piu' token.

    Casi visti nella trascrizione reale: ``l`` + ``'Unione``, ``c`` + ``'è``,
    ``un'`` + ``azienda`` e, piu' raro, ``l`` + ``'`` + ``Unione``. Il risultato
    e' una parola sola con l'inizio della prima e la fine dell'ultima, cosi'
    i tempi dei cue restano quelli di prima. Le virgolette vere non sono toccate:
    si incollano solo apostrofi attaccati a una lettera.
    """
    uniti: list[dict[str, Any]] = []
    for w in words:
        testo = str(w.get("word", "")).strip()
        if not testo:
            continue
        if uniti:
            prec = uniti[-1]
            prima = str(prec.get("word", ""))
            # "l" + "'Unione" -> "l'Unione"
            if testo[0] in _APOSTROFI and testo[1:2].isalpha() and _e_clitico(prima):
                prec["word"] = prima + "'" + testo[1:]
                prec["end"] = _fine_dichiarata(w) or prec.get("end", prec.get("start", 0.0))
                continue
            # "un'" + "azienda" -> "un'azienda"
            if prima[-1:] in _APOSTROFI and testo[:1].isalpha():
                prec["word"] = prima + testo
                prec["end"] = _fine_dichiarata(w) or prec.get("end", prec.get("start", 0.0))
                continue
            # Un apostrofo da solo non e' una parola: si attacca alla precedente.
            if testo in _APOSTROFI:
                prec["word"] = prima + "'"
                continue
        nuovo = dict(w)
        nuovo["word"] = testo
        uniti.append(nuovo)
    return uniti


def _chiave_parola(testo: str) -> str:
    """Chiave di confronto: minuscole, senza punteggiatura, apostrofo unificato."""
    basso = testo.lower().replace("’", "'")
    return "".join(c for c in basso if c.isalnum() or c == "'")


def _parole_simili(a: str, b: str) -> bool:
    """Vero se due token sono lo stesso, o una correzione di un carattere."""
    if a == b:
        return True
    if len(a) < 4 or abs(len(a) - len(b)) > 1:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.86


def _blocco_ripetuto(a: Sequence[str], b: Sequence[str]) -> bool:
    """Vero se due blocchi della stessa lunghezza dicono quasi la stessa cosa.

    Il PRIMO token deve coincidere (o essere una correzione di un carattere):
    senza questa ancora bastavano due parole comuni fuori posto per cancellare
    una frase vera («costruisce Se un'azienda» scambiato per «fisico Se
    un'azienda»). Con tre parole si esige il blocco intero, con quattro o piu'
    si tollera una sola variante ("costruisce" / "costruisci").
    """
    if len(a) < 3 or not _parole_simili(a[0], b[0]):
        return False
    uguali = sum(_parole_simili(x, y) for x, y in zip(a, b, strict=True))
    # L'ULTIMO token deve coincidere: la variante tollerata sta nel mezzo.
    # Senza questa condizione un blocco di 4 con sole 3 parole uguali
    # cancellava anche la prima parola NUOVA dopo la rilettura.
    return _parole_simili(a[-1], b[-1]) and uguali >= (len(a) if len(a) == 3 else len(a) - 1)


def _rimuovi_ripetizioni(
    words: Sequence[Mapping[str, Any]],
    *,
    finestra: float = 2.0,
    min_parole: int = 3,
    max_parole: int = 12,
) -> list[dict[str, Any]]:
    """Toglie le riletture del decoder a batch (LA riga ripetuta 2-3 volte).

    Il batch decoding puo' riascoltare un secondo di audio e riscrivere la
    stessa frase con lievi varianti ("costruisce" / "costruisci"): il dedup
    parola per parola di `transcription` non le riconosce, e nel SRT usciva
    "Se un'azienda costruisce Se un'azienda costruisce Se un'azienda...".
    Si confrontano blocchi di almeno 3 parole con distanza di edit 1 per
    token, e solo se il secondo blocco comincia entro `finestra` dal primo:
    una ripetizione voluta del relatore a distanza di secondi resta.
    """
    chiavi = [_chiave_parola(str(w.get("word", ""))) for w in words]
    tempi = [_inizio_parola(w) for w in words]
    pulite: list[dict[str, Any]] = []
    i = 0
    while i < len(words):
        salta = 0
        for j in range(max(0, i - max_parole), i - 1):
            if tempi[i] - tempi[j] > finestra:
                continue
            massimo = min(max_parole, i - j, len(words) - i)
            for lunghezza in range(massimo, min_parole - 1, -1):
                if _blocco_ripetuto(chiavi[i : i + lunghezza], chiavi[j : j + lunghezza]):
                    salta = lunghezza
                    break
            if salta:
                break
        if salta:
            i += salta
            continue
        pulite.append(dict(words[i]))
        i += 1
    return pulite


def prepara_parole(words: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Parole pulite per SRT e titoli: elisioni intere, nessuna rilettura."""
    return _rimuovi_ripetizioni(_unisci_apostrofi(words))


def costruisci_cue(
    words: Sequence[Mapping[str, Any]],
    *,
    max_caratteri: int = MAX_CARATTERI_CUE,
    max_secondi: float = MAX_SECONDI_CUE,
    pausa: float = PAUSA_TAGLIO,
) -> list[tuple[float, float, str]]:
    """Raggruppa le parole in sottotitoli leggibili: (inizio, fine, testo).

    Le regole sono quattro, in ordine di forza: non superare ``max_caratteri``,
    non restare a schermo oltre ``max_secondi``, chiudere dove c'e' un
    silenzio lungo ``pausa``, e chiudere a fine frase quando la riga e' gia'
    abbastanza piena (chiudere ogni punto produrrebbe sottotitoli di tre
    parole).

    Le parole vengono ORDINATE per tempo: un solo timestamp fuori posto
    (correzione ASR/OCR, vedi `chunks`) faceva chiudere l'ultima riga con la
    fine della parola sbagliata, produceva un cue con tempi invertiti e
    `build_srt` lo scartava: l'intero file .srt spariva senza avviso.
    """

    def _tempo(w: Mapping[str, Any]) -> float:
        try:
            valore = float(w.get("start", 0.0))
        except (TypeError, ValueError, OverflowError):
            return float("inf")
        return valore if math.isfinite(valore) else float("inf")

    words = sorted(words, key=_tempo)
    cue: list[tuple[float, float, str]] = []
    corrente: list[str] = []
    inizio = 0.0
    ultimo = 0.0  # inizio dell'ultima parola accettata
    fine_precedente = 0.0  # fine (stimata) dell'ultima parola accettata
    coda = 0.0  # fine dichiarata dell'ultima parola: la coda non deve tagliarla

    def chiudi(fine: float) -> None:
        # Nessun allungamento della fine: il sottotitolo finisce dove comincia
        # la parola successiva, cosi' due righe non si sovrappongono mai a
        # schermo (un allungamento "estetico" le farebbe accavallare).
        nonlocal corrente
        if not corrente:
            return
        # Mai oltre ``max_secondi``: con le parole rade il sottotitolo
        # precedente resterebbe a schermo mentre il parlato e' gia' avanti.
        testo = _due_righe(" ".join(corrente), max(1, max_caratteri // 2))
        cue.append((inizio, min(fine, inizio + max_secondi), testo))
        corrente = []

    for w in words:
        testo = str(w.get("word", "")).strip()
        if not testo or "start" not in w:
            continue  # una parola senza tempo non puo' stare in un sottotitolo
        try:
            t = float(w["start"])
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(t):
            # Le parole non databili vengono messe in fondo da `_tempo`, ma
            # arrivavano qui lo stesso: `chiudi(inf)` stirava il cue precedente
            # a `max_secondi`, e NaN esplodeva in `timestamp_srt`.
            continue
        ultimo = t
        coda = _fine_dichiarata(w)  # solo l'ultima conta: le altre sono gia' chiuse
        fine_parola = _fine_parola(w, t)
        silenzio_lungo = corrente and (t - fine_precedente) >= pausa
        if not corrente or silenzio_lungo:
            if corrente:
                chiudi(t)
            inizio = t
            corrente = [testo]
            fine_precedente = fine_parola
            continue
        proposta = " ".join([*corrente, testo])
        troppo_lunga = len(proposta) > max_caratteri
        troppo_lenta = (t - inizio) > max_secondi
        frase_piena = _fine_frase(corrente[-1]) and len(" ".join(corrente)) >= max_caratteri // 2
        if troppo_lunga or troppo_lenta or frase_piena:
            chiudi(t)
            inizio = t
            corrente = [testo]
        else:
            corrente.append(testo)
        fine_precedente = fine_parola

    if corrente:
        # L'ultima riga non ha una parola dopo da cui prendere la fine: le si
        # dà una coda, altrimenti durerebbe zero e sparirebbe subito.
        chiudi(max(ultimo + CODA_ULTIMA_PAROLA, coda))
    return cue


def _testo_piatto(testo: str) -> str:
    """Testo su una riga sola: per misurare la lettura il \\n non conta."""
    return " ".join(testo.split())


def _adegua_lettura(
    cue: Sequence[tuple[float, float, str]],
    *,
    cps_max: float = CPS_MAX,
    min_secondi: float = MIN_SECONDI_CUE,
    max_caratteri: int = MAX_CARATTERI_CUE,
    max_secondi: float = MAX_SECONDI_CUE,
) -> list[tuple[float, float, str]]:
    """Unisce i cue che restano a schermo troppo poco per essere letti.

    La densita' (caratteri al secondo) non si puo' correggere qui: dipende da
    quanto parla il relatore, e spezzare un cue in proporzione lascia il
    rapporto identico (meta' testo per meta' tempo). Quello che si puo' fare e'
    togliere i lampi: un cue sotto il secondo si unisce al vicino (prima o
    dopo), ma solo se il testo unito resta in un cue e non supera ``cps_max``.
    """
    uniti: list[tuple[float, float, str]] = []
    for inizio, fine, testo in cue:
        if uniti:
            p_inizio, p_fine, p_testo = uniti[-1]
            unito = _testo_piatto(p_testo) + " " + _testo_piatto(testo)
            durata = fine - p_inizio
            # Il lampo puo' essere il cue che arriva (una parola isolata dopo
            # una riga gia' piena: "industriale." a 0,16s) oppure quello
            # prima. Si guardano tutte e due le durate: controllando solo la
            # precedente il caso frequente, il lampo in coda, non si correggeva
            # mai.
            lampo = fine - inizio < min_secondi or p_fine - p_inizio < min_secondi
            if (
                lampo
                and len(unito) <= max_caratteri
                and durata <= max_secondi
                and len(unito) / max(durata, 1e-9) <= cps_max
            ):
                uniti[-1] = (p_inizio, fine, _due_righe(unito, max(1, max_caratteri // 2)))
                continue
        uniti.append((inizio, fine, testo))
    return uniti


def build_srt(
    words: Sequence[Mapping[str, Any]], durata: float | None = None
) -> str:
    """Contenuto di un file .srt. Stringa vuota se non ci sono parole.

    ``durata`` e' quella dell'audio: nessun sottotitolo deve restare a schermo
    dopo la fine del video.
    """
    # Le elisioni spezzate e le riletture del decoder si correggono QUI, non
    # nelle parole della pipeline: i tempi delle ancore e della timeline devono
    # restare quelli che la trascrizione ha prodotto.
    cue = _adegua_lettura(costruisci_cue(prepara_parole(words)))
    righe: list[str] = []
    numero = 0
    for inizio, fine, testo in cue:
        if durata is not None:
            if inizio >= durata:
                # Il clamp porterebbe `fine` sotto `inizio`: un cue con i tempi
                # invertiti viene rifiutato dal player (o peggio, letto al
                # contrario). Si scarta e la numerazione resta consecutiva.
                log.debug("   Cue oltre la fine dell'audio scartato (%.1fs).", inizio)
                continue
            fine = min(fine, durata)
        if fine <= inizio:
            # Difesa finale: anche senza `durata` un tempo invertito non e' un
            # sottotitolo valido.
            log.debug("   Cue con tempi invertiti scartato (%.1f-%.1fs).", inizio, fine)
            continue
        numero += 1
        righe.append(str(numero))
        righe.append(f"{timestamp_srt(inizio)} --> {timestamp_srt(fine)}")
        righe.append(testo)
        righe.append("")
    return "\n".join(righe)


def _pulisci_virgolette(testo: str) -> str:
    """Abbina ‘ e ’ con uno stack: solo le virgolette spaiate vanno via.

    «’» fra lettera e lettera o cifra (d’uscita, L’80) e' un apostrofo,
    non una chiusura. Le aperture non chiuse si tolgono dall'ultima in poi;
    le chiusure senza apertura si tolgono dalla prima in poi.
    """
    out = testo.strip()
    aperti: list[int] = []
    spaiate: list[int] = []
    for i, c in enumerate(out):
        if c == "‘":
            aperti.append(i)
        elif c == "’":
            # Fra lettere (o lettera e cifra) e' un apostrofo (d’uscita,
            # L’80) SOLO se non c'e' un'apertura da chiudere: altrimenti e'
            # la virgoletta di "‘La legge’80".
            # Apostrofo fra lettere (nell’interpretazione, d’uscita), o con
            # una cifra SUBITO dopo quando non c'e' un'apertura da chiudere
            # (L’80). Con un'apertura pendente e' la chiusura di ‘legge’80.
            successivo = out[i + 1] if i + 1 < len(out) else ""
            apostrofo = (
                i > 0
                and out[i - 1].isalpha()
                and (
                    successivo.isalpha()
                    or (successivo.isdigit() and not aperti)
                )
            )
            if not apostrofo:
                if aperti:
                    aperti.pop()
                else:
                    spaiate.append(i)
    for pos in sorted(set(aperti + spaiate), reverse=True):
        out = out[:pos] + out[pos + 1 :]
    return out.strip()


def _tronca_titolo(testo: str, limite: int) -> str:
    """Tronca a confine di parola, ellipsi compresa, entro `limite`."""
    if len(testo) <= limite:
        return testo
    tagliato = testo[: limite - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–—")
    return (tagliato or testo[: limite - 1].rstrip()) + "…"


# Parole funzione che non chiudono mai un titolo: "la casa per la" e
# "...dei ruoli nel" sono troncamenti del parlato, non titoli.
_PAROLE_NON_FINALI = frozenset(
    {
        "il", "lo", "la", "i", "gli", "le", "l'",
        "un", "uno", "una", "un'",
        "di", "a", "da", "in", "con", "su", "per", "tra", "fra",
        "del", "dello", "della", "dei", "degli", "delle",
        "al", "allo", "alla", "ai", "agli", "alle",
        "dal", "dallo", "dalla", "dai", "dagli", "dalle",
        "nel", "nello", "nella", "nei", "negli", "nelle",
        "sul", "sullo", "sulla", "sui", "sugli", "sulle",
        "col", "coi", "e", "ed", "o", "od", "ma", "che",
        "non", "come", "anche", "piu", "più",
    }
)


def _rifinisci_titolo(titolo: str) -> str:
    """Toglie la coda tronca da un titolo di capitolo ("...per la", "...nel")."""
    titolo = str(titolo or "").strip()
    if not titolo:
        return ""
    parole = titolo.split()
    # Si toglie una parola alla volta, ma mai scendendo sotto le due:
    # "La differenza per la" diventa "La differenza" (togliere solo "la"
    # lascerebbe appeso il "per").
    while len(parole) > 2 and parole[-1].lower().strip(".,;:!?…") in _PAROLE_NON_FINALI:
        parole.pop()
    titolo = " ".join(parole).strip(" ,;:-–—")
    # L'ASR scrive spesso in minuscolo l'inizio di una frase: in un
    # elenco di capitoli "e arriviamo cosi ad affrontare..." sembra un errore.
    if titolo[:1].islower():
        titolo = titolo[:1].upper() + titolo[1:]
    return titolo


def _qualita_titolo(riga: str) -> float:
    """Quanto una riga dell'OCR sembra testo vero, da 0 a 1.

    L'OCR di una slide infografica restituisce anche le righe del grafico
    (``+ ———-__ 87% 7 >90%``). Il rapporto fra lettere e simboli le distingue,
    e un gruppo di tre o piu' trattini e' quasi sempre un asse o una tabella.
    """
    visibili = [c for c in riga if not c.isspace()]
    if not visibili:
        return 0.0
    lettere = sum(c.isalpha() for c in visibili)
    cifre = sum(c.isdigit() for c in visibili)
    punteggio = (lettere + 0.6 * cifre) / len(visibili)
    if re.search(r"[^\w\s]{3,}", riga):
        punteggio *= 0.5
    parole = [p.strip(" .,:;!?()[]{}\"'") for p in riga.split() if p.strip(" .,:;!?()[]{}\"'")]
    if parole:
        isolate = sum(len(p) == 1 for p in parole) / len(parole)
        punteggio *= 1.0 - 0.6 * isolate
        # Tuoni di lettere maiuscole ("IEEARSI DIRLA", "SFFSITE") e frammenti
        # tutti maiuscoli di 2-4 lettere ("ST", "INTE", "RRAR") non sono
        # titoli: sono OCR che ha letto male un carattere decorativo.
        # Un titolo SCRITTO tutto in maiuscolo (NASA, FAQ, BISOGNI PRIMARI)
        # e' legittimo: si penalizzano solo i tuoni maiuscoli MISTI a testo
        # minuscolo, tipici dell'OCR che ha letto male una slide decorativa.
        # Un acronimo plausibile come titolo unico non e' rumore. Le righe
        # interamente maiuscole ma non acronimi (IEEARSI DIRLA, SFFSITE)
        # restano penalizzate come prima del batch 24.
        tutte_maiuscole = all(p.isupper() for p in parole if any(c.isalpha() for c in p))
        # Un acronimo plausibile (SQL, PDF, API, NASA) e' un titolo legittimo
        # anche in mezzo a parole minuscole ("SQL database"): l'esenzione del
        # batch 26 copriva solo i titoli di UNA parola, quindi quei titoli
        # tecnici venivano scartati come tuoni OCR. Lo si esclude da ENTRAMBE
        # le penalita', non solo da quella delle maiuscole.
        acronimi = {
            p
            for p in parole
            if p.lower() in _ACRONIMI_NOTI
            or (len(p) >= 3 and _acronimo_plausibile(p))
        }
        if not tutte_maiuscole:
            maiuscole = sum(
                1
                for p in parole
                if p not in acronimi and len(p) >= 2 and p.isalpha() and p.isupper() and p != "IO"
            )
            punteggio *= 1.0 - 0.7 * (maiuscole / len(parole))
        # Tre consonanti consecutive in una parola italiana sono quasi sempre
        # un errore di lettura (inggtanno, cunosita' e' piu' sottile ma almeno
        # le sequenze rumorose vengono penalizzate).
        rumorose = sum(1 for p in parole if p not in acronimi and _sequenza_rumorosa(p))
        punteggio *= 1.0 - 0.45 * (rumorose / len(parole))
    return max(0.0, min(1.0, punteggio))


# Intestazioni ricorrenti nelle slide: quello che segue e' il CONTENUTO, non
# piu' il titolo. Tagliarle evita capitoli tipo "L'Esito" o "Il Caso".
_SEZIONI_TITOLO = re.compile(
    r"\b(?:il|la|lo|l['’]\s*|gli|le)\s*(?:fatto|problema|caso|esito|soluzione|"
    r"antecedente|lettura|contesto|correzione|diagnosi|errore|ribaltamento|"
    r"mito|origine|regola|principio|impatto|conseguenza|checklist|indizi|"
    r"domanda|sintesi|focus)\b",
    re.IGNORECASE,
)
_ARTICOLI_TITOLO = frozenset({"i", "il", "la", "lo", "gli", "le", "un", "uno", "l'", "l’"})
_RUMORE_IN_TESTA = frozenset({"è", "e", "o", "ah", "ok", "ora", "men", "ecco"})
# Parole che aprono una nuova sezione anche senza punteggiatura: una
# maiuscola qualsiasi (p.es. "Alcol" in "dell’Alcol") NON e' un confine.
_NUOVA_SEZIONE = frozenset(
    {"il", "lo", "la", "i", "le", "gli", "un", "dominio", "assenza", "checklist", "nota", "esempio"}
)
_ETICHETTE_GENERICHE = frozenset(
    {"il caso", "l'esito", "il fatto", "il problema", "la soluzione", "l'antecedente", "la lettura"}
)

# "Capitolo 1:", "Introduzione:", "Parte II:" sono etichette di struttura,
# non titoli: il titolo vero viene dopo i due punti ("Capitolo 1: Il
# privilegio di conoscere il futuro"). Senza questo taglio i capitoli si
# chiamavano "Capitolo 5", che al lettore non dice niente.
_MARCATORE_SEZIONE = re.compile(
    r"\b(?:capitolo|cap\.|parte|sezione|paragrafo|lezione|introduzione|"
    r"prefazione|premessa|conclusioni?|epilogo|prologo)\b"
    r"\s*(?:(?:[ivxlcdm]+|\d{1,3})\s*)?[:–—-]\s*",
    re.IGNORECASE,
)


def _titolo_da_testo(testo: str, numero: int) -> str:
    """Titolo preso dall'INIZIO del testo OCR, non dalla riga "migliore".

    L'OCR delle slide infografiche restituisce una riga unica con titolo,
    sottotitoli e corpo; scegliere il frammento con piu' lettere prendeva il
    corpo ("fatti. Il Problema", "muss. e ion.", "attiva di chi li indossa").
    Il titolo e' invece all'inizio: si ripulisce la testa e si taglia alla
    prima intestazione di sezione o cambio di frase.
    """
    # Il titolo e' all'INIZIO del testo OCR. Se pero' la prima riga e' un
    # asse/grafico, si provano anche le righe seguenti (ordinate per qualita').
    righe = [r.strip() for r in str(testo or "").splitlines() if r.strip()]
    if not righe:
        righe = [""]
    if len(righe) == 1:
        # Le colonne separate da "|" fanno parte della stessa frase ("Lo Stato
        # che non prende | sul serio il rischio"): si riuniscono, non si scelgono.
        righe = [re.sub(r"\s*\|\s*", " ", righe[0])]
    candidati = [righe[0], *sorted(righe[1:], key=_qualita_titolo, reverse=True)]
    for frammento in candidati:
        # Una riga fatta di assi/grafici ("+ ———-__ 87% 7") non e' un titolo
        # anche se contiene una parola vera: si passa alla riga seguente.
        if _qualita_titolo(frammento) < 0.4:
            continue
        titolo = _titolo_da_frammento(frammento, numero)
        if not titolo.startswith("Slide "):
            return titolo
    return f"Slide {numero}"


def _taglia_marcatore_sezione(raw: str) -> str | None:
    """Parte del testo dopo l'etichetta di struttura, se c'e' un titolo.

    Restituisce None quando il testo non comincia con un'etichetta, un
    frammento quando l'etichetta e' sola e il titolo sta nella riga
    successiva (chi chiama passa alla riga dopo). Davanti all'etichetta ci
    deve essere solo rumore ("16 ", "LL ", "Lo "): con del testo vero e' prosa,
    non un'intestazione, e non si tocca niente.
    """
    match = _MARCATORE_SEZIONE.search(raw[:32])
    if not match:
        return None
    # Davanti all'etichetta c'e' solo rumore ("16 ", "LL ", "Lo "),
    # non il titolo: se invece li' c'e' testo vero e' prosa, non una
    # intestazione, e non si tocca niente.
    rumore = all(
        parola.isdigit() or len(parola) <= 3 for parola in raw[: match.start()].split()
    )
    if not rumore:
        return None
    return raw[match.end() :].strip(_BORDO_PAROLA)


def _titolo_da_frammento(frammento: str, numero: int) -> str:
    raw = " ".join(frammento.split())
    resto = _taglia_marcatore_sezione(raw)
    if resto is not None:
        if len(resto) < 4:
            # Solo l'etichetta ("Capitolo 1:"): il titolo e' la riga dopo.
            return f"Slide {numero}"
        raw = resto
    # Il numero in testa e' quello di pagina SOLO se coincide con la slide:
    # "1984 George Orwell" e' un titolo che comincia con un anno, non "slide 15".
    prefix = re.match(r"^\s*(\d+)[.)]?\s+", raw)
    # Un anno (1984, 1948) e' >999 e non e' mai un numero di pagina: le slide
    # numerate stampano 1..N, anche quando l'indice della sequenza e' diverso
    # (--skip-slides). Quindi si confronta con una soglia, non con l'indice.
    if prefix:
        n_prefix = int(prefix.group(1))
        # Numero di pagina (anche >999 se e' la slide stessa), ma non un anno:
        # "1984 George Orwell" resta intero.
        if n_prefix == numero or n_prefix < 1000:
            raw = raw[prefix.end():]
    if " = " in raw[:40]:
        raw = raw.split(" = ", 1)[1]  # "muss. e ion. = Il titolo"
    parole_maiuscole = raw.split()
    tutto_maiuscolo = bool(parole_maiuscole) and all(
        p.isalpha() and p.isupper() for p in parole_maiuscole
    )
    if tutto_maiuscolo:
        if len(parole_maiuscole) == 1:
            parola = parole_maiuscole[0].lower()
            if parola in _ACRONIMI_NOTI:
                return raw
            if parola in _RUMORI_NOTI or _sequenza_rumorosa(parola):
                return f"Slide {numero}"
            if len(parola) >= 3:
                return raw
        elif not any(_sequenza_rumorosa(p.lower()) for p in parole_maiuscole):
            return raw
        else:
            return f"Slide {numero}"

    tagli: list[int] = []
    # Il prefisso numerico ("15 ") e' gia' stato rimosso sopra: partire da 8
    # saltava i primi caratteri del titolo vero ("Il Mito: la vendetta" non
    # veniva mai tagliato al ": ").
    sezione = _SEZIONI_TITOLO.search(raw)
    # Solo l'INTESTAZIONE di sezione ("L'Esito: ...") e' un confine: la
    # stessa parola in mezzo a una frase ("ha stabilito l'esito del ricorso")
    # fa parte del titolo e non va tagliata.
    # L'intestazione e' un confine solo se e' seguita da ":" o "(" (o e' a
    # inizio riga): "ha stabilito l'esito del ricorso" e' normale prosa.
    if (
        sezione
        and sezione.start() > 0
        and raw[sezione.end():].lstrip()[:1] in (":", "(")
    ):
        tagli.append(sezione.start())
    for separatore in (". ", ": ", "? ", "! ", " — ", " – ", " - ", "; "):
        pos = raw.find(separatore)
        # Il punto di "slide 2." non chiude la frase: e' il numero annunciato.
        while (
            pos != -1
            and separatore == ". "
            and pos > 0
            and (
                raw[pos - 1].isdigit()
                # "Art. 4" e' un titolo, non una frase chiusa dall'abbreviazione.
                or (pos <= 5 and raw[:pos].strip().isalpha())
            )
        ):
            pos = raw.find(separatore, pos + 2)
        if pos != -1:
            tagli.append(pos + (1 if separatore[0] in ".?!" else 0))
    # Solo una parola che apre una sezione ("Lo stupro...") e' un confine;
    # un nome proprio ("dell’Alcol") non lo e'.
    for m in re.finditer(r"\s+([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{1,})", raw):
        if m.start() >= 7 and m.group(1).lower() in _NUOVA_SEZIONE:
            tagli.append(m.start())
            break
    # Un trattino lungo o un underscore ripetuto e' una riga divisoria del
    # grafico, non testo: li' finisce il titolo.
    divisore = re.search(r"[—–_]{2,}", raw)
    if divisore:
        tagli.append(divisore.start())

    if tagli:
        raw = raw[: min(tagli)]

    parole = raw.split()
    #Una sequenza tutta maiuscola in testa ("SPRING BOOT") e' un titolo
    # tecnico, non rumore: si scarta solo se davanti a testo minuscolo.
    ha_minuscole_dopo = any(any(c.islower() for c in p) for p in parole[1:])
    while parole:
        originale = parole[0]
        pulita = originale.lower().strip(".,;:!?\"'“”‘’")
        # Un numero in testa e' testo (l'anno di "1984 George Orwell"): solo
        # il numero di pagina uguale a `numero` e' stato tolto sopra.
        if (
            not any(c.isalpha() for c in pulita)
            # `isdigit()` e' true anche per '²', che `int()` non accetta:
            # `isdecimal()` e' il test affidabile prima della conversione.
            and not (pulita.isdecimal() and 1000 <= int(pulita) <= 2100)
        ) or pulita in _RUMORE_IN_TESTA:
            parole.pop(0)
            continue
        if pulita in _ARTICOLI_TITOLO:
            break
        if (
            ha_minuscole_dopo
            and originale.isalpha()
            and originale.isupper()
            and len(originale) >= 2
            # La whitelist da sola butta via acronimi legittimi non ancora
            # elencati ("DNA culturale"): la stessa regola di plausibilita'
            # usata per il punteggio decide se e' un titolo o rumore OCR.
            # I frammenti di due lettere ("LI", "TA") restano rumore: solo i
            # acronimi noti di due lettere (AI, CD, TV) sono ammessi.
            and not (
                pulita in _ACRONIMI_NOTI
                or (len(originale) >= 3 and _acronimo_plausibile(originale))
            )
        ):
            parole.pop(0)
            continue
        break
    out = " ".join(parole).strip(" .:;,-–—|\"'“”‘’")
    out = re.sub(r"\s+([,.;:'’])", r"\1", out)
    out = _pulisci_virgolette(out)
    if len(out) < 4 or sum(c.isalpha() for c in out) < 4:
        return f"Slide {numero}"
    if _qualita_titolo(out) < QUALITA_MINIMA_TITOLO:
        return f"Slide {numero}"
    return _tronca_titolo(out, MAX_CARATTERI_CAPITOLO)


def _titolo_capitolo(testo: str, numero: int) -> str:
    """Titolo breve e leggibile per un capitolo.

    Il testo arriva dall'OCR, che su una slide decorativa restituisce anche
    simboli, lettere isolate e frammenti: un capitolo tipo "LI illusione del
    Risotto - Menù degustazione stellare. -…" e' peggio di "Slide 1". Qui si
    tiene la prima frase, si tolgono le briciole ai due estremi e, se non
    resta testo vero, si ripiega sul numero della slide.
    """
    return _titolo_da_testo(testo, numero)


def _titolo_unito(titoli: Sequence[str]) -> str:
    """Titoli di capitoli fusi in uno, entro il limite di YouTube."""
    titolo = _pulisci_virgolette(" / ".join(t for t in titoli if t))
    if len(titolo) <= MAX_CARATTERI_CAPITOLO:
        return titolo
    troncato = _tronca_titolo(titolo.rstrip(" /"), MAX_CARATTERI_CAPITOLO)
    if troncato.endswith("…"):
        troncato = troncato[:-1].rstrip(" /") + "…"
    return _pulisci_virgolette(troncato)


def _acronimo_plausibile(testo: str) -> bool:
    """Vero per un acronimo breve (NASA, PDF, CSS), falso per rumore OCR."""
    if not (testo.isalpha() and testo.isupper() and 2 <= len(testo) <= 5):
        return False
    basso = testo.lower()
    if basso in _RUMORI_NOTI:
        return False
    if basso in _ACRONIMI_NOTI:
        return True
    if _sequenza_rumorosa(basso):
        return False
    if len(basso) <= 3 and not any(c in "aeiou" for c in basso):
        return False
    # «CSS» ha la doppia S legittima; «RRAR» no (ed e' gia' scartato sopra).
    return not (len(basso) > 3 and re.search(r"([bcdfghjklmnpqrstvwxyz])\1", basso))


def _simili(a: str, b: str) -> bool:
    """Vero se a e b sono DIVERSE ma quasi uguali (typo OCR).

    Le parole identiche NON contano: il relatore che ripete il titolo
    ufficiale e' la regola, non un errore dell'OCR.
    """
    if a == b:
        return False
    return _a_una_lettera(a, b) or difflib.SequenceMatcher(None, a, b).ratio() >= 0.72


def _a_una_lettera(a: str, b: str) -> bool:
    """Vero se due parole differiscono di una sola lettera (OCR typo)."""
    a, b = a.strip(" .,;:'\""), b.strip(" .,;:'\"")
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    corta, lunga = (a, b) if len(a) < len(b) else (b, a)
    i = j = 0
    mentre = 0
    while i < len(corta) and j < len(lunga):
        if corta[i] == lunga[j]:
            i += 1
        else:
            mentre += 1
            if mentre > 1:
                return False
        j += 1
    return True




def _senza_riempitive_iniziali(parole: list[str]) -> list[str]:
    """Toglie le riempitive d'apertura: «Eh, l'Unione Europea...» e' parlato."""
    resto = list(parole)
    while resto:
        prima = resto[0].lower().strip(" .,;:!?\"'“”‘’")
        if prima not in _RIEMPITIVE_PARLATO:
            break
        resto.pop(0)
    return resto


def _frase_completa_dal_parlato(
    words: Sequence[Mapping[str, Any]],
    inizio: float,
    fine: float,
    limite: int = MAX_CARATTERI_CAPITOLO,
) -> str:
    """Prima frase INTERA detta nel capitolo, gia' pronta come titolo.

    Un capitolo che si apre a meta' frase ("... proposito di rischi
    tecnici") non si riassume tagliando le prime parole: resta un
    frammento. Si cerca la prima frase che si apre e si chiude DENTRO il
    capitolo e la si prende solo se sta nel limite: meglio un titolo in
    meno che uno monco.
    """
    parole = prepara_parole(words)
    # L'ASR capitalizza? Se parla tutto minuscolo, un inizio in minuscolo
    # non dice niente sulla frase: li' il minuscolo si accetta.
    maiuscole = any(str(w.get("word", ""))[:1].isupper() for w in parole)
    # Con le maiuscole, una parola in minuscolo apre una frase nuova solo a
    # inizio trascrizione o subito dopo un punto. Altrove e' la coda della
    # frase precedente: era il frammento che finiva nel titolo ("set per
    # garantire che nessuno varchi questa linea rossa").
    nuovo_inizio = True
    for w in parole:
        if _inizio_parola(w) >= inizio:
            break
        nuovo_inizio = bool(re.search(r"[.!?][\"'»]?$", str(w.get("word", ""))))
    corrente: list[str] = []
    for w in parole:
        t = _inizio_parola(w)
        if t < inizio:
            continue
        oltre = t >= fine
        if oltre and not corrente:
            # Entro il confine non si e' aperta nessuna frase: non c'e'
            # nulla da completare.
            break
        parola = str(w.get("word", ""))
        nucleo = parola.lower().strip(_BORDO_PAROLA)
        if oltre and (nucleo == "slide" or nucleo in _VERBI_ANNUNCIO):
            # "Passiamo alla slide 3": l'annuncio apre il capitolo dopo e
            # non allunga questa frase. Il raccolto finisce qui, intero.
            break
        inizio_frase = parola[:1].isupper() or parola[:1].isdigit()
        if not corrente and not inizio_frase and maiuscole and not nuovo_inizio:
            # Coda della frase precedente, non l'inizio di una nuova.
            continue
        # La parola entra solo se la frase resta entro il limite.
        prova = [*corrente, parola]
        if len(" ".join(prova)) > limite:
            return ""
        corrente = prova
        # Vale come fine anche la virgola: "...alla prospettiva di genere,"
        # e' una proposizione intera, non un troncamento a meta' parola.
        if not re.search(r"[.!?,;:][\"'”»]?$", parola):
            continue
        testo = _titolo_capitolo(" ".join(_senza_riempitive_iniziali(corrente)), 1)
        if len(testo.split()) >= 3 and len(testo) <= limite:
            return testo
        corrente = []
    # Nessun punto fermo entro il capitolo: si e' continuato a leggere oltre
    # il confine proprio per NON troncare la frase. Si arriva qui solo se la
    # frase e' finita davvero (annuncio della slide dopo, oppure fine
    # trascrizione): il caso "parlato che riprende" esce prima per limite.
    testo = _titolo_capitolo(" ".join(_senza_riempitive_iniziali(corrente)), 1)
    if len(testo.split()) >= 3 and len(testo) <= limite:
        return testo
    return ""


def _fine_parlato_capitolo(
    words: Sequence[Mapping[str, Any]], inizio: float, fine: float
) -> float:
    """Dove finisce il parlato di QUESTO capitolo.

    Un annuncio «slide N» pronunciato dentro il capitolo apre il capitolo
    successivo: il testo precedente non deve rubargli il titolo.
    """
    for w in words:
        try:
            t = float(w.get("start", -1.0))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(t) and inizio <= t < fine and str(w.get("word", "")).lower().strip(".,") == "slide":
            # «Passiamo alla slide 2»: non lasciare nel capitolo precedente
            # le parole che aprono l'annuncio successivo.
            indice = next(
                (i for i, y in enumerate(words) if y is w), None
            )
            if indice is not None:
                for precedente in reversed(words[max(0, indice - 3):indice]):
                    if str(precedente.get("word", "")).lower().strip(".,") not in _VERBI_ANNUNCIO:
                        break
                    try:
                        tp = float(precedente.get("start", -1.0))
                    except (TypeError, ValueError, OverflowError):
                        break
                    if math.isfinite(tp) and tp >= t - 3.0:
                        t = tp
            return t
    return fine


def _titolo_da_annuncio(
    words: Sequence[Mapping[str, Any]], inizio: float, fine: float, numero: int
) -> str:
    """Titolo letto dal relatore subito dopo «passiamo alla slide N».

    Su una slide decorativa l'OCR non da' un titolo utilizzabile: la fonte
    indipendente e' cio' che il relatore dice aprendo il capitolo. Si prende
    la prima frase dopo il numero, non tutto il parlato della slide.

    La frase si tiene INTERA, verbo compreso: "Entriamo nel dettaglio di
    questa separazione" apre il capitolo, "nel dettaglio di questa
    separazione" ne e' solo la coda e non dice che cosa si sta guardando.
    """
    sequenza: list[str] = []
    # L'annuncio non passa dal dedup a blocchi: il relatore che apre il
    # capitolo dice il titolo UNA volta, e togliere una parola ripetuta
    # dentro l'annuncio accorciava il titolo invece di ripulirlo (il caso
    # del titolo lungo da troncare con l'ellissi).
    for w in _unisci_apostrofi(words):
        try:
            t = float(w.get("start", -1.0))
        except (TypeError, ValueError, OverflowError):
            continue
        # L'annuncio e' pronunciato poco PRIMA del confine. Non si cerca in
        # tutto il capitolo, altrimenti si ruba l'annuncio della slide successiva.
        if math.isfinite(t) and inizio - 3.0 <= t < fine:
            sequenza.append(str(w.get("word", "")))
    for i, parola in enumerate(sequenza):
        if parola.lower().strip(".,") != "slide":
            continue
        j = i + 1
        if j < len(sequenza) and re.fullmatch(r"\d+[.)]?", sequenza[j].strip()):
            # Un annuncio di ALTRA slide non e' il titolo di questo capitolo.
            if int(re.sub(r"\D", "", sequenza[j])) != numero:
                continue
            j += 1
        dette: list[str] = []
        for parte in sequenza[j:]:
            # La virgola non chiude l'annuncio ("Nel caso nostro, vediamo
            # che..."): chiude solo una frase che doveva finire.
            termine = bool(re.search(r"[.!?]", parte)) or parte.rstrip().endswith(
                ","
            )
            dette.append(parte.rstrip(",.;"))
            if termine and len(" ".join(dette).split()) >= 3:
                break
            if len(" ".join(dette).split()) >= 14:
                break
        testo = re.sub(r"\s+([,.;:'’])", r"\1", " ".join(dette))
        parole = testo.split()
        # Un numero pronunciato da solo davanti all'annuncio ("6 facciamo il
        # salto...") e' un residuo del conteggio, non il titolo: si scarta.
        while parole and re.fullmatch(r"\d+[.)]?", parole[0].strip()):
            parole.pop(0)
        out = " ".join(parole).strip(" .,;:!?\"'")
        # Su un confine e' il relatore a decidere che cosa apre il capitolo:
        # non si applica il filtro di qualita', che boccia le frasi normali in
        # favore di quelle scribacchiate. Resta il controllo sul rumore.
        if _leggibile(out):
            return _pulisci_virgolette(
                _tronca_titolo(out, MAX_CARATTERI_CAPITOLO)
            )
    return ""


def _prima_parola_contenuto(titolo: str) -> str:
    """Prima parola che non sia un articolo o una briciola, in minuscolo."""
    for parola in titolo.split():
        pulita = parola.lower().strip(" .,;:'\"“”‘’")
        if len(pulita) >= 3 and pulita not in _ARTICOLI_TITOLO:
            return pulita
    return ""




_VERBI_ANNUNCIO = frozenset(
    {
        "passiamo", "affrontiamo", "analizziamo", "arriviamo", "vediamo",
        "entriamo", "parliamo", "esaminiamo", "guardiamo", "tocchiamo",
        "ora", "bene", "ecco", "e", "è", "alla", "al", "alle", "a",
    }
)


_BORDO_PAROLA = " \t.,;:!?\"«»“”…()[]{}()–—-/*"


def _parola_nucleo(token: str) -> str:
    """Il token senza punteggiatura ai bordi: e' quello che si classifica."""
    return token.strip(_BORDO_PAROLA)


def _titolo_rumoroso(testo: str, *, controlla_ripetizioni: bool = True) -> bool:
    """Vero se il testo e' OCR inventata, non una frase che si puo' mostrare.

    Il vecchio controllo di qualita' guardava soprattutto la proporzione di
    lettere: «Lesa a SEI LIO YES IL Ri sile n nf» e' fatto di lettere, quindi
    passava, ma non e' un titolo. Qui si contano i segnali che l'OCR ha letto
    male una slide decorativa: simboli, maiuscole corte in mezzo alla frase,
    parole a caso in maiuscolo/minuscolo, lettere isolate e battiture ripetute.

    Il token si guarda RIPULITO dai bordi: «Sentenza», Jeans», L'Antecedente e
    «Art.» sono testo vero con la punteggiatura attaccata. Contarli come rumore
    faceva sembrare OCR inventata QUALSIASI slide con un titolo fra virgolette,
    e il capitolo finiva per essere la narrazione, lunga e troncata con
    l'ellissi: era esattamente il difetto del .capitoli.txt.
    """
    pulito = re.sub(r"\b(?:fm\s+)?gemini\s+notebook\b", " ", str(testo or ""), flags=re.I)
    # Le percentuali ("il Fisiologico 10%", "87% dei casi") sono contenuto, non
    # simboli: il "%" attaccato a una cifra non e' OCR inventata.
    pulito = re.sub(r"(\d)\s*%", r"\1 percento", pulito)
    # Le colonne spezzate dal "|" non sono token, e ogni pezzo si classifica
    # senza virgolette ne' punto ai bordi.
    # L'apostrofo NON e' bordo: toglierlo trasformerebbe L'80 in 80 e la
    # regola sulle cifre attaccate lo dichiarerebbe simbolo della slide.
    grezzi = [_parola_nucleo(p).strip("'’") for p in re.split(r"[\s|/]+", pulito)]
    parole = [p for p in grezzi if p]
    if not parole:
        return True
    strani = 0
    buoni = 0
    maiuscole_corte = 0
    ripetute = 0
    inverosimili = 0
    lettere_sole = 0
    precedente = ""
    for i, p in enumerate(parole):
        # Senza apostrofi: «L'Antecedente» e «l'IA» sono UNA parola sola.
        nucleo = p.replace("'", "").replace("’", "")
        basso = nucleo.lower()
        strano = bool(_SIMBOLI_RUMORE.search(p))
        if re.search(r"[bcdfghjklmnpqrstvwxyz]{4,}", basso):
            # "inggtanno", "srvr": quattro consonanti di fila non sono
                inverosimili += 1
        if strano and re.fullmatch(r"[a-z]?'\d+", basso):
            # «L'80», «l'80%»: l'apostrofo davanti a una cifra non e' virgoletta.
            strano = False
        if re.match(r"x[bcdfghjklmnpqrstvwxyz]", basso):
            # «xcepiro»: due lettere lette al posto di una. In italiano
            # nessuna parola comincia con la x seguita da consonante,
            # mentre «Xenofobia» (x + vocale) resta leggibile.
            inverosimili += 1
        if nucleo.isalpha() and nucleo.isupper():
            if len(nucleo) > 5:
                # Un titolo SCRITTO tutto maiuscolo e' legittimo.
                strano = _sequenza_rumorosa(basso)
            elif i > 0 and basso not in _ACRONIMI_NOTI and not _acronimo_plausibile(p):
                strano = True
            if nucleo.isalpha() and 2 <= len(nucleo) <= 4 and i > 0:
                maiuscole_corte += 1
        elif len(nucleo) == 1 and nucleo.isalpha():
            sola = nucleo.isupper() and basso not in {"e", "a", "o", "i", "l"}
            strano = i > 0 and sola
            if i > 0 and sola:
                lettere_sole += 1
        elif nucleo[:1].islower() and any(c.isupper() for c in nucleo[1:]):
            strano = True  # «vETÀ»
        elif nucleo.isalpha() and _sequenza_rumorosa(basso) and basso not in _ACRONIMI_NOTI:
            strano = True
        if p == precedente:
            ripetute += 1
        precedente = p
        if strano:
            strani += 1
        elif (nucleo.isalpha() and len(nucleo) >= 2) or nucleo.isdecimal():
            # Un numero (l'anno di "1984", il "4" di "Art. 4") e' contenuto.
            buoni += 1
    # Una lettera MAIUSCOLA isolata ("Integrità B Sicurezza") e' un simbolo
    # della slide letto come carattere: e' il segnale piu' forte, ma da solo
    # non decide. Un testo corto con una cifra ("L'80 dei casi") non ha
    # abbastanza parole perche' gli altri conteggi scattino.
    if (
        (controlla_ripetizioni and ripetute >= 2)
        or strani >= 2
        or maiuscole_corte >= 3
        or lettere_sole >= 1
        or inverosimili >= 1
    ):
        return True
    return buoni / len(parole) < 0.6


# Il titolo della slide dice SOLO l'argomento. Perche' un capitolo sia
# riassuntivo serve l'elemento che lo contraddistingue: il caso esaminato,
# la sentenza, l'istituzione. L'OCR lo mette sempre nel corpo della pagina.
# (schema, prefisso, minuscolo): i nomi di caso conservano le maiuscole,
# le frasi generiche no ("commissione Parlamentare" non si scrive).
_MOTIVI_RIASSUNTO: tuple[tuple[re.Pattern[str], str, bool], ...] = (
    (re.compile(r"\b(Dallo stereotipo alla competenza)\b", re.I), "", True),
    (re.compile(r"\bIl Caso\s*\(([^)]{3,50})\)", re.I), "caso", False),
    (re.compile(r"\bIl Caso:\s*([A-ZÀ-ÖØ-Þ][^.;]{3,100})", re.I), "", False),
    (re.compile(r"Fatto\s*\(([^)]{3,60})\)", re.I), "", False),
    (re.compile(r"\b(Sentenza dei Jeans|Commissione Parlamentare|"
                r"Lettura Criminologica)\b", re.I), "", True),
    (re.compile(r"\bIl Contesto:\s*([A-ZÀ-ÖØ-Þ][^.;]{3,100})", re.I), "", True),
)


_PAROLE_FUNZIONALI = frozenset(
    {
        "di", "a", "da", "in", "con", "su", "per", "tra", "fra", "nel", "nei",
        "nella", "nelle", "del", "della", "delle", "dei", "al", "alla", "alle",
        "ai", "il", "lo", "la", "i", "le", "un", "una", "che", "e", "ma", "o",
    }
)


_BUDGET_SINTESI = 45


def _taglia_sintesi(valore: str) -> str:
    """Sintesi corta che finisce su un concetto, non su una preposizione.

    Il taglio di clausola vale SOLO entro il budget: "Rossi e Bianchi" e'
    un nome composto e resta intero, mentre un valore lungo si ferma
    all'ULTIMO separatore prima del taglio, non al primo in assoluto.
    """
    if len(valore) > _BUDGET_SINTESI:
        limite = valore[:_BUDGET_SINTESI]
        tagli = [limite.rfind(sep) for sep in (",", " — ", " – ", ";", " che ", " e ", " ma ")]
        tagli = [t for t in tagli if t > 0]
        valore = limite[: max(tagli)] if tagli else limite.rsplit(" ", 1)[0]
    parole = valore.split()
    while parole:
        grezza = parole[-1].lower()
        ultima = grezza.strip(" .,;:()\"'“”‘’")
        if (
            ultima in _PAROLE_FUNZIONALI
            or re.fullmatch(r"(?:l|d|un)['’]", grezza.strip(" .,;:()\"“”"))
        ):
            parole.pop()
            continue
        break
    return " ".join(parole).strip(" .,;:()\"'“”‘’")


def _sintesi_da_slide(testo: str, titolo: str) -> str:
    """Un frammento corto che dice COSA parla davvero quel capitolo."""
    raw = " ".join(str(testo or "").split())
    if not raw:
        return ""
    def parole_utili(testo: str) -> set[str]:
        parti = re.split(r"[\s'’“”‘’/]+", testo.lower())
        return {
            p.strip(" .,;:!?\"")
            for p in parti
            if len(p.strip(" .,;:!?\"")) >= 5 and p.strip(" .,;:!?\"") not in STOPWORDS_ITA
        }

    parole_titolo = parole_utili(titolo)
    for schema, prefisso, minuscolo in _MOTIVI_RIASSUNTO:
        trovato = schema.search(raw)
        if not trovato:
            continue
        valore = (trovato.group(1) if trovato.lastindex else trovato.group(0)).strip(" .,;:()\"'“”‘’")
        # La prima frase/comma chiude il motivo: "Madre denuncia violenze —
        # sessuali del padre..." non serve tutto.
        valore = re.split(r"\s+[—–]|,", valore)[0].strip(" .,;:()\"'“”‘’")
        valore = " ".join(valore.split())
        valore = _taglia_sintesi(valore)
        valore = _pulisci_virgolette(valore)
        # Un frammento che e' ancora OCR inventata non riassume niente:
        # meglio nessuna sintesi che una sintesi illeggibile nel capitolo.
        if _titolo_rumoroso(valore):
            continue
        if len(valore) < 4:
            continue
        # Se il frammento e' per meta' il titolo ripetuto, non riassume nulla:
        # "il dna culturale del problema nazionale" dopo "Il DNA culturale
        # del problema" e' rumore, mentre "caso Rossi" aggiunge l'informazione.
        parole_valore = parole_utili(valore)
        if not parole_valore:
            continue
        ripetizione = len(parole_titolo & parole_valore) / len(parole_valore)
        if ripetizione > 0.5:
            continue
        nuove = [p for p in parole_valore if p not in parole_titolo]
        if not nuove:
            continue
        sintesi = f"{prefisso} {valore}" if prefisso else valore
        if len(sintesi) > 45:
            sintesi = sintesi[:45].rsplit(" ", 1)[0]
        if minuscolo:
            sintesi = sintesi.lower()
        return sintesi
    return ""


def _titolo_riassuntivo(titolo: str, testo_slide: str) -> str:
    """Titolo + sintesi del capitolo, entro il limite dei capitoli YouTube."""
    sintesi = _sintesi_da_slide(testo_slide, titolo)
    if not sintesi or re.search(r"\b" + re.escape(sintesi.lower()) + r"\b", titolo.lower()):
        return titolo
    spazio = MAX_CARATTERI_CAPITOLO - len(sintesi) - 2
    base = titolo
    if len(base) > spazio:
        troncato = base[:spazio]
        if " " in troncato:
            troncato = troncato.rsplit(" ", 1)[0]
        base = troncato.rstrip(" ,;:-–—")
    if len(base) < 4:
        return titolo
    return f"{base}: {sintesi}"


def build_capitoli(
    timeline: Mapping[int, float],
    slide_texts: Sequence[str],
    numeri_slide: Sequence[int] | None = None,
    words: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Capitoli in formato YouTube: ``0:00 Titolo``, in ordine.

    Il primo capitolo deve stare a 0:00 (lo pretende YouTube) e la timeline
    mette sempre la slide 1 a zero: se cosi' non fosse, il primo viene
    comunque ancorato a zero invece di produrre un file che il sito rifiuta.

    **Vincolo YouTube**: un capitolo dura almeno 10 secondi (e ne servono almeno
    3 perche' la lista compaia). Una slide che resta 8s NON diventerebbe un
    capitolo: verrebbe scartata insieme al suo titolo. I capitoli consecutivi
    piu' corti di ``MIN_SECONDI_CAPITOLO`` si fondono quindi in uno solo, che
    parte dal primo e tiene i titoli di tutti. L'ultimo capitolo non ha una
    fine nota (dipende dalla durata del video) e resta cosi' com'e'.

    ``numeri_slide`` serve quando la sequenza mostrata non e' 1..N (per esempio
    dopo ``--skip-slides``): le chiavi della timeline sono le POSIZIONI, quindi
    il fallback "Slide N" deve usare il numero vero della slide li' mostrata.
    """
    capitoli: list[tuple[float, str]] = []
    def _inizio_sicuro(valore: object) -> float:
        try:
            t = float(valore)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return t if math.isfinite(t) else 0.0

    def _numero_slide_sicuro(valore: object, ripiego: int) -> int:
        # `numeri_slide` arriva dai metadata di --skip-slides e puo' essere
        # scritto a mano ("n/d"): un int() grezzo faceva perdere SRT e capitoli
        # gia' calcolati, per una sola voce sporca.
        try:
            n = int(float(valore))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return ripiego
        return n if n > 0 else ripiego

    inizi = [_inizio_sicuro(timeline[s]) for s in sorted(timeline)]
    if inizi:
        inizi[0] = 0.0
    for pos, slide in enumerate(sorted(timeline)):
        inizio = inizi[pos]
        testo = slide_texts[slide - 1] if 0 <= slide - 1 < len(slide_texts) else ""
        numero = (
            _numero_slide_sicuro(numeri_slide[pos], slide)
            if numeri_slide is not None and pos < len(numeri_slide)
            else slide
        )
        titolo_ocr = _titolo_capitolo(testo, numero)
        titolo = titolo_ocr
        # Un titolo scritto male non e' "il titolo ufficiale della pagina":
        # e' l'OCR che ha letto un grafico. Il titolo si prende dal parlato, ma
        # la sintesi ("Il Caso: ...", "Sentenza ...") resta ancorata al testo
        # della slide: un'etichetta strutturata si legge bene anche quando il
        # resto della pagina e' illeggibile, e scartarla faceva perdere proprio
        # "caso Castaldo/Matei" e "sentenza dei jeans": restava il solo titolo
        # generico. I frammenti rumorosi li scarta _sintesi_da_slide.
        ocr_rumoroso = _titolo_rumoroso(testo) or _titolo_rumoroso(titolo_ocr)
        # Un titolo che comincia in minuscolo e' il resto di una riga
        # letta a meta': «proposito di rischio tecnici», «dalla
        # classificazione del rischio». Non riassume il capitolo, lo
        # apre con la coda di una frase.
        ocr_frammento = bool(
            titolo_ocr
            and not (titolo_ocr[:1].isupper() or titolo_ocr[:1].isdigit())
        )
        fonte_sintesi = testo
        if words is not None:
            # L'ultimo capitolo non ha una fine nota: si leggono le parole
            # fino a fine trascrizione, altrimenti rimarrebbe il titolo OCR
            # sbagliato proprio sull'ultima slide.
            fine = inizi[pos + 1] if pos + 1 < len(inizi) else float("inf")
            fine_parlato = _fine_parlato_capitolo(words, inizio, fine)
            annuncio = _titolo_da_annuncio(words, inizio, fine, numero)
            # Il titolo dal parlato e' una frase INTERA: le prime parole
            # dette ("proposito di rischi tecnici") sono un frammento e non
            # riassumono niente. Meglio nessun titolo che uno monco.
            parlato = _frase_completa_dal_parlato(words, inizio, fine_parlato)
            # La regola e' stretta: solo la PRIMA parola di contenuto puo'
            # provare un errore OCR. Se si confrontano tutte le parole, due
            # titoli corretti che condividono "problema" sembrano un typo e
            # il titolo ufficiale viene sostituito dalla narrazione.
            prima_ocr = _prima_parola_contenuto(titolo_ocr)
            coincide = any(
                _simili(prima_ocr, p)
                for p in (
                    _prima_parola_contenuto(parlato),
                    _prima_parola_contenuto(annuncio),
                )
                if p
            )
            # Solo una PAROLA DIVERSA MA QUASI UGUALE e' prova di errore OCR.
            # La condivisione di radici (o la ripetizione esatta del titolo
            # da parte del relatore) NON giustifica la sostituzione: e' il
            # caso normale, e faceva stravolgere titoli ufficiali.
            if (
                ocr_rumoroso
                or ocr_frammento
                or titolo_ocr.startswith("Slide ")
                or coincide
            ):
                # L'annuncio e' la frase piu' pulita e contiene gia' la
                # parola corretta dall'OCR: meglio di un'intera frase di
                # narrazione.
                if _leggibile(annuncio):
                    titolo = annuncio
                elif _leggibile(parlato):
                    titolo = parlato
                elif ocr_rumoroso or ocr_frammento or titolo_ocr.startswith(
                    "Slide "
                ):
                    # La slide non offre un titolo: non se ne inventa uno.
                    titolo = ""
        # Basta che il testo sia leggibile: si scarta solo l'etichetta
        # generica ("Slide N") e il rumore OCR. Un titolo corto ma vero
        # ("Uno", "Altro") resta.
        # Il titolo scritto nella pagina e' gia' un sunto: si scarta solo
        # l'etichetta generica ("Slide N") e il rumore OCR. Non si
        # inventa niente quando nessuna fonte e' leggibile.
        if _leggibile(titolo):
            # Il titolo deve RIASSUMERE il capitolo: la slide dice
            # l'argomento, il corpo della pagina dice il caso/la sentenza
            # che lo contraddistingue.
            titolo = _titolo_riassuntivo(titolo, fonte_sintesi)
            titolo = _rifinisci_titolo(titolo)
        else:
            # Nessuna fonte leggibile: il titolo non si inventa. Il
            # capitolo resta vuoto e la fusione lo assorbe nel successivo.
            titolo = ""
        capitoli.append((inizio, titolo))

    # Un capitolo senza un titolo leggibile non si inventa: si fonde con il
    # successivo, e il gruppo tiene l'inizio del primo (cosi' il primo
    # capitolo resta a 0:00). Una coda finale senza titolo non ha un
    # successivo: la assorbe il capitolo precedente, che arriva a fine video.
    uniti: list[tuple[float, str]] = []
    inizio_pendente: float | None = None
    for inizio_cap, titolo_cap in capitoli:
        if not titolo_cap:
            if inizio_pendente is None:
                inizio_pendente = inizio_cap
            continue
        uniti.append(
            (inizio_pendente if inizio_pendente is not None else inizio_cap, titolo_cap)
        )
        inizio_pendente = None
    capitoli = uniti
    if not capitoli:
        log.info(" Nessun titolo di capitolo leggibile: capitoli non scritti.")
        return ""

    # Unisce i gruppi di capitoli troppo corti: si chiude un gruppo solo quando
    # il capitolo corrente ha raggiunto il minimo (o e' l'ultimo, la cui fine
    # non si conosce). Tenere l'inizio del primo del gruppo e' fondamentale:
    # il primo capitolo di YouTube deve restare ancorato a 0:00.
    gruppi: list[list[tuple[float, str]]] = []
    gruppo_corrente: list[tuple[float, str]] = []
    fusi = 0
    for i, capitolo in enumerate(capitoli):
        gruppo_corrente.append(capitolo)
        # Ultimo capitolo: la fine e' la durata del video (durata sconosciuta).
        durata = capitoli[i + 1][0] - capitolo[0] if i + 1 < len(capitoli) else None
        if durata is None or durata >= MIN_SECONDI_CAPITOLO:
            if len(gruppo_corrente) > 1:
                fusi += len(gruppo_corrente) - 1
            gruppi.append(gruppo_corrente)
            gruppo_corrente = []

    if fusi:
        log.info("   Capitoli piu' corti di 10s assorbiti dai successivi (%d).", fusi)
    return "\n".join(
        f"{timestamp_capitolo(gruppo[0][0])} {_titolo_unito([t for _, t in gruppo])}"
        for gruppo in gruppi
    )


def scrivi_sottotitoli(
    output_path: Path,
    words: Sequence[Mapping[str, Any]],
    timeline: Mapping[int, float],
    slide_texts: Sequence[str],
    durata: float | None = None,
    numeri_slide: Sequence[int] | None = None,
) -> tuple[Path | None, Path | None]:
    """Scrive ``<video>.srt`` e ``<video>.capitoli.txt`` accanto al video.

    Restituisce i percorsi scritti (None se non c'era niente da scrivere).
    Un errore di scrittura non ferma la run: il video e' il prodotto, questi
    sono un contorno, e perdere il contorno non giustifica perdere il video.
    """
    # `with_suffix("")` su "video.v2.mp4" da' "video.v2", e il `with_suffix
    # (".srt")` successivo cambia l'ULTIMO suffisso: "video.srt". Due video
    # v2/v3 nella stessa cartella si sovrascrivevano i sottotitoli a vicenda.
    # `.stem` toglie SOLO l'ultima estensione: "video.v2.mp4" -> "video.v2",
    # e il nome consueto "video_finale.mp4" resta "video_finale.srt".
    base = output_path.with_name(output_path.stem)
    # Calcola TUTTO prima di scrivere: scrivere l'SRT e poi scoprire che i
    # capitoli non sono costruibili lasciava un file sul disco mentre la
    # funzione dichiarava "(None, None) — non scritti". Il contratto dice
    # "percorsi SCRITTI": o sono scritti entrambi, o nessuno dei due.
    try:
        contenuto_srt = build_srt(words, durata=durata)
        contenuto_capitoli = (
            build_capitoli(timeline, slide_texts, numeri_slide, words=words) + "\n"
            if timeline
            else None
        )
    except (TypeError, ValueError, OverflowError) as e:
        log.warning("   Sottotitoli/capitoli non scritti (%s).", e)
        return None, None
    srt: Path | None = None
    capitoli: Path | None = None
    try:
        if contenuto_srt:
            destinazione = base.with_name(base.name + ".srt")
            atomic_write_text(destinazione, contenuto_srt)
            srt = destinazione  # solo DOPO la scrittura riuscita
        # Un TXT col solo "\n" (nessun titolo leggibile) non si scrive: niente
        # file e' meglio di un file vuoto.
        if contenuto_capitoli is not None and contenuto_capitoli.strip():
            destinazione = base.with_name(base.name + ".capitoli.txt")
            atomic_write_text(destinazione, contenuto_capitoli)
            capitoli = destinazione
    except OSError as e:
        log.warning("   Sottotitoli/capitoli non scritti (%s).", e)
        # Restituisce solo cio' che e' stato scritto davvero in QUESTA run: un
        # file vecchio rimasto sul disco non deve essere dichiarato nostro.
        return srt, capitoli
    if srt:
        log.info("   Sottotitoli: %s", srt.name)
    if capitoli:
        log.info("   Capitoli: %s", capitoli.name)
    if not srt and not capitoli:
        log.debug("   Nessun sottotitolo da scrivere (trascrizione o timeline vuote).")
    return srt, capitoli

def _leggibile(testo: str) -> bool:
    """Vero se un testo generato da noi si puo' mostrare come titolo."""
    return bool(
        testo
        and testo.strip()
        and not testo.startswith("Slide ")
        and testo.lower().strip("'\u2019 ") not in _ETICHETTE_GENERICHE
        and not _titolo_rumoroso(testo, controlla_ripetizioni=False)
    )
