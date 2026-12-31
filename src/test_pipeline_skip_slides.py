#!/usr/bin/env python3
"""Test del filtro --skip-slides estratto in pipeline_skip_slides."""

from __future__ import annotations

import unittest

import pipeline_skip_slides as skip


class TestApplicaSkipSlides(unittest.TestCase):
    def _call(
        self,
        skip_slides: str,
        skip_set: set[int],
        slide_ids: list[int] | None = None,
        slide_files: list[str] | None = None,
        total_slides: int = 3,
        durations: list[float] | None = None,
        total_duration: float = 60.0,
        verdicts: dict[int, str] | None = None,
        sync_report: dict[str, object] | None = None,
    ) -> tuple[list[int], list[str], dict[int, str], dict[str, object]]:
        slide_ids = [1, 2, 3] if slide_ids is None else slide_ids
        slide_files = ["s1.png", "s2.png", "s3.png"] if slide_files is None else slide_files
        durations = [10.0, 20.0, 30.0] if durations is None else durations
        verdicts = {} if verdicts is None else verdicts
        sync_report = {"segments": [{"slide": 99}]} if sync_report is None else sync_report
        file_out = skip.applica_skip_slides(
            skip_slides,
            skip_set,
            slide_ids,
            slide_files,
            total_slides,
            durations,
            total_duration,
            verdicts,
            sync_report,
        )
        return slide_ids, file_out, verdicts, sync_report

    def test_slide_saltata_mostra_la_precedente(self) -> None:
        verdicts = {0: "coerente", 1: "disallineata", 2: "incerto"}
        with self.assertLogs("slide2video", level="INFO") as logs:
            ids, files, ver, report = self._call("2", {2}, verdicts=verdicts)
        self.assertEqual(ids, [1, 1, 3])
        self.assertEqual(files, ["s1.png", "s1.png", "s3.png"])
        self.assertEqual(ver, {0: "coerente", 2: "incerto"})
        segments = report["segments"]
        self.assertIsInstance(segments, list)
        assert isinstance(segments, list)
        self.assertEqual([s["slide"] for s in segments], [1, 1, 3])
        self.assertEqual([s["start"] for s in segments], [0.0, 10.0, 30.0])
        self.assertNotIn("verdict", segments[1])
        self.assertIn("2->1", "\n".join(logs.output))

    def test_prima_slide_saltata_mostra_la_successiva(self) -> None:
        with self.assertLogs("slide2video", level="INFO") as logs:
            ids, files, _, report = self._call("1", {1})
        self.assertEqual(ids, [2, 2, 3])
        self.assertEqual(files, ["s2.png", "s2.png", "s3.png"])
        self.assertIn("1->2", "\n".join(logs.output))
        segments = report["segments"]
        assert isinstance(segments, list)
        self.assertEqual([s["slide"] for s in segments], [2, 2, 3])

    def test_token_non_validi_avvisa_e_applica_i_validi(self) -> None:
        with self.assertLogs("slide2video", level="INFO") as logs:
            ids, files, _, _ = self._call("2,abc", {2})
        testo = "\n".join(logs.output)
        self.assertIn("Token non validi", testo)
        self.assertIn("'abc'", testo)
        self.assertEqual(ids, [1, 1, 3])
        self.assertEqual(files, ["s1.png", "s1.png", "s3.png"])

    def test_token_cifre_unicode_non_valido(self) -> None:
        # `str.isdigit()` accetta "²", ma int("²") solleva ValueError.
        self.assertEqual(skip.insieme_skip("2,²,3"), {2, 3})
        with self.assertLogs("slide2video", level="INFO") as logs:
            ids, _, _, _ = self._call("2,²", {2})
        testo = "\n".join(logs.output)
        self.assertIn("Token non validi", testo)
        self.assertIn("'²'", testo)
        self.assertEqual(ids, [1, 1, 3])

    def test_senza_slide_saltate_non_cambia_nulla(self) -> None:
        report: dict[str, object] = {"segments": [{"slide": 99}]}
        ids, files, ver, out = self._call("99", set(), sync_report=report)
        self.assertEqual(ids, [1, 2, 3])
        self.assertEqual(files, ["s1.png", "s2.png", "s3.png"])
        self.assertEqual(ver, {})
        self.assertIs(out["segments"], report["segments"])

    def test_tutte_le_slide_saltate_restano_se_stesse(self) -> None:
        verdicts = {0: "coerente", 1: "coerente"}
        with self.assertLogs("slide2video", level="INFO"):
            ids, files, ver, _ = self._call(
                "1,2", {1, 2}, slide_ids=[1, 2], slide_files=["s1.png", "s2.png"],
                total_slides=2, durations=[10.0, 20.0], total_duration=30.0,
                verdicts=verdicts,
            )
        self.assertEqual(ids, [1, 2])
        self.assertEqual(files, ["s1.png", "s2.png"])
        self.assertEqual(ver, {})


if __name__ == "__main__":
    unittest.main()
