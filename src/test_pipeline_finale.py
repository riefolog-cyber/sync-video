#!/usr/bin/env python3
"""Test unitari per pipeline_finale (anteprima, dry-run, finalizzazione)."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import pipeline_finale


def _args(**extra: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "output_video": "lezione.mp4",
        "dry_run": True,
        "skip_slides": [],
    }
    base.update(extra)
    return SimpleNamespace(**base)


class TestChiudiDryRun(unittest.TestCase):
    def test_ordine_callback(self) -> None:
        eventi: list[str] = []
        args = _args()
        verdicts: dict[int, str] = {}
        pipeline_finale.chiudi_dry_run(
            args,
            durations=[10.0],
            slide_ids=[1],
            total_duration=10.0,
            verdicts=verdicts,
            quality={},
            floor_report=None,
            anchors={},
            refine=[],
            never_discussed=[],
            coda_senza_parole=None,
            cache_dir=Path("cache"),
            stampa_timing=lambda: eventi.append("timing"),
            avvisa_incertezza=lambda: eventi.append("incertezza"),
            log_plain_summary=lambda *a, **k: eventi.append("riepilogo"),
            pulisci_anteprime=lambda path, items, rev: eventi.append(
                f"pulisci:{len(items)}:{rev.name}"
            ),
            avvisa_verifica=lambda a, modo: eventi.append(f"avvisa:{modo}"),
            rimuovi_timeline=lambda: eventi.append("rimuovi"),
            segna_completata=lambda cd: eventi.append(f"completata:{cd.name}"),
        )
        self.assertEqual(
            eventi,
            [
                "pulisci:0:review",
                "avvisa:--dry-run",
                "timing",
                "incertezza",
                "riepilogo",
                "rimuovi",
                "completata:cache",
            ],
        )


class TestFinalizzaRun(unittest.TestCase):
    def _chiama(
        self, *, items: list[dict[str, object]], evento: list[str]
    ) -> dict[str, object]:
        args = _args(dry_run=False)
        sync_report: dict[str, object] = {
            "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
            "anchors": {"mentions_off": items},
        }
        sync_notes: dict[str, object] = {"anchors": {"mentions_off": items}}

        def salva_report(r: dict[str, object]) -> bool:
            evento.append("report")
            return True

        def scrivi_riepilogo(*a: Any, **k: Any) -> object:
            evento.append("riepilogo")
            return None

        def scrivi_anteprime(
            output: Any, elenco: Any, review: Path
        ) -> None:
            evento.append(f"anteprime:{len(elenco)}:{review.name}")

        def salva_timeline(*a: Any, **k: Any) -> None:
            evento.append("timeline")

        def pulisci_cache(chiavi: set[str]) -> int:
            evento.append(f"cache:{len(chiavi)}")
            return 2

        def log_summary(*a: Any, **k: Any) -> None:
            evento.append("riassunto")

        def segna_completata(cd: Path) -> None:
            evento.append(f"completata:{cd.name}")

        pipeline_finale.finalizza_run(
            args,
            durations=[10.0],
            slide_ids=[1],
            total_duration=10.0,
            sync_report=sync_report,
            sync_notes=sync_notes,
            anteprime=[],
            cache_dir=Path("cache"),
            active_cache_keys={"a"},
            verdicts={},
            quality={},
            repairs=[],
            floor_report=None,
            never_discussed=[],
            coda_senza_parole=None,
            salva_report=salva_report,
            scrivi_riepilogo=scrivi_riepilogo,
            scrivi_anteprime=scrivi_anteprime,
            salva_timeline=salva_timeline,
            pulisci_cache=pulisci_cache,
            log_plain_summary=log_summary,
            segna_completata=segna_completata,
        )
        return sync_report

    def test_senza_dubbi_pulisce_anteprime(self) -> None:
        evento: list[str] = []
        report = self._chiama(items=[], evento=evento)
        self.assertIn("anteprime:0:review", evento)
        self.assertIn("report", evento)
        self.assertIn("timeline", evento)
        self.assertIn("cache:1", evento)
        self.assertIn("completata:cache", evento)
        self.assertLess(evento.index("timeline"), evento.index("cache:1"))
        self.assertNotIn("riepilogo", evento[: evento.index("anteprime:0:review")])
        self.assertIn("segments", report)

    def test_con_dubbi_scrive_anteprime_e_riepilogo(self) -> None:
        evento: list[str] = []
        items: list[dict[str, object]] = [
            {"slide": 1, "mention": 1.0, "declared": 2.0}
        ]
        self._chiama(items=items, evento=evento)
        self.assertIn("anteprime:1:review", evento)
        self.assertIn("riepilogo", evento)
        self.assertLess(evento.index("anteprime:1:review"), evento.index("report"))

    def test_errore_timeline_non_blocca(self) -> None:
        evento: list[str] = []
        args = _args(dry_run=False)
        report: dict[str, object] = {
            "segments": [],
            "anchors": {"mentions_off": []},
        }

        def errore(*a: Any, **k: Any) -> None:
            raise OSError("disco pieno")

        def salva_report(r: dict[str, object]) -> bool:
            evento.append("report")
            return True

        def senza_effetto(*a: Any, **k: Any) -> None:
            return None

        with mock.patch.object(pipeline_finale.log, "warning") as warning:
            pipeline_finale.finalizza_run(
                args,
                durations=[10.0],
                slide_ids=[1],
                total_duration=10.0,
                sync_report=report,
                sync_notes={},
                anteprime=[],
                cache_dir=Path("cache"),
                active_cache_keys=set(),
                verdicts={},
                quality={},
                repairs=[],
                floor_report=None,
                never_discussed=[],
                coda_senza_parole=None,
                salva_report=salva_report,
                scrivi_riepilogo=senza_effetto,
                scrivi_anteprime=senza_effetto,
                salva_timeline=errore,
                pulisci_cache=lambda chiavi: 0,
                log_plain_summary=lambda *a, **k: evento.append("riassunto"),
                segna_completata=lambda cd: evento.append("completata"),
            )
        warning.assert_called_once()
        self.assertIn("riassunto", evento)
        self.assertIn("completata", evento)

    def test_esegui_preview_wrapper(self) -> None:
        eventi: list[str] = []
        args = _args(dry_run=False)
        report: dict[str, object] = {"segments": []}
        notes: dict[str, object] = {"anchors": {}}

        def salva_report(r: dict[str, object]) -> bool:
            eventi.append("report")
            return True

        # Smoke: la funzione accetta callback e chiama il riepilogo.
        pipeline_finale.esegui_preview(
            args,
            durations=[5.0],
            slide_ids=[1],
            total_duration=5.0,
            sync_report=report,
            sync_notes=notes,
            anteprime=[],
            dubbi_annunci=lambda: [{"slide": 1}],
            cache_dir=Path("cache"),
            salva_report=salva_report,
            scrivi_riepilogo=lambda *a, **k: eventi.append("riepilogo"),
            pulisci_anteprime=lambda *a: eventi.append("pulisci"),
            avvisa_verifica=lambda a, modo: eventi.append("avvisa"),
            rimuovi_timeline=lambda: eventi.append("rimuovi"),
            segna_completata=lambda cd: eventi.append("completata"),
        )
        self.assertEqual(
            eventi,
            [
                "report",
                "riepilogo",
                "pulisci",
                "avvisa",
                "rimuovi",
                "completata",
            ],
        )
        self.assertTrue(report["anteprima"])
        anchors = cast("dict[str, object]", notes["anchors"])
        self.assertEqual(anchors["mentions_off"], [{"slide": 1}])


if __name__ == "__main__":
    unittest.main()
