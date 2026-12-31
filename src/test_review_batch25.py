#!/usr/bin/env python3
"""Regressioni della revisione batch 25.

Ottava revisione: regressioni dei capitoli, report costante, blocco run,
script A/B e robustezza CI.

Esegui con: python -m unittest test_review_batch25 -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import main
from aiuti_test import isola_cache_di_main

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"




class TestReportEBlocco(unittest.TestCase):
    def setUp(self) -> None:
        # `_STATO_RUN` e' uno stato di PROCESSO: porta l'output dell'ultima run fatta
        # nello stesso interprete. Un test che abortisce dopo un altro scriveva
        # `riepilogo.html` accanto al video di quel test (spesso in una cartella
        # temporanea gia' cancellata, che veniva ricreata).
        super().setUp()
        cartella = tempfile.TemporaryDirectory()
        self.addCleanup(cartella.cleanup)
        patch = mock.patch.object(
            main._STATO_RUN, "output_path", Path(cartella.name) / "video_finale.mp4", create=True
        )
        patch.start()
        self.addCleanup(patch.stop)

    def test_report_riscritto_anche_senza_dubbi(self) -> None:
        testo = (ROOT / "src" / "pipeline_finale.py").read_text(encoding="utf-8")
        # La timeline finale viene riscritta in mezzo: importa che il report
        # sia salvato PRIMA della pulizia cache, non che siano righe contigue.
        self.assertLess(
            testo.index("salva_report(sync_report)"),
            testo.index("pulisci_cache(active_cache_keys)"),
        )

    def test_abort_prima_render_marca_report(self) -> None:
        isola_cache_di_main(self)
        # Il controllo sul testo sorgente non provava nulla: si esercita la
        # funzione, che deve salvare il report marcato prima di uscire.
        report: dict[str, object] = {"segments": []}
        with (
            mock.patch.object(main, "_save_sync_report") as salvataggio,
            self.assertRaises(SystemExit) as esito,
        ):
            main._abort_senza_video(report, "test")
        self.assertEqual(esito.exception.code, 1)
        self.assertIs(report["senza_video"], True)
        salvataggio.assert_called_once_with(report)

    def test_blocco_rilasciato_dal_wrapper(self) -> None:
        # Un'eccezione trattenuta dal chiamante non deve lasciare il blocco:
        # il wrapper lo rilascia in finally, anche senza __del__.
        blocco = mock.Mock()

        def impl_con_blocco(_argv: object) -> None:
            # _main_impl assegna il blocco allo stato del thread prima di
            # sollevare: e' cio' che il finally del wrapper deve rilasciare.
            main._STATO_RUN.blocco = blocco
            raise RuntimeError("boom")

        with (
            mock.patch.object(main, "_main_impl", side_effect=impl_con_blocco),
            self.assertRaises(RuntimeError),
        ):
            main.main([])
        blocco.release.assert_called_once_with()

    def test_dry_run_pulisce_anteprime(self) -> None:
        testo = (ROOT / "src" / "pipeline_finale.py").read_text(encoding="utf-8")
        self.assertIn("pulisci_anteprime(args.output_video, [], cache_dir / \"review\")", testo)


class TestScriptERobustezza(unittest.TestCase):
    def test_worker_embeda_slide_e_blocchi(self) -> None:
        # Il vecchio test cercava l'espressione letterale nel sorgente: spostarla
        # in una helper o cambiarla in silenzio lo lasciava verde. Ora si
        # esegue il worker e si conta il numero di vettori prodotti.
        sys.path.insert(0, str(SCRIPTS))
        import _embed_candidate_worker as worker

        class Modello:
            model_name = "modello"

            def embed(self, testi: list[str], batch_size: int) -> list[list[float]]:
                visti.append(list(testi))
                return [[1.0, 0.0] for _ in testi]

        visti: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            testi = base / "texts.json"
            testi.write_text(
                json.dumps({"slides": ["uno", "due"], "blocks": ["tre", "quattro"]}),
                encoding="utf-8",
            )
            out = base / "emb.npy"
            with (
                mock.patch.object(sys, "argv", ["worker", str(testi), "modello", str(base), str(out), "16"]),
                mock.patch("fastembed.TextEmbedding", return_value=Modello()),
            ):
                esito = worker.main()
            self.assertEqual(esito, 0)
            self.assertEqual(np.load(out).shape[0], 4)
        self.assertEqual(visti, [["uno", "due", "tre", "quattro"]])

    def test_confronto_rifiuta_vettori_diversi(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        import check_fastembed_upgrade as ab

        with self.assertRaises(ValueError):
            ab.compare(np.ones((3, 2)), np.ones((2, 2)), n_slides=1)

    def test_analysis_sync_video_mancante_esce_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "timeline_finale.json").write_text("[]", encoding="utf-8")
            (base / "slides_finte.json").write_text(
                json.dumps({"slide_texts": ["una slide"]}), encoding="utf-8"
            )
            (base / "transcript_finta.json").write_text(
                json.dumps({"words_raw": [{"word": "ciao", "start": 0.0}]}), encoding="utf-8"
            )
            ambiente = {
                **dict(__import__("os").environ),
                "SYNC_VIDEO_CACHE_DIR": tmp,
            }
            esito = subprocess.run(
                [sys.executable, str(SCRIPTS / "analysis_sync.py"), "--video", str(Path(tmp) / "assente.mp4")],
                capture_output=True,
                text=True,
                env=ambiente,
                cwd=ROOT / "src",
            )
            self.assertEqual(esito.returncode, 2)
            self.assertIn("--video", esito.stderr)

    def test_ci_controlla_ffmpeg_e_tag_unico(self) -> None:
        testo = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("ffmpeg -version", testo)
        self.assertIn("GITHUB_RUN_ATTEMPT", testo)


if __name__ == "__main__":
    unittest.main()
