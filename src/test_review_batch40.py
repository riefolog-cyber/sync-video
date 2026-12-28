#!/usr/bin/env python3
"""Regression del Batch 40 (revisione delle revisioni e aree latenti).

Difetti verificati: batch 39 che rompeva `prova_materiale_reale`, 'pagina N'
ancora citata come 'slide N', abort --strict-sync con pagina vecchia, diagnosi
"permessi" dopo un dry-run, cleanup dei temporanei con stem glob-attivo,
durata NaN nel ffconcat, rename dell'output scambiato per errore encoding,
'Encoding: 100%' su un ffmpeg fallito, OSError dal close del blocco, cache
update non scrivibile con traceback, ancore rubate da un conteggio tardivo,
ellissi ("slide 2 e poi 3 slide") senza ancora, transizione balbettata contata
due volte, parziale avvelenato da un audio sostituito a meta' decodifica.

Esegui con: python -m unittest discover -s src -p 'test_review_batch40.py' -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import blocco_run
import main
import pipeline_review
import timeline
import transcription
import video
from chunks import Word

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import check_embedding_models as cem  # noqa: E402
import prova_materiale_reale as pmr  # noqa: E402


class _FakeStdout:
    def __init__(self, righe: list[str]) -> None:
        self._righe = iter(righe)
        self.closed = False

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> str:
        return next(self._righe)

    def close(self) -> None:
        self.closed = True


class _FakeProc:
    def __init__(self, righe: list[str], returncode: int) -> None:
        self.stdout = _FakeStdout(righe)
        self._returncode = returncode

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def kill(self) -> None:
        return None


class TestRegressioniBatch39(unittest.TestCase):
    def test_dry_run_lascia_la_copia_diagnostica(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            timeline_file = base / "timeline_finale.json"
            timeline_file.write_text("[]", encoding="utf-8")
            with mock.patch.object(main, "CACHE_DIR", base):
                main._rimuovi_timeline_non_renderizzata()
            self.assertFalse(timeline_file.exists())
            self.assertTrue((base / "timeline_non_renderizzata.json").exists())

    def test_replace_fallito_rimuove_entrambe_le_copie(self) -> None:
        """Se lo spostamento fallisce (file aperto, antivirus) nessuna resta.

        `analysis_sync` legge `timeline_finale.json` a prescindere dal video:
        lasciarla li' farebbe confrontare il video della run precedente con
        una timeline senza video, cioe' mismatch inventati. Anche una copia
        diagnostica stale e' altrettanto bugiarda. Nessun test eseguiva questo
        ramo.
        """
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            finale = cache / "timeline_finale.json"
            copia = cache / "timeline_non_renderizzata.json"
            finale.write_text("[]", encoding="utf-8")
            copia.write_text("[{\"slide\": 9}]", encoding="utf-8")
            with (
                mock.patch.object(main, "CACHE_DIR", cache),
                mock.patch.object(main.os, "replace", side_effect=OSError(13, "locked")),
            ):
                main._rimuovi_timeline_non_renderizzata()
            self.assertFalse(finale.exists())
            self.assertFalse(copia.exists())

    def test_senza_timeline_finale_la_copia_stale_sparisce(self) -> None:
        # Run senza timeline (abort prima del sync): la copia della run
        # precedente non deve sopravvivere e passare per quella corrente.
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            copia = cache / "timeline_non_renderizzata.json"
            copia.write_text("[{\"slide\": 3}]", encoding="utf-8")
            with mock.patch.object(main, "CACHE_DIR", cache):
                main._rimuovi_timeline_non_renderizzata()
            self.assertFalse(copia.exists())

    def test_prova_materiale_legge_la_copia_diagnostica(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "timeline_non_renderizzata.json").write_text(
                json.dumps([{"slide": 1, "start": 0.0}]), encoding="utf-8"
            )
            with mock.patch.object(pmr, "CACHE", cache):
                segmenti = pmr._timeline()
        self.assertEqual(segmenti, [{"slide": 1, "start": 0.0}])

    def test_review_backfill_la_parola_su_un_report_salvato(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            report = {
                "segments": [{"slide": 7, "start": 0.0, "end": 60.0}],
                "anchors": {
                    "mentions_off": [{"slide": 7, "mention": 10.0, "declared": 60.0}]
                },
            }
            (base / "sync_report.json").write_text(json.dumps(report), encoding="utf-8")
            (base / "transcript_cache.json").write_text(
                json.dumps(
                    {"words_raw": [{"word": "passiamo", "start": 10.0}, {"word": "pagina", "start": 10.2}]}
                ),
                encoding="utf-8",
            )
            with (
                mock.patch.object(pipeline_review, "_write_boundary_previews"),
                mock.patch.object(pipeline_review.log, "info") as info,
            ):
                pipeline_review._review_boundary_doubts(base / "video_assente.mp4", cache_dir=base)
            testi = [str(c) for c in info.call_args_list]
            self.assertTrue(
                any("pagina 7" in t for t in testi),
                f"la parola detta non e' stata riportata: {testi}",
            )

    def test_abort_dopo_rendering_aggiorna_la_pagina(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video_path = base / "lezione.mp4"
            (base / "sync_report.json").write_text(
                json.dumps({"segments": [], "senza_video": False}), encoding="utf-8"
            )
            vecchio = getattr(main._STATO_RUN, "output_path", None)
            main._STATO_RUN.output_path = video_path
            self.addCleanup(setattr, main._STATO_RUN, "output_path", vecchio)
            pagina = base / "riepilogo.html"
            with (
                mock.patch.object(main, "CACHE_DIR", base),
                self.assertRaises(SystemExit),
            ):
                main._abort(
                    "verifica frame fallita",
                    timeline_valida=True,
                    motivo="verifica_frame_fallita",
                    senza_video=False,
                )
            testo = pagina.read_text(encoding="utf-8")
            self.assertIn("verifica frame fallita", testo)
            self.assertNotIn("nessun video", testo)

    def test_analysis_sync_non_accusa_permessi_dopo_un_dry_run(self) -> None:
        sorgente = (SCRIPTS / "analysis_sync.py").read_text(encoding="utf-8")
        self.assertIn("--dry-run/--preview", sorgente)
        self.assertIn('report.get("senza_video")', sorgente)


class TestVideoELock(unittest.TestCase):
    def test_cleanup_temporanei_con_stem_glob_attivo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "video[1].mp4"
            vecchio = base / "video[1].abc.tmp.mp4"
            vecchio.write_bytes(b"vecchio")
            old = time.time() - 48 * 3600
            os.utime(vecchio, (old, old))
            video._pulisci_temporanei_vecchi(out)
            self.assertFalse(vecchio.exists())

    def test_durata_nan_diventa_un_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lista = Path(tmp) / "concat.txt"
            video._write_concat_file([(Path("a.png"), float("nan"))], lista, fps=5)
            testo = lista.read_text(encoding="utf-8")
            self.assertIn("duration 0.200000", testo)
            self.assertNotIn("nan", testo)

    def test_rename_fallito_non_ripete_l_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            def falso_ffmpeg(cmd: list[str], totale: float) -> None:
                Path(cmd[-1]).write_bytes(b"video")

            def falso_replace(src: Path, dst: Path) -> None:
                raise PermissionError("destinazione bloccata")

            with (
                mock.patch.object(video, "_prepare_slides_for_concat", return_value=[Path("a.png")]),
                mock.patch.object(video, "_write_concat_file"),
                mock.patch.object(video, "_audio_si_puo_copiare", return_value=True),
                mock.patch.object(video, "_tentativi_encoding", return_value=[("libx264", False)]),
                mock.patch.object(video, "_ripristina_video_precedente"),
                mock.patch.object(video, "_run_ffmpeg", side_effect=falso_ffmpeg) as ffmpeg,
                mock.patch.object(video.os, "replace", side_effect=falso_replace),
                self.assertRaises(RuntimeError) as esito,
            ):
                (base / "audio.m4a").write_bytes(b"audio")
                video._build_video_ffmpeg(
                    ["a.png"], [1.0], base / "audio.m4a", base / "out.mp4", 5, 4
                )
            self.assertEqual(ffmpeg.call_count, 1)
            self.assertIn("sostituire", str(esito.exception))

    def test_progress_end_non_stampa_100_su_un_fallimento(self) -> None:
        proc = _FakeProc(["progress=end", "Conversion failed!"], 1)
        with (
            mock.patch.object(video.subprocess, "Popen", return_value=proc),
            mock.patch.object(video.log, "info") as info,
            self.assertRaises(RuntimeError),
        ):
            video._run_ffmpeg(["ffmpeg"], 10.0)
        self.assertFalse(any("100%" in str(c) for c in info.call_args_list))

    def test_close_del_blocco_non_annulla_la_degradation(self) -> None:
        class _File:
            def seek(self, *a: object) -> None:
                return None

            def tell(self) -> int:
                return 1

            def write(self, *a: object) -> None:
                return None

            def flush(self) -> None:
                return None

            def close(self) -> None:
                raise OSError("disco pieno")

            def fileno(self) -> int:
                return 1

        with tempfile.TemporaryDirectory() as tmp:
            blocco = blocco_run.BloccoRun(Path(tmp))
            with (
                mock.patch("builtins.open", return_value=_File()),
                mock.patch.object(
                    blocco_run,
                    "msvcrt",
                    SimpleNamespace(locking=mock.Mock(side_effect=OSError(13, "lock")), LK_NBLCK=2),
                ),
                mock.patch.object(blocco_run, "fcntl", None),
            ):
                esito = blocco._prova()
        self.assertEqual(esito, blocco_run.OCCUPATO)


class TestAncoreERipresa(unittest.TestCase):
    @staticmethod
    def _parole(voci: list[tuple[str, float]]) -> list[Word]:
        return [{"word": w, "start": t} for w, t in voci]

    def test_conteggio_tardivo_non_ruba_la_transizione(self) -> None:
        parole = self._parole(
            [
                ("passiamo", 10.0), ("alla", 10.2), ("slide", 10.4), ("tre", 11.0),
                ("a", 20.0), ("b", 21.0), ("c", 22.0), ("d", 23.0),
                ("e", 24.0), ("f", 25.0), ("g", 26.0), ("h", 27.0),
                ("le", 300.0), ("due", 300.2), ("slide", 300.4), ("del", 301.0),
                ("documento", 301.2),
            ]
        )
        self.assertEqual(timeline.extract_slide_anchors(parole, 5), {3: 11.0})

    def test_ellissi_dopo_congiunzione_resta_unancora(self) -> None:
        parole = self._parole(
            [
                ("passiamo", 10.0), ("alla", 10.2), ("slide", 10.3), ("due", 10.5),
                ("e", 11.0), ("poi", 11.2), ("tre", 11.4), ("slide", 11.6),
            ]
        )
        ancore = timeline.extract_slide_anchors(parole, 5)
        self.assertIn(3, ancore)
        self.assertEqual(ancore[3], 11.6)

    def test_transizione_balbettata_e_una_sola(self) -> None:
        parole = self._parole(
            [
                ("passiamo", 10.0), ("passiamo", 10.2), ("al", 10.4),
                ("blocco", 10.6), ("successivo", 10.8),
            ]
        )
        self.assertEqual(timeline._collect_transitions(parole, 2.0), [10.0])
        self.assertEqual(
            timeline.extract_slide_anchors(parole, 5, flow="audio-slide"), {2: 10.0}
        )

    def test_audio_sostituito_non_avvelena_il_parziale(self) -> None:
        # Lo stato di ripresa vive in un thread-local: se il test fallisce a
        # meta', le firme resterebbero attaccate al thread e i test seguenti
        # leggerebbero un "audio aperto" che non esiste.
        self.addCleanup(transcription.azzera_ripresa)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            audio = base / "podcast.m4a"
            audio.write_bytes(b"uno")
            firme = iter(["firma-A", "firma-A", "firma-B"])
            # `percorso_parziale` usa la copia di CACHE_DIR di `transcription`:
            # la patch va li'. Serve anche dentro la suite, che ha gia' una
            # cache temporanea: se qualcuno lancia i test con
            # SYNC_VIDEO_CACHE_DIR sulla cache vera, questo file non ci va.
            with (
                mock.patch.object(transcription, "CACHE_DIR", base / ".cache"),
                mock.patch.object(transcription, "_firma_audio", side_effect=lambda p: next(firme)),
            ):
                transcription._STATO_RIPRESA.firma_audio = str(audio)
                transcription._STATO_RIPRESA.firma_inizio = "firma-A"
                transcription._salva_parziale(audio, [{"word": "vecchia", "start": 0.0}], 60.0)
                transcription._salva_parziale(audio, [{"word": "nuova", "start": 60.0}], 120.0)
                transcription._STATO_RIPRESA.firma_inizio = None
                transcription._STATO_RIPRESA.firma_audio = None
                iniziali, _, offset = transcription._prepara_ripresa(audio)
            self.assertEqual(iniziali, [])
            self.assertEqual(offset, 0.0)


class TestScriptEDocumentazione(unittest.TestCase):
    def test_cache_non_scrivibile_esce_non_verificabile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache_file"
            cache.write_text("non una cartella", encoding="utf-8")
            with (
                mock.patch.object(cem, "CACHE_DIR", cache),
                mock.patch.object(cem, "_load_state", return_value={}),
                mock.patch.object(cem, "_gather", return_value={"new_candidates": []}),
                mock.patch.object(cem, "_recommendation", return_value=(False, [])),
                mock.patch.object(cem, "_check_network"),
            ):
                esito = cem.main([])
        self.assertEqual(esito, 3)

    def test_launcher_restituiscono_1_e_non_9009(self) -> None:
        # Tutti i launcher, non solo tre: `set "EXIT=9009"` e' un'altra forma
        # con cui il codice non documentato poteva arrivare all'utente.
        percorsi = [ROOT / "strumenti" / nome for nome in (
            "verifica_pc.bat", "diagnostica.bat", "controlli.bat",
            "aggiornamenti.bat", "crea_venv.bat", "pulisci.bat",
            "check_embedding_models.bat",
        )] + [ROOT / "genera_video.bat"]
        for percorso in percorsi:
            with self.subTest(nome=percorso.name):
                sorgente = percorso.read_text(encoding="utf-8")
                self.assertNotIn("exit /b 9009", sorgente)
                self.assertNotIn('set "EXIT=9009"', sorgente)
                self.assertTrue(
                    "exit /b 1" in sorgente or 'set "EXIT=1"' in sorgente,
                    f"{percorso.name}: nessun percorso di uscita con codice 1",
                )

    def test_controlli_bat_non_dice_suite_completa(self) -> None:
        sorgente = (ROOT / "strumenti" / "controlli.bat").read_text(encoding="utf-8")
        self.assertNotIn("la suite completa", sorgente)
        self.assertIn("suite veloce", sorgente)

    def test_controlli_docstring_usa_il_percorso_giusto(self) -> None:
        import controlli

        doc = controlli.__doc__ or ""
        self.assertIn("python src/controlli.py", doc)
        self.assertIn("mancano ruff/mypy", doc)

    def test_ci_ha_un_timeout_per_ogni_job(self) -> None:
        righe = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        ).splitlines()
        inizio_jobs = righe.index("jobs:")
        nomi = [
            r.strip().rstrip(":")
            for r in righe[inizio_jobs + 1 :]
            if re.fullmatch(r"  [A-Za-z][\w-]*:", r)
        ]
        self.assertTrue(nomi)
        for job in nomi:
            with self.subTest(job=job):
                inizio = righe.index(f"  {job}:", inizio_jobs)
                fine = next(
                    (
                        i
                        for i in range(inizio + 1, len(righe))
                        if re.fullmatch(r"  [A-Za-z][\w-]*:", righe[i])
                    ),
                    len(righe),
                )
                blocco = righe[inizio:fine]
                riga_timeout = next(
                    (r.strip() for r in blocco if r.strip().startswith("timeout-minutes:")), None
                )
                assert riga_timeout is not None, f"job {job} senza timeout"
                valore = int(riga_timeout.split(":", 1)[1].strip())
                self.assertTrue(1 <= valore <= 120, f"timeout di {job} fuori intervallo: {valore}")


if __name__ == "__main__":
    unittest.main()
