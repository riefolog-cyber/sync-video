#!/usr/bin/env python3
"""Test del modulo pipeline_cache (P2 #9).

Esegui con: python -m unittest test_pipeline_cache -v

Copre le tre funzioni che l'estrazione da main.py aveva lasciate senza
test diretto: ``save_final_timeline``, ``save_sync_report`` e la policy
``KEEP_CACHE_STEMS``. Ogni test passa una ``cache_dir`` esplicita: nessun
file finisce nella cache reale del progetto.
"""

from __future__ import annotations

import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
from pipeline_cache import (
    KEEP_CACHE_STEMS,
    audio_duration_drift,
    audio_duration_from_report,
    cache_path,
    clean_orphan_cache,
    file_hash,
    load_cache,
    save_cache,
    save_final_timeline,
    save_sync_report,
)


class _CacheTemp(unittest.TestCase):
    """Base: cartella temporanea pulita, senza toccare la cache reale."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)


class TestDurataDalReport(unittest.TestCase):
    """Il campo `audio_duration` del report: chi lo legge si fida solo dei numeri.

    `analysis_sync` appoggia la verifica su questa cifra: un valore sporco
    (stringa, booleano, NaN) farebbe crollare la verifica o, peggio, userebbe
    una durata inventata. Il contratto e' "float positivo, oppure None".
    """

    def test_numero_valido(self) -> None:
        self.assertEqual(audio_duration_from_report({"audio_duration": 984.0}), 984.0)
        self.assertEqual(audio_duration_from_report({"audio_duration": 12}), 12.0)

    def test_valori_sporchi_valgono_come_assenti(self) -> None:
        for sporco in ("984", True, False, 0, 0.0, -5.0, float("nan"), float("inf"), 10**400):
            with self.subTest(valore=sporco):
                self.assertIsNone(audio_duration_from_report({"audio_duration": sporco}))

    def test_campo_assente(self) -> None:
        self.assertIsNone(audio_duration_from_report({}))


class TestScartoDurataAudio(unittest.TestCase):
    """Lo scarto fra durata della run e durata del file, quando conta.

    Serve al caso "l'audio in cartella e' stato sostituito dopo la run": la
    verifica usa (giustamente) la durata del video, ma un file diverso va
    DETTO, altrimenti i mismatch che ne derivano sembrano un difetto della
    sincronizzazione.
    """

    def test_scarto_oltre_la_tolleranza(self) -> None:
        self.assertEqual(audio_duration_drift(120.0, 150.0), 30.0)
        self.assertEqual(audio_duration_drift(150.0, 120.0), 30.0)
        self.assertEqual(audio_duration_drift(120.0, 122.0, tolerance=1.5), 2.0)

    def test_scarto_dentro_la_tolleranza(self) -> None:
        # I muxer arrotondano al frame: un secondo non e' un audio diverso.
        self.assertIsNone(audio_duration_drift(120.0, 120.4))
        self.assertIsNone(audio_duration_drift(120.0, 119.2))

    def test_file_non_misurabile(self) -> None:
        self.assertIsNone(audio_duration_drift(120.0, None))
        self.assertIsNone(audio_duration_drift(120.0, float("nan")))


class TestSaveFinalTimeline(_CacheTemp):
    def test_scrive_slide_start_end_ordinati(self) -> None:
        # Timeline disordinata in ingresso: l'output deve essere ordinato
        # per slide, con `end` = start della successiva.
        timeline = {3: 20.0, 1: 0.0, 2: 10.0}
        save_final_timeline(timeline, total_duration=30.0, cache_dir=self.base)

        entries = json.loads((self.base / "timeline_finale.json").read_text(encoding="utf-8"))
        self.assertEqual([e["slide"] for e in entries], [1, 2, 3])
        self.assertEqual(entries[0], {"slide": 1, "start": 0.0, "end": 10.0})
        self.assertEqual(entries[1], {"slide": 2, "start": 10.0, "end": 20.0})

    def test_ultima_usa_total_duration(self) -> None:
        # L'ultima slide non ha una successiva: deve chiudere a total_duration,
        # non lasciare `end` mancante o infinity.
        save_final_timeline({1: 5.0, 2: 9.0}, total_duration=42.5, cache_dir=self.base)

        entries = json.loads((self.base / "timeline_finale.json").read_text(encoding="utf-8"))
        self.assertEqual(entries[-1]["end"], 42.5)

    def test_timeline_vuota_non_rompe(self) -> None:
        save_final_timeline({}, total_duration=10.0, cache_dir=self.base)
        self.assertEqual(json.loads((self.base / "timeline_finale.json").read_text(encoding="utf-8")), [])

    def test_arrotonda_a_3_cifre(self) -> None:
        # analysis_sync.py legge questo file: la precisione deve essere
        # sufficiente e non mostrare float residui.
        save_final_timeline({1: 0.123456}, total_duration=1.0, cache_dir=self.base)
        entries = json.loads((self.base / "timeline_finale.json").read_text(encoding="utf-8"))
        self.assertEqual(entries[0]["start"], 0.123)

    def test_errore_di_scrittura_rimuove_la_timeline_vecchia(self) -> None:
        # Regressione: la scrittura atomica lascia intatto il file precedente.
        # analysis_sync.py lo leggerebbe come timeline di QUESTA run e
        # riporterebbe falsi mismatch su confini che il video non ha usato.
        vecchia = self.base / "timeline_finale.json"
        vecchia.write_text('[{"slide": 1, "start": 0.0, "end": 99.0}]', encoding="utf-8")

        with (
            mock.patch("pipeline_cache.atomic_write_text", side_effect=OSError("disco pieno")),
            self.assertRaises(OSError),
        ):
            save_final_timeline({1: 0.0}, total_duration=10.0, cache_dir=self.base)

        self.assertFalse(vecchia.exists(), "la timeline vecchia non deve sopravvivere")

    def test_durata_non_valida_diventa_errore_os_e_rimuove_il_file(self) -> None:
        vecchia = self.base / "timeline_finale.json"
        vecchia.write_text('[{"slide": 1}]', encoding="utf-8")
        with self.assertRaises(OSError) as ctx:
            save_final_timeline({1: 0.0}, total_duration=float("nan"), cache_dir=self.base)
        self.assertIn("timeline non valida", str(ctx.exception))
        self.assertFalse(vecchia.exists())

    def test_errore_di_scrittura_senza_file_vecchio(self) -> None:
        with (
            mock.patch("pipeline_cache.atomic_write_text", side_effect=OSError("disco pieno")),
            self.assertRaises(OSError),
        ):
            save_final_timeline({1: 0.0}, total_duration=10.0, cache_dir=self.base)


class TestSaveSyncReport(_CacheTemp):
    def test_scrive_json_aggiornabile(self) -> None:
        save_sync_report({"run": 1, "errori": []}, cache_dir=self.base)
        report = self.base / "sync_report.json"
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["run"], 1)

        # Seconda run: deve sovrascrivere, non accodare.
        save_sync_report({"run": 2}, cache_dir=self.base)
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["run"], 2)

    def test_crea_la_cartella_se_mancante(self) -> None:
        profonda = self.base / "a" / "b"
        save_sync_report({"ok": True}, cache_dir=profonda)
        self.assertTrue((profonda / "sync_report.json").exists())

    def test_errore_scrittura_non_deve_esplodere(self) -> None:
        # sync_report.json è diagnostico: un file non scrivibile (cache in
        # sola lettura, disco pieno) non deve mai fermare la pipeline.
        occupato = self.base / "sync_report.json"
        occupato.mkdir()  # una cartella dove dovrebbe stare un file: IsADirectoryError
        save_sync_report({"run": 3}, cache_dir=self.base)  # non deve sollevare


class TestKeepCacheStems(_CacheTemp):
    def test_housekeeping_e_la_lista_dichiarata(self) -> None:
        # La lista delle chiavi housekeeping ha UNA casa (pipeline_cache): la
        # pulizia di --clean-cache passa da `clean_orphan_cache`, che usa
        # questa. Fino al batch 109 cache_maintenance teneva una copia
        # (`KEEP_STEMS`) che nessuno leggeva in produzione: due elenchi da
        # tenere allineati a mano, e un test che garantiva solo che restassero
        # uguali. Qui si fissa la lista corretta: se qualcuno la cambia senza
        # pensarci, il test lo scopre.
        self.assertEqual(
            KEEP_CACHE_STEMS,
            frozenset(
                {
                    "machine_setup",
                    "updates_check",
                    "fastembed_ab",
                    "sync_report",
                    "sync_report_precedente",
                    "timeline_finale",
                    "hardware",
                    "openvino_attempt",
                    "pin_overrides",
                    "embedding_model_check",
                    "run_progress",
                    "anteprime_slide",
                }
            ),
        )

    def test_chiavi_housekeeping_sono_protette(self) -> None:
        for nome in KEEP_CACHE_STEMS:
            (self.base / f"{nome}.json").write_text("{}", encoding="utf-8")
        (self.base / "orfano.json").write_text("{}", encoding="utf-8")

        rimossi = clean_orphan_cache(set(), cache_dir=self.base)

        self.assertEqual(rimossi, 1)
        for nome in KEEP_CACHE_STEMS:
            self.assertTrue((self.base / f"{nome}.json").exists(), f"{nome} non doveva sparire")


class TestCleanOrphanCache(_CacheTemp):
    def test_il_marker_gpu_sopravvive_alla_pulizia_di_avvio(self) -> None:
        """Senza, il ripiego CPU dopo un crash nativo non scatterebbe mai.

        La pulizia orfani gira a ogni avvio PRIMA della trascrizione: se
        cancellasse openvino_attempt.json, il segnale del crash sparirebbe
        prima che decide_transcriber lo legga.
        """
        from transcription import _OPENVINO_ATTEMPT_FILENAME

        (self.base / _OPENVINO_ATTEMPT_FILENAME).write_text('{"audio": "x"}', encoding="utf-8")
        (self.base / "orfano.json").write_text("{}", encoding="utf-8")

        rimossi = clean_orphan_cache(set(), cache_dir=self.base)

        self.assertEqual(rimossi, 1)
        self.assertTrue((self.base / _OPENVINO_ATTEMPT_FILENAME).exists())
        self.assertFalse((self.base / "orfano.json").exists())

    def test_rimuove_solo_le_chiavi_non_attive(self) -> None:
        for nome in ("slide1", "slide2", "orfano"):
            (self.base / f"{nome}.json").write_text("{}", encoding="utf-8")

        rimossi = clean_orphan_cache({"slide1", "slide2"}, cache_dir=self.base)

        self.assertEqual(rimossi, 1)
        self.assertTrue((self.base / "slide1.json").exists())
        self.assertFalse((self.base / "orfano.json").exists())

    def test_rimuove_gli_llm_residui(self) -> None:
        # Non c'è più la selezione via LLM: eventuali llm_*.json di run
        # precedenti sono orfani e vanno rimossi come qualsiasi altra chiave.
        (self.base / "llm_abc123.json").write_text("{}", encoding="utf-8")
        self.assertEqual(clean_orphan_cache(set(), cache_dir=self.base), 1)
        self.assertFalse((self.base / "llm_abc123.json").exists())

    def test_cartella_mancante_ritorna_zero(self) -> None:
        self.assertEqual(clean_orphan_cache(set(), cache_dir=self.base / "non-esiste"), 0)


class TestCachePath(_CacheTemp):
    def test_crea_la_cartella(self) -> None:
        profonda = self.base / "nuova"
        percorso = cache_path("chiave", profonda)
        self.assertTrue(profonda.is_dir())
        self.assertEqual(percorso.name, "chiave.json")

    def test_cache_default_usa_la_cache_di_progetto(self) -> None:
        # Il default (config.CACHE_DIR) e' gia' creato e popolato dal progetto:
        # il test non lo tocca, verifica solo che il default produca un percorso
        # coerente senza scriverci dentro.
        self.assertEqual(cache_path("chiave-di-prova").parent, Path(config.CACHE_DIR))


class TestLoadSaveCache(_CacheTemp):
    def test_round_trip(self) -> None:
        save_cache("chiave", {"a": 1, "b": [2, 3]}, cache_dir=self.base)
        self.assertEqual(load_cache("chiave", cache_dir=self.base), {"a": 1, "b": [2, 3]})

    def test_mancante_ritorna_none(self) -> None:
        self.assertIsNone(load_cache("inesistente", cache_dir=self.base))

    def test_json_corrotto_ritorna_none(self) -> None:
        # Una cache corrotta (crash a metà scrittura) non deve propagare
        # l'eccezione: si ricomputa.
        (self.base / "rotta.json").write_text("{non è json", encoding="utf-8")
        self.assertIsNone(load_cache("rotta", cache_dir=self.base))

    def test_json_non_dizionario_ritorna_none(self) -> None:
        (self.base / "lista.json").write_text("[1, 2, 3]", encoding="utf-8")
        self.assertIsNone(load_cache("lista", cache_dir=self.base))


class TestFileHash(_CacheTemp):
    def test_stabile_e_dipende_dai_contenuti(self) -> None:
        a, b = self.base / "a.bin", self.base / "b.bin"
        a.write_bytes(b"stesso contenuto")
        b.write_bytes(b"stesso contenuto")
        c = self.base / "c.bin"
        c.write_bytes(b"diverso")

        self.assertEqual(file_hash(a), file_hash(b))
        self.assertNotEqual(file_hash(a), file_hash(c))

    def test_file_vuoto(self) -> None:
        vuoto = self.base / "vuoto.bin"
        vuoto.write_bytes(b"")
        self.assertEqual(len(file_hash(vuoto)), 32)  # md5 hex


class TestShimMainCompatibile(_CacheTemp):
    """I test esistenti importano da `main`: la compatibilità va tenuta."""

    def test_main_riesporta_i_nomi(self) -> None:
        import main

        for nome in (
            "_file_hash",
            "_load_cache",
            "_save_cache",
            "_save_sync_report",
            "_print_timing",
            "_append_timing_history",
            "_slide_list_text",
        ):
            self.assertTrue(hasattr(main, nome), f"main.{nome} mancante: i test lo importano")


class TestITestIsolanoLaCache(unittest.TestCase):
    """Nessun test deve toccare la .cache del progetto.

    main._abort / _invalida_artefatti_run scrivono sync_report.json e
    cancellano timeline_finale.json nella main.CACHE_DIR vera, senza chiedere
    permesso: un test che li chiama senza spostarla distrugge lo stato di una
    run vera, e i file che scrive restano indistinguibili da quelli della
    pipeline. E' successo: la suite ha cancellato la timeline e sovrascritto
    il report di una run appena finita.

    Il controllo guarda la SORGENTE dei test, cosi' il buco non si riapre
    quando se ne aggiunge uno. Un test e' a posto se la sua classe sposta
    main.CACHE_DIR (isola_cache_di_main, vedi aiuti_test), oppure se passa
    cache_dir= alla chiamata, oppure se prende di mira lo scrittore con un
    mock per nome.
    """

    SCRITTORI = frozenset((
        "_abort",
        "_abort_senza_video",
        "_elimina_timeline_invalida",
        "_invalida_artefatti_run",
        "_resolve_flow",
        "_save_sync_report",
        "_verifica_audio_invariato",
        "_write_raw_transcript",
        "append_timing_history",
        "check_updates",
        "print_timing",
        "salva_sync_report",
        "salva_timeline_finale",
    ))

    @staticmethod
    def _sorgente(righe: list[str], nodo: ast.AST) -> str:
        """Il testo del nodo, tagliato dalle righe gia' lette.

        `ast.get_source_segment` rifa' le offset ogni volta e su file da
        migliaia di righe costava dieci secondi di suite: qui basta uno slice.
        """
        inizio = getattr(nodo, "lineno", 1) - 1
        fine = getattr(nodo, "end_lineno", inizio + 1)
        return "\n".join(righe[inizio:fine])

    @staticmethod
    def _nome_chiamato(func: object) -> str:
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
        return ""

    def test_chi_chiama_gli_scrittori_isola_la_cache(self) -> None:
        problemi: list[str] = []
        for percorso in sorted(Path(__file__).parent.glob("test_*.py")):
            testo = percorso.read_text(encoding="utf-8")
            # Il primo filtro e' testuale: analizzare l'albero di cento file
            # per niente costava cinque secondi di suite.
            if not any(nome + "(" in testo for nome in self.SCRITTORI):
                continue
            albero = ast.parse(testo)
            righe = testo.splitlines()
            classi = [n for n in ast.walk(albero) if isinstance(n, ast.ClassDef)]
            marcate = {
                c.name
                for c in classi
                if any(
                    segnale in self._sorgente(righe, c)
                    for segnale in ("CACHE_DIR", "UPDATES_CACHE", "isola_cache_di_main")
                )
            }
            # Chi eredita da una classe che sposta le cache e' a posto: la base
            # patcha in setUp (es. la classe base di test_updates).
            cresciuto = True
            while cresciuto:
                cresciuto = False
                for classe in classi:
                    if classe.name in marcate:
                        continue
                    if any(isinstance(b, ast.Name) and b.id in marcate for b in classe.bases):
                        marcate.add(classe.name)
                        cresciuto = True
            for classe in classi:
                if classe.name in marcate:
                    continue
                for metodo in (n for n in classe.body if isinstance(n, ast.FunctionDef)):
                    if not metodo.name.startswith("test_"):
                        continue
                    chiamate = {
                        self._nome_chiamato(nodo.func)
                        for nodo in ast.walk(metodo)
                        if isinstance(nodo, ast.Call)
                    }
                    colpevoli = chiamate.intersection(self.SCRITTORI)
                    if not colpevoli:
                        continue
                    sorgente = self._sorgente(righe, metodo)
                    # `_resolve_flow` scrive solo quando l'utente chiede
                    # `--require-flow`: senza quel flag degrada e basta.
                    if colpevoli == {"_resolve_flow"} and "require_flow=True" not in sorgente:
                        continue
                    if "cache_dir=" in sorgente or "UPDATES_CACHE" in sorgente:
                        continue
                    costanti = {
                        nodo.value
                        for nodo in ast.walk(metodo)
                        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str)
                    }
                    # Un nome in forma di stringa qui e' un mock per nome:
                    # lo scrittore non viene eseguito, e con lui gli abort che
                    # chiama da dentro (es. _verifica_audio_invariato).
                    if self.SCRITTORI.intersection(costanti):
                        continue
                    problemi.append(
                        f"{percorso.name}::{classe.name}::{metodo.name} -> {sorted(colpevoli)}"
                    )
        self.assertEqual(
            problemi,
            [],
            "questi test scrivono nella cache vera: usa aiuti_test.isola_cache_di_main(self) "
            "oppure passa cache_dir= a una cartella temporanea",
        )


if __name__ == "__main__":
    unittest.main()
