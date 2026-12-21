#!/usr/bin/env python3
"""Batch 132: avvio rapido per i comandi di informazione, tema anche negli
strumenti, scanner robusto.

- fast-path di `--version` / `--help`: la risposta esce PRIMA degli import
  pesanti (numpy, PIL, PyMuPDF, OCR, moviepy) e senza avviare pip;
- `config` non importa piu' tqdm ne' importlib.metadata all'avvio: la barra
  di progresso si carica al primo uso, col fallback testuale invariato;
- `verifica_pc` e `diagnostica` usano la riga di sezione del tema; gli stati
  si colorano solo su terminale (mai nel bundle diagnostico).
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import config
import diagnostica
import ui
import verifica_pc

RADICE = Path(__file__).resolve().parent.parent

_MODULI_PESANTI = ("numpy", "PIL", "pymupdf", "ocr", "moviepy")


def _esegui_come_programma(arg: str) -> tuple[int, str, str]:
    """Lancia main.py come `__main__` con un solo argomento, in un processo nuovo.

    Ritorna (exit code, stdout, stderr); stdout finisce con ``PESANTI=...``.
    """
    codice = (
        "import runpy, sys\n"
        "sys.path.insert(0, 'src')\n"
        f"sys.argv = ['main.py', {arg!r}]\n"
        "try:\n"
        "    runpy.run_path('src/main.py', run_name='__main__')\n"
        "except SystemExit as e:\n"
        "    if e.code not in (0, None):\n"
        "        print('EXIT', e.code)\n"
        "        sys.exit(3)\n"
        f"pesanti = [m for m in {_MODULI_PESANTI!r} if m in sys.modules]\n"
        "print('PESANTI=' + ','.join(pesanti))\n"
        "sys.exit(1 if pesanti else 0)\n"
    )
    esito = subprocess.run(
        [sys.executable, "-c", codice],
        cwd=str(RADICE),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return esito.returncode, esito.stdout, esito.stderr


class TestFastPathInfo(unittest.TestCase):
    def test_version_esce_senza_moduli_pesanti(self) -> None:
        codice, out, err = _esegui_come_programma("--version")
        self.assertEqual(codice, 0, f"stderr: {err}")
        self.assertIn("PESANTI=\n", out.replace("\r\n", "\n"))
        self.assertTrue(out.splitlines()[0].strip(), "la versione deve essere stampata")

    def test_help_esce_senza_moduli_pesanti(self) -> None:
        codice, out, err = _esegui_come_programma("--help")
        self.assertEqual(codice, 0, f"stderr: {err}")
        self.assertIn("usage", out)
        self.assertIn("PESANTI=\n", out.replace("\r\n", "\n"))


class TestConfigSenzaImportPigri(unittest.TestCase):
    def test_import_config_non_carica_tqdm_ne_metadata(self) -> None:
        codice = (
            "import sys\n"
            "sys.path.insert(0, 'src')\n"
            "import config\n"
            "print('tqdm=' + str('tqdm' in sys.modules))\n"
            "print('metadata=' + str('importlib.metadata' in sys.modules))\n"
        )
        esito = subprocess.run(
            [sys.executable, "-c", codice],
            cwd=str(RADICE),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(esito.returncode, 0, f"stderr: {esito.stderr}")
        self.assertIn("tqdm=False", esito.stdout)
        self.assertIn("metadata=False", esito.stdout)

    def test_tqdm_fallback_testuale_se_manca_la_libreria(self) -> None:
        with mock.patch.dict(sys.modules, {"tqdm": None}), self.assertLogs("slide2video", level="INFO"):
            self.assertEqual(list(config.tqdm([1, 2, 3], desc="prova", total=3)), [1, 2, 3])

    def test_tqdm_usa_la_libreria_quando_c_e(self) -> None:
        finto = types.ModuleType("tqdm")
        chiamate: list[tuple[Any, str, dict[str, Any]]] = []

        def _finto_tqdm(iterable: Any, desc: str = "", **kwargs: Any) -> Any:
            chiamate.append((list(iterable), desc, kwargs))
            return iter([1, 2])

        finto.tqdm = _finto_tqdm  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"tqdm": finto}):
            self.assertEqual(list(config.tqdm([1, 2], desc="d")), [1, 2])
        self.assertEqual(chiamate[0][1], "d")


def _prova_vuota(_r: verifica_pc.Relazione) -> None:
    return


class TestIntestazioniColTema(unittest.TestCase):
    def test_verifica_pc_usa_la_riga_di_sezione(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch.object(verifica_pc, "_prove", return_value=[(_prova_vuota, ())]),
            contextlib.redirect_stdout(buf),
        ):
            verifica_pc.main()
        righe = buf.getvalue().splitlines()
        self.assertTrue(
            any(r.startswith("── SYNC VIDEO - verifica del computer ─") for r in righe),
            f"intestazione mancante: {righe[:3]}",
        )
        self.assertTrue(any(set(r) == {"─"} and len(r) == 74 for r in righe))

    def test_stati_colorati_solo_su_terminale(self) -> None:
        rep = verifica_pc.Relazione()
        rep.aggiungi(verifica_pc.Esito("A", verifica_pc.OK, "va bene"))
        rep.aggiungi(verifica_pc.Esito("B", verifica_pc.AVV, "da vedere"))
        rep.aggiungi(verifica_pc.Esito("C", verifica_pc.KO, "rotto", "rimedio"))

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            verifica_pc._stampa(rep)
        self.assertNotIn("\033", buf.getvalue(), "senza terminale niente ANSI")

        with mock.patch.object(ui, "colori_attivi", return_value=True):
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                verifica_pc._stampa(rep)
        testo = buf2.getvalue()
        self.assertIn(ui.VERDE + "[ ok ]", testo)
        self.assertIn(ui.GIALLO + "[avv]", testo)
        self.assertIn(ui.ROSSO + "[ KO ]", testo)

    def test_diagnostica_usa_la_riga_di_sezione(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch.object(diagnostica, "scrivi_bundle", return_value=Path("x.zip")),
            contextlib.redirect_stdout(buf),
        ):
            self.assertEqual(diagnostica.main(), 0)
        testo = buf.getvalue()
        self.assertIn("── DIAGNOSTICA ", testo)
        self.assertIn("─" * 72, testo)


if __name__ == "__main__":
    unittest.main()
