#!/usr/bin/env python3
"""Batch 146: lo snapshot del report precedente e il confronto dei confini.

- lo snapshot `sync_report_precedente.json` e' per cartella di cache, scritto
  in modo atomico una sola volta per run, e si riarma a ogni `main()`;
- `_confronto_confini` non conta i segmenti sporchi come slide in piu' e
  dichiara quando lo snapshot precedente e' il marcatore di una run interrotta;
- l'indice delle lezioni porta la CSP come il riepilogo.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

import lezioni
import main
import pipeline_cache
import riepilogo


class TestSnapshotReportPrecedente(unittest.TestCase):
    def setUp(self) -> None:
        pipeline_cache.resetta_snapshot_report()

    def test_prima_scrittura_conserva_il_report_vecchio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cd = Path(tmp)
            (cd / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 1}]}), encoding="utf-8"
            )
            self.assertTrue(
                pipeline_cache.save_sync_report({"segments": [{"slide": 2}]}, cache_dir=cd)
            )
            precedente = json.loads(
                (cd / "sync_report_precedente.json").read_text(encoding="utf-8")
            )
            attuale = json.loads((cd / "sync_report.json").read_text(encoding="utf-8"))
            self.assertEqual(precedente["segments"], [{"slide": 1}])
            self.assertEqual(attuale["segments"], [{"slide": 2}])
            self.assertEqual(list(cd.glob("*.tmp")), [])

    def test_seconda_scrittura_non_sposta_il_riferimento(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cd = Path(tmp)
            (cd / "sync_report.json").write_text(
                json.dumps({"run": "vecchia"}), encoding="utf-8"
            )
            pipeline_cache.save_sync_report({"run": "nuova-1"}, cache_dir=cd)
            pipeline_cache.save_sync_report({"run": "nuova-2"}, cache_dir=cd)
            precedente = json.loads(
                (cd / "sync_report_precedente.json").read_text(encoding="utf-8")
            )
            attuale = json.loads((cd / "sync_report.json").read_text(encoding="utf-8"))
            self.assertEqual(precedente["run"], "vecchia")
            self.assertEqual(attuale["run"], "nuova-2")

    def test_reset_riarma_per_una_seconda_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cd = Path(tmp)
            (cd / "sync_report.json").write_text(json.dumps({"run": "run-0"}), encoding="utf-8")
            pipeline_cache.save_sync_report({"run": "run-1"}, cache_dir=cd)
            pipeline_cache.resetta_snapshot_report()
            pipeline_cache.save_sync_report({"run": "run-2"}, cache_dir=cd)
            precedente = json.loads(
                (cd / "sync_report_precedente.json").read_text(encoding="utf-8")
            )
            self.assertEqual(precedente["run"], "run-1")

    def test_cache_diverse_hanno_snapshot_indipendenti(self) -> None:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            cartelle = (Path(a), Path(b))
            for cd, nome in zip(cartelle, ("a", "b"), strict=True):
                (cd / "sync_report.json").write_text(
                    json.dumps({"run": nome}), encoding="utf-8"
                )
            pipeline_cache.save_sync_report({"run": "nuova-a"}, cache_dir=cartelle[0])
            pipeline_cache.save_sync_report({"run": "nuova-b"}, cache_dir=cartelle[1])
            for cd, atteso in zip(cartelle, ("a", "b"), strict=True):
                precedente = json.loads(
                    (cd / "sync_report_precedente.json").read_text(encoding="utf-8")
                )
                self.assertEqual(precedente["run"], atteso)

    def test_main_riarma_lo_snapshot_a_ogni_avvio(self) -> None:
        with (
            mock.patch.object(main, "resetta_snapshot_report") as reset,
            mock.patch.object(main._STATO_RUN, "output_path", None, create=True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main.main(["--version"])
        reset.assert_called_once()


def _report_rischio(
    segmenti: Sequence[object], durata: float = 100.0
) -> dict[str, object]:
    return {"segments": list(segmenti), "audio_duration": durata}


class TestConfrontoConfini(unittest.TestCase):
    def _confronta(
        self, attuale: dict[str, object], precedente: dict[str, object], cartella: Path
    ) -> str:
        (cartella / "sync_report_precedente.json").write_text(
            json.dumps(precedente), encoding="utf-8"
        )
        return riepilogo._confronto_confini(attuale, cartella)

    def test_confini_invariati(self) -> None:
        segmenti = [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 60.0}]
        with tempfile.TemporaryDirectory() as tmp:
            testo = self._confronta(_report_rischio(segmenti), _report_rischio(segmenti), Path(tmp))
        self.assertIn("confini invariati", testo)

    def test_confine_spostato_col_massimo(self) -> None:
        attuale = _report_rischio([{"slide": 1, "start": 0.0}, {"slide": 2, "start": 72.0}])
        precedente = _report_rischio([{"slide": 1, "start": 0.0}, {"slide": 2, "start": 60.0}])
        with tempfile.TemporaryDirectory() as tmp:
            testo = self._confronta(attuale, precedente, Path(tmp))
        self.assertIn("1 confine/i spostato/i (max 12.0s)", testo)

    def test_slide_e_durata_cambiate(self) -> None:
        attuale = _report_rischio(
            [
                {"slide": 1, "start": 0.0},
                {"slide": 2, "start": 10.0},
                {"slide": 3, "start": 20.0},
            ],
            durata=107.5,
        )
        precedente = _report_rischio(
            [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 10.0}], durata=100.0
        )
        with tempfile.TemporaryDirectory() as tmp:
            testo = self._confronta(attuale, precedente, Path(tmp))
        self.assertIn("slide 2 -> 3", testo)
        self.assertIn("durata audio +7.5s", testo)

    def test_segmenti_sporchi_non_gonfiano_il_conteggio(self) -> None:
        attuale = _report_rischio(
            [{"slide": 1, "start": 0.0}, {"slide": "x"}, "rotta", None, {"slide": 2, "start": "boh"}]
        )
        precedente = _report_rischio([{"slide": 1, "start": 0.0}])
        with tempfile.TemporaryDirectory() as tmp:
            testo = self._confronta(attuale, precedente, Path(tmp))
        self.assertIn("confini invariati", testo)
        self.assertNotIn("-> 5", testo)

    def test_senza_snapshot_nessuna_nota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                riepilogo._confronto_confini(
                    _report_rischio([{"slide": 1, "start": 0.0}]), Path(tmp)
                ),
                "",
            )

    def test_snapshot_marcatore_di_abort_lo_dichiara(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            testo = self._confronta(
                _report_rischio([{"slide": 1, "start": 0.0}]),
                {"motivo_interruzione": "trascrizione_troncata", "senza_video": True},
                Path(tmp),
            )
        self.assertIn("era interrotta (trascrizione_troncata)", testo)
        self.assertNotIn("confini invariati", testo)

    def test_snapshot_marcatore_senza_motivo_niente_parentesi_vuote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            testo = self._confronta(
                _report_rischio([{"slide": 1, "start": 0.0}]),
                {"senza_video": True},
                Path(tmp),
            )
        self.assertTrue(testo.startswith("Nessun confronto con la run precedente"))
        self.assertNotIn("()", testo)


class TestIndiceLezioniCsp(unittest.TestCase):
    def test_l_indice_porta_la_stessa_csp_del_riepilogo(self) -> None:
        pagina = lezioni.indice_html(Path("."))
        self.assertIn('http-equiv="Content-Security-Policy"', pagina)
        self.assertIn("default-src 'none'", pagina)
        self.assertIn("style-src 'unsafe-inline'", pagina)
        self.assertNotIn("<script", pagina.lower())


if __name__ == "__main__":
    unittest.main()
