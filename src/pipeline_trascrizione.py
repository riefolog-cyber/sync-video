#!/usr/bin/env python3
"""Chiavi e parametri della cache di trascrizione e del confronto beam A/B
(P2: estrazione da main.py, shim-compatibile).

Funzioni pure: la cartella cache arriva come parametro, cosi' qui non serve la
CACHE_DIR globale e i test possono usarle direttamente. ``main.py`` re-esporta
questi nomi: ``from main import X`` continua a funzionare per tutti i test.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from config import DEFAULT_OPENVINO_MODEL_ID, DEFAULT_WHISPER_BEAM_ACCURATE
from transcription import resolved_transcriber


def _openvino_model_fingerprint(args: Any) -> str:
    """Impronta corta del modello IR che PRODUCE la trascrizione OpenVINO.

    La cartella e' un percorso (su Windows contiene ':' e '\\', e spesso '_'
    nel nome): non puo' entrare tale e quale in un nome di file, ne' nella
    chiave separata da '_' che `_spiega_trascrizione_rifatta` sa leggere.
    L'hash identifica comunque in modo univoco cartella + ID del modello.
    """
    cartella = vars(args).get("openvino_model_dir", "") if hasattr(args, "__dict__") else ""
    identita = f"{cartella}|{DEFAULT_OPENVINO_MODEL_ID}"
    return hashlib.sha1(identita.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


def _transcript_engine_params(args: Any, beam: int | None = None) -> tuple[str, list[object]]:
    """Motore RISOLTO e parametri che cambiano il TESTO della trascrizione.

    Unica fonte per la chiave di cache e per i `params` leggibili dentro la
    cache: prima le due liste erano costruite due volte, e bastava cambiarne una
    per far riusare una trascrizione prodotta con impostazioni diverse (o non
    riusare quella giusta). Restituisce anche il motore, perche' e' lui a
    decidere quali parametri contano.
    """
    engine = resolved_transcriber(args.transcriber, Path(args.openvino_model_dir))
    if engine == "openvino":
        # Il testo dipende dal modello IR, non solo dal device: due modelli
        # diversi nella stessa cartella (o due OPENVINO_MODEL_ID) producono
        # parole e timestamp diversi. L'impronta di entrambi entra nei params,
        # altrimenti cambiare modello riusa in silenzio la trascrizione vecchia.
        engine_params: list[object] = [
            args.openvino_device,
            "decode-ffmpeg-f32le",
            _openvino_model_fingerprint(args),
            # OpenVINO ignora il beam, MA la chiave di cache deve distinguere
            # la prova veloce da quella "accurata": senza, la seconda rilegge
            # la trascrizione greedy e il report dice "accurata da cache" per
            # un testo mai ri-decodificato.
            f"beam{args.whisper_beam if beam is None else beam}",
        ]
    else:
        engine_params = [
            args.whisper_device,
            args.whisper_compute_type,
            f"beam{args.whisper_beam if beam is None else beam}",
            f"batch{args.whisper_batch}",
        ]
    return engine, engine_params


def _transcript_params(audio_hash: str, args: Any, beam: int | None = None) -> dict[str, str]:
    """Parametri che determinano il TESTO prodotto da una trascrizione.

    Sono gli stessi della chiave, ma in forma leggibile: cosi' una cache
    scritta con una chiave di formato diverso (o con una chiave piu' vecchia)
    puo' essere riconosciuta come la stessa trascrizione e ripresa, invece di
    costringere a rifare minuti di Whisper.
    """
    engine, engine_params = _transcript_engine_params(args, beam)
    return {
        "audio": audio_hash,
        "lang": str(args.lang),
        "model": str(args.whisper_model),
        "engine": engine,
        "engine_params": ",".join(str(p) for p in engine_params),
    }


def _trascrizione_equivalente(
    chiave: str, params: dict[str, str], *, cache_dir: Path
) -> str | None:
    """Chiave di una cache con gli STESSI parametri, ma nome diverso.

    Serve quando il formato della chiave cambia (e' successo: e' stato
    aggiunto il tag del percorso di decodifica): la cache valida c'era, ma
    con un nome diverso, e senza questo la run rifaceva minuti di Whisper per
    un cambio di nome. Le cache vecchie non hanno i parametri dentro: quelle
    non si possono riconoscere, e vengono potate come prima.

    Returns:
        La chiave della cache con gli stessi parametri, o None.
    """
    for path in sorted(cache_dir.glob("transcript_*.json")):
        nome = path.stem
        if nome == chiave or nome.endswith(("_gap", "_accurate")):
            continue
        try:
            dati = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # UnicodeDecodeError e' ValueError, non JSONDecodeError: un file
            # con un byte rotto faceva morire la run prima dell'OCR.
            continue
        if not isinstance(dati, dict):
            continue
        if dati.get("params") == params:
            return nome
    return None


def _transcript_cache_key(audio_hash: str, args: Any, beam: int | None = None) -> str:
    """Chiave di cache della trascrizione.

    Deve descrivere TUTTE le scelte che cambiano il testo prodotto: il motore
    RISOLTO ('auto' non dice nulla: può essere OpenVINO o faster-whisper),
    modello, e i parametri del motore effettivamente usato (device, compute
    type, beam, batch per faster-whisper; device, cartella e ID del modello IR
    per OpenVINO).

    Senza questo, cambiare `--whisper-beam`/`--whisper-batch`, il compute type
    o il device riusava in silenzio la trascrizione prodotta con altre
    impostazioni: testo e timestamp diversi da quelli attesi, senza alcun
    avviso (la cache è per chiave, non valida il contenuto).

    Args:
        beam: beam da usare nella chiave, se diverso da quello della run. Serve
            alla decodifica accurata, che deve avere una chiave SUA (altrimenti
            la seconda trascrizione sovrascriverebbe la prima).
    """
    # Stessa fonte di `_transcript_params`: la chiave e i `params` che
    # identificano una trascrizione devono cambiare insieme, altrimenti
    # `_trascrizione_equivalente` puo' far riusare il testo del modello
    # precedente con la chiave nuova.
    engine, engine_params = _transcript_engine_params(args, beam)
    # Il modello puo' essere un repo HuggingFace ("Systran/faster-whisper-small")
    # o un percorso locale: la barra o i due punti diventerebbero separatori di
    # cartella e il file di cache finirebbe in una sottocartella inesistente.
    # I nomi standard restano identici ("small", "large-v3", "small.en").
    modello = re.sub(r"[^A-Za-z0-9._-]+", "-", str(args.whisper_model)).strip("-") or "modello"
    parts = ["transcript", audio_hash[:12], args.lang, modello, engine, *engine_params]
    return "_".join(str(p) for p in parts)


# I campi che `_transcript_cache_key` unisce, nell'ordine in cui li unisce: qui
# servono a dare un NOME alla differenza quando la cache non si può riusare.
# I due motori non hanno gli stessi parametri (faster-whisper ha beam e batch,
# OpenVINO ha il tag di decodifica e l'impronta del modello IR), quindi servono
# due mappe: la scelta si legge dal campo 'motore', all'indice 4.
_CAMPI_CHIAVE_TRASCRIZIONE = (
    "chiave",
    "audio",
    "lingua",
    "modello",
    "motore",
    "device",
    "compute",
    "beam",
    "batch",
)
_CAMPI_CHIAVE_OPENVINO = (
    "chiave",
    "audio",
    "lingua",
    "modello",
    "motore",
    "device",
    "decodifica",
    "ovino_modello",
)


def _spiega_trascrizione_rifatta(
    cache_key: str, audio_hash: str, *, cache_dir: Path
) -> str:
    """Perché il testo si rifà invece di arrivare dalla cache, in una riga.

    La chiave contiene l'hash del CONTENUTO dell'audio e i parametri di
    decodifica: basta cambiare una variabile `WHISPER_*`, o riscaricare il
    podcast da NotebookLM (byte diversi, stessa parlata), per rifare minuti di
    lavoro. Fino a ora l'unico segnale era il tempo che passava: qui la
    differenza si nomina, confrontando la chiave corrente con le trascrizioni
    rimaste in `.cache/`.

    Non decide niente e non tocca la cache: legge le chiavi e le descrive.
    """
    if (cache_dir / f"{cache_key}.json").exists():
        return "la cache esiste ma non contiene la trascrizione (file incompleto)"
    chiavi = sorted(p.stem for p in cache_dir.glob("transcript_*.json") if p.stem != cache_key)
    attuale = cache_key.split("_")
    for altra in chiavi:
        campi = altra.split("_")
        if len(campi) < 2 or campi[1] != audio_hash[:12]:
            continue  # cache di un altro audio: non spiega niente su questa
        # I nomi dei campi valgono solo se le tre sequenze hanno la stessa
        # lunghezza: un formato di chiave diverso si dichiara, non si indovina
        # (la mappa mentirebbe sui nomi, ed è peggio di un messaggio generico).
        motore = attuale[4] if len(attuale) > 4 else ""
        nomi = (
            _CAMPI_CHIAVE_OPENVINO if motore == "openvino" else _CAMPI_CHIAVE_TRASCRIZIONE
        )
        if len(campi) != len(attuale) or len(attuale) != len(nomi):
            return "stesso audio, ma i parametri sono cambiati (formato di chiave diverso)"
        diversi = [
            f"{nome}: {vecchio} -> {nuovo}"
            for nome, vecchio, nuovo in zip(nomi, campi, attuale, strict=True)
            if vecchio != nuovo
        ]
        if diversi:
            # La direzione è dichiarata: senza "in cache -> adesso" l'ordine
            # della freccia è un indovinello, e qui si sta spiegando un ritardo.
            return (
                "stesso audio, parametri diversi (in cache -> adesso: "
                + ", ".join(diversi)
                + ")"
            )
    if chiavi and len(chiavi[0].split("_")) >= 2:
        return (
            "l'audio è cambiato: in .cache/ c'è la trascrizione di un altro file "
            f"({chiavi[0].split('_')[1]} contro {audio_hash[:12]})"
        )
    return "nessuna trascrizione in cache per questo audio"


def _beam_ab_cache_key(slides_key: str, audio_hash: str, args: Any) -> str:
    """Chiave della misura di confronto fra le due trascrizioni.

    Contiene tutto ciò che può cambiare la MISURA: le slide (testi OCR),
    l'audio, il modello di embedding e i parametri dell'allineamento. NON
    contiene ``AUTO_BEAM_AB_MARGIN``: la misura è un dato, la decisione si
    riapplica a ogni run, quindi cambiare soglia non invalida nulla.

    Il nome è CORTO: ``beamab_<slide>_<audio12>_<impronta16>``. Tutti i campi
    entrano nell'impronta (sha256 dei campi uniti), ma non nel nome del file.
    Un nome lungo ~195 caratteri, dentro una cartella progetto profonda
    (OneDrive, nome utente lungo), superava il limite di 260 caratteri di
    Windows. L'hash dell'audio resta nel nome perché i glob di pulizia e copia
    (``beamab_*_<audio12>*.json``) lo cercano lì.
    """
    model_tag = re.sub(r"[^A-Za-z0-9]+", "-", args.semantic_model.rsplit("/", 1)[-1]).strip("-")

    def campo(nome: str, default: str = "") -> str:
        # `vars()` e' fondamentale: con un MagicMock nei test, `getattr`
        # inventerebbe un oggetto con `<` e spazi nel nome, rendendo la chiave
        # un percorso di file non valido su Windows.
        valore = vars(args).get(nome) if hasattr(args, "__dict__") else getattr(args, nome, None)
        if not isinstance(valore, (str, int, float, bool)):
            return default
        return re.sub(r"[^A-Za-z0-9]+", "-", str(valore)).strip("-")

    campi = [
        slides_key,
        audio_hash[:12],
        model_tag,
        f"w{args.semantic_window}",
        f"d{args.semantic_min_duration}",
        f"t{args.semantic_temperature}",
        # La misura A/B confronta DUE TRASCRIZIONI: se cambia il motore o
        # il modello, il `delta_avg_z` misurato prima non descrive piu'
        # queste parole e la scelta del beam sarebbe inventata.
        f"tr{campo('transcriber', 'auto')}",
        f"m{campo('whisper_model')}",
        f"dv{campo('whisper_device')}",
        f"ct{campo('whisper_compute_type')}",
        f"bm{campo('whisper_beam')}",
        # La trascrizione "accurata" usa QUESTO beam: cambiarlo produce
        # parole diverse ma la chiave A/B restava identica e riusava una
        # misura fatta su un'altra decodifica.
        f"abm{DEFAULT_WHISPER_BEAM_ACCURATE}",
        f"ba{campo('whisper_batch')}",
        f"lg{campo('lang')}",
        f"ov{campo('openvino_model_dir')}",
        f"ovd{campo('openvino_device')}",
        f"ovm{re.sub(r'[^A-Za-z0-9]+', '-', str(_openvino_model_fingerprint(args))).strip('-')}",
    ]
    impronta = hashlib.sha256("_".join(campi).encode("utf-8")).hexdigest()[:16]
    return f"beamab_{slides_key}_{audio_hash[:12]}_{impronta}"
