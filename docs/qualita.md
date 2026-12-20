# Qualità e ricetta validata

Questa pagina raccoglie la procedura che ha dato risultati ripetibili e il
registro sintetico delle run verdi. Per il flusso quotidiano vedi il
[README](../README.md); per la verifica tecnica della sincronizzazione vedi
[verifica.md](verifica.md).

## Ricetta validata (5 run verdi consecutive)

Procedura congelata: deck da 12–15 slide generato dal prompt,
**presentazione come UNICA fonte** per il podcast, annunci `slide N` su tutte
le transizioni, sezioni da 45s in su. Gate `--min-anchor-coverage` (default
50%, variabile d'ambiente `MIN_ANCHOR_COVERAGE` per cambiarlo): la run si
ferma se le transizioni annunciate sono sotto soglia. Con il flusso
**assunto** (nessun riferimento riconoscibile) il gate non si applica: il
video esce in modalità stimata — `--require-flow` e `--require-full-anchors`
restano per chi vuole fermarsi sempre.

| Run | Slide | Ancore | Durata min | Fiducia | Frame-check | Dubbi manuali |
|---|---|---|---|---|---|---|
| 1 | 12 | 11/11 | 45s | ALTO | 12/12 | 2 (non allarmi) |
| 2 | 15 | 13/14 | 58s | ALTO | 15/15 | 2 (non allarmi) |
| 3 | 14 | 12/13 | 37s | ALTO | 14/14 | 2 (non allarmi) |
| 4 | 15 | 13/14 | 58s | ALTO | 15/15 | **nessuno** |
| 5 | 15 | 11/14 | 45s | ALTO | 15/15 | **nessuno** |

Con la procedura sopra (tutte le transizioni annunciate) la fiducia è
**ALTO**: i confini sono quelli pronunciati dal relatore, e il programma non
ha dovuto stimarli dal contenuto. Quando qualche transizione **non** è
annunciata, la fiducia si legge nel riepilogo finale (*"Quanto è sicuro il
programma"*).

Se i materiali seguono le regole (fonte unica, tutte le pagine annunciate,
sezioni sviluppate), il risultato si ripete: non modificare prompt né soglie
senza rieseguire `python -m unittest discover -s src -p "test_*.py"`.

## Perché i "richiami" sono il nemico

Il nemico non è dimenticare la slide: è richiamarla. Se il conduttore torna
su una pagina già trattata e ne ripete il numero (*"guarda sempre slide 3,
applicano mercato"*), la pagina viene mostrata in ritardo e resta
"appiccicata" alla precedente per tutto quel tempo. Misurato su un podcast
reale: 3 confini su 8 spostati di **74s, 85s e 53s**.

Oggi è risolto su due livelli:

- **Alla fonte**: il prompt dedicato vieta i richiami e chiede di non
  ripetere mai un numero. È la soluzione vera, perché previene il difetto
  invece di correggerlo.
- **In difesa**: l'estrattore qualifica ogni menzione (distingue un conteggio
  quantificato come *"le 13 slide di questo documento"* da un riferimento
  vero) e, fra i riferimenti, sceglie la **prima** occorrenza, non l'ultima.
  Il caso "conteggio all'inizio" è coperto da
  `test_early_total_slide_count_does_not_poison_real_anchor`.

Se vedi `Slide richiamate più volte (richiamo ignorato...)` è
un'informazione, non un allarme: segnala che il podcast richiama delle pagine
e che il programma ha scelto il confine giusto ignorando il richiamo.

## Baseline e prova reale

- La baseline per run verificata vive in [verifica.md](verifica.md) (tabella
  generata da `python src/scripts/riga_baseline.py`).
- La prova end-to-end sul materiale reale si lancia con
  `python src/scripts/prova_materiale_reale.py` (vedi [verifica.md](verifica.md)).

## Riproducibilità dipendenze

- `requirements.txt` / `requirements-dev.txt` dichiarano i requisiti; `constraints.txt`
  aggiunge vincoli stretti sui pacchetti sensibili (coerenza verificata da
  `src/test_pin_dipendenze.py`).
- Per un lock completo (transitive incluse) usare il workflow manuale
  `.github/workflows/genera-lock.yml` (Windows, Python 3.12) e revisionare gli
  artifact `requirements.lock.txt` / `requirements-dev.lock.txt` prima del commit.
