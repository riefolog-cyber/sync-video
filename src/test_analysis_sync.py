#!/usr/bin/env python3
"""`analysis_sync` chiamabile come funzione: i casi "non verificabile".

Fino al batch 111 l'unico modo di provare il verificatore post-run era un
sottoprocesso: il file eseguiva la verifica all'import e usciva con `sys.exit`.
Ora il flusso sta in `main(argv) -> int`, quindi qui si puntano CACHE e BASE a
una cartella finta e si legge il codice di uscita senza toccare la cache vera
(che la suite usa e che un test non deve rovinare).

Esegui con: python -m unittest test_analysis_sync -v
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import analysis_sync  # noqa: E402


def _cache_con_materiale(base: Path) -> Path:
    """Cache minima ma leggibile: timeline, slide e trascrizione."""
    cache = base / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "timeline_finale.json").write_text(
        '[{"slide": 1, "start": 0.0, "end": 10.0}]', encoding="utf-8"
    )
    (cache / "slides_1.json").write_text('{"slide_texts": ["prova"]}', encoding="utf-8")
    (cache / "transcript_1.json").write_text(
        '{"words_raw": [{"word": "prova", "start": 0.0, "end": 1.0}]}', encoding="utf-8"
    )
    return cache


class TestCodiciDiUscita(unittest.TestCase):
    """2 = non verificabile: i casi in cui la verifica non puo' dire niente."""

    def test_il_modulo_si_importa_senza_eseguire(self) -> None:
        """Il punto del refactor: importare non tocca cache, video o rete."""
        self.assertTrue(callable(analysis_sync.main))

    def test_cache_vuota_non_e_verificabile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            out = io.StringIO()
            with (
                mock.patch.object(analysis_sync, "CACHE", base / ".cache"),
                mock.patch.object(analysis_sync, "BASE", base),
                redirect_stdout(out),
            ):
                codice = analysis_sync.main([])
        self.assertEqual(codice, 2)
        self.assertIn("NON VERIFICABILE", out.getvalue())

    def test_video_mancante_non_e_verificabile(self) -> None:
        """Senza video il controllo dei frame non esiste: 2, non "0/0 coerenti"."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cache = _cache_con_materiale(base)
            with (
                mock.patch.object(analysis_sync, "CACHE", cache),
                mock.patch.object(analysis_sync, "BASE", base),
                redirect_stdout(io.StringIO()),
            ):
                codice = analysis_sync.main([])
        self.assertEqual(codice, 2)

    def test_un_abort_racconta_la_causa_vera(self) -> None:
        """Con `motivo_interruzione` il referto non deve dire "dry-run".

        `_abort` marca SEMPRE `senza_video=True`: guardare quel flag per primo
        faceva dire "e' un --dry-run" a un gate interrotto, nascondendo la
        causa (batch 40).
        """
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cache = base / ".cache"
            cache.mkdir(parents=True)
            (cache / "sync_report.json").write_text(
                '{"motivo_interruzione": "trascrizione_troncata", "senza_video": true}',
                encoding="utf-8",
            )
            out = io.StringIO()
            with (
                mock.patch.object(analysis_sync, "CACHE", cache),
                mock.patch.object(analysis_sync, "BASE", base),
                redirect_stdout(out),
            ):
                codice = analysis_sync.main([])
        self.assertEqual(codice, 2)
        self.assertIn("interrotta", out.getvalue())
        self.assertNotIn("dry-run", out.getvalue())


if __name__ == "__main__":
    unittest.main()
