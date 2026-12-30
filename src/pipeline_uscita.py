#!/usr/bin/env python3
"""Uscita pulita (protezione anti-zombie) — P2: estrazione da main.py.

``main.py`` re-esporta queste funzioni tali e quali: ``from main import X``
continua a funzionare per tutti i test esistenti.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback
from concurrent.futures import thread as _futures_thread
from pathlib import Path

from config import log

# Un worker di concurrent.futures passa TUTTA la vita dentro _worker, e lì la
# coda dei task è quasi sempre vuota: il thread si accoda su work_queue.get e
# aspetta che nessuno gli chieda più niente. Sono thread non-daemon che restano
# vivi, ma NON bloccano l'uscita: concurrent.futures registra
# threading._register_atexit, che a fine run mette None nella coda e fa join dei
# worker. Riconoscerli serve a non confonderli con un thread impiantato.
# In un interprete "frozen" (PyInstaller, embedded) __file__ puo' essere None:
# senza il controllo, il resolve() qui a import time farebbe fallire l'import
# del modulo, e un modulo che non importa e' il modo peggiore di fallire. Senza
# il riferimento non si puo' riconoscere un worker, quindi non se ne filtra
# nessuno e la protezione resta quella di prima: filtri sbagliati si, silently
# di meno.
_WORKER_POOL_SRC = getattr(_futures_thread, "__file__", None)
_WORKER_POOL_FILE = Path(_WORKER_POOL_SRC).resolve() if _WORKER_POOL_SRC else None
_WORKER_POOL_FUNC = "_worker"


# Quanto si concede ai thread residui prima di dichiararli bloccanti. Serve a
# distinguere un worker che sta chiudendo da uno che è impazzito: vedi la
# chiamata in `_force_clean_exit`.
_GRACE_CHIUSURA_SECONDS = 5.0


def _aspetta_che_si_chiudano(threads: list[threading.Thread], secondi: float) -> list[threading.Thread]:
    """Rivuota `threads` di quelli che chiudono da soli entro `secondi`.

    Restituisce quelli ancora vivi dopo l'attesa: se la lista è vuota, il
    processo può uscire normalmente (atexit inclusi) invece di essere forzato.
    """
    if not threads:
        return []
    fine = time.monotonic() + secondi
    while time.monotonic() < fine:
        rimasti = [t for t in threads if t.is_alive()]
        if not rimasti:
            return []
        time.sleep(0.05)
    return [t for t in threads if t.is_alive()]


def _in_coda_su_un_pool(t: threading.Thread) -> bool:
    """True se `t` è un worker di un ThreadPoolExecutor, non un thread impiantato.

    Non basta il NOME del thread ("ThreadPoolExecutor-0_0"): è solo una
    convenzione di default, e un worker che invece sta eseguendo un task lento
    ha esattamente lo stesso nome. Si guarda il frame in cima alla pila del
    thread e lo si confronta con il file e la funzione reali di
    concurrent.futures.thread: niente numeri di riga, che cambiano da versione
    a versione.

    Il limite consapevole è che _worker è il ciclo intero del worker, quindi il
    filtro copre anche un worker fermo dentro un task. Va bene perché la
    protezione serve a fermare un processo zombie che brucia CPU, non a
    denunciare lavoro incompiuto: in quel caso os._exit(0) farebbe danno,
    mascherando l'errore con un exit code 0.
    """
    if _WORKER_POOL_FILE is None or t.ident is None:
        return False
    frame = sys._current_frames().get(t.ident)
    if frame is None or frame.f_code.co_name != _WORKER_POOL_FUNC:
        return False
    try:
        return Path(frame.f_code.co_filename).resolve() == _WORKER_POOL_FILE
    except OSError:
        return False


def _force_clean_exit() -> None:
    """Forza la terminazione del processo se thread residui ne bloccano l'uscita.

    Osservato in produzione: una run è rimasta appesa dopo "[COMPLETATO]",
    bruciando CPU per decine di minuti. Le librerie usate lungo la pipeline
    (moviepy, onnxruntime, client HTTP) possono lasciare thread non-daemon
    vivi: Python attende TUTTI i thread non-daemon prima di terminare, quindi
    il processo resta appeso anche se main() è già ritornato. Qui logghiamo i
    colpevoli (per la diagnosi) e, solo in quel caso, forziamo l'uscita dopo
    il flush dei log. Se non ci sono thread residui, l'uscita normale segue
    il suo corso (atexit inclusi).

    I worker di un ThreadPoolExecutor sono esclusi dal computo: senza il filtro
    il messaggio e l'os._exit comparivano a ogni run senza che ci fosse mai un
    hang, per colpa della telemetria OpenVINO (vedi _in_coda_su_un_pool), e il
    prezzo era saltare gli atexit e forzare l'exit code a 0.
    """
    corrente = threading.current_thread()
    bloccanti: list[threading.Thread] = []
    in_coda: list[str] = []
    for t in threading.enumerate():
        if t is corrente or t.daemon or not t.is_alive():
            continue
        if _in_coda_su_un_pool(t):
            in_coda.append(t.name)
        else:
            bloccanti.append(t)

    if in_coda:
        log.debug(
            "   %d thread in attesa su una coda di concurrent.futures (%s): "
            "chiudono da soli, non forzo l'uscita.",
            len(in_coda),
            ", ".join(in_coda),
        )
    if not bloccanti:
        return

    # Un thread che sta chiudendo non è un thread bloccante. Shutdown di un
    # pool, flush di una libreria: finiscono da sole in pochi istanti, ma il
    # thread è ancora isAlive() mentre accade. Contarlo come bloccante costava
    # due cose reali: os._exit(0) salta gli atexit (temp e risorse non chiuse
    # restano indietro) e forza l'exit code a 0, mascherando un errore.
    # Osservato proprio nel primo avvio su PC nuovo, col pool di fastembed
    # ancora in chiusura.
    #
    # Il tetto è cio' che distingue "sta chiudendo" da "e' impazzito": la run
    # che restava appesa bruciando CPU non finisce mai, quindi aspettare
    # questi pochi secondi non la reintroduce.
    bloccanti = _aspetta_che_si_chiudano(bloccanti, _GRACE_CHIUSURA_SECONDS)
    if not bloccanti:
        log.info("   I thread residui si sono chiusi da soli: l'uscita resta normale.")
        return

    # WARNING e non INFO: la calibrazione di questa riga è cambiata con il
    # filtro sopra. Prima compariva a ogni run, e "forzo l'uscita pulita" era
    # narrazione di routine; ora che scatta solo su un thread davvero bloccante,
    # è un'anomalia da leggere, e va detto anche cosa comporta (gli atexit non
    # verranno eseguiti). Il dettaglio diagnostico sta nel frame del colpevole.
    log.warning(
        "   ATTENZIONE: %d thread non-daemon ancora vivi a fine run (%s): "
        "forzo l'uscita e gli atexit NON verranno eseguiti, quindi file "
        "temporanei e risorse non chiuse restano indietro. Se la run resta "
        "appesa bruciando CPU, il colpevole è uno di questi.",
        len(bloccanti),
        ", ".join(t.name for t in bloccanti),
    )
    for t in bloccanti:
        if t.ident is None:
            continue
        frame = sys._current_frames().get(t.ident)
        if frame is not None:
            log.debug(
                "   Stack del thread %s:\n%s",
                t.name,
                "".join(traceback.format_stack(frame)),
            )
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
