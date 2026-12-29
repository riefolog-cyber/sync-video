#!/usr/bin/env python3
"""Test di ``--elenca-lezioni``: elenco delle cartelle create con --lezione."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import lezioni
import main


class TestElencoLezioni(unittest.TestCase):
    def test_cartella_assente(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lezioni.elenca(Path(tmp)), [])
            testo = lezioni.formatta_elenco(Path(tmp))
        self.assertIn("Nessuna lezione", testo)
        self.assertIn("--lezione NOME", testo)

    def test_elenca_video_riepilogo_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            radice = base / "lezioni"
            (radice / "storia" / ".cache").mkdir(parents=True)
            (radice / "storia" / "video_finale.mp4").write_bytes(b"v")
            (radice / "storia" / "riepilogo.html").write_text("x", encoding="utf-8")
            (radice / "storia" / ".cache" / "sync_report.json").write_text(
                "{}", encoding="utf-8"
            )
            (radice / "prova").mkdir()
            (radice / "prova" / "lezione.mp4").write_bytes(b"v")
            (radice / ".nascosta").mkdir()
            (radice / "file.txt").write_text("x", encoding="utf-8")
            voci = lezioni.elenca(base)
        self.assertEqual([v.nome for v in voci], ["prova", "storia"])
        prova, storia = voci
        self.assertEqual(prova.video, "lezione.mp4")
        self.assertFalse(prova.riepilogo)
        self.assertFalse(prova.report)
        self.assertEqual(storia.video, "video_finale.mp4")
        self.assertTrue(storia.riepilogo)
        self.assertTrue(storia.report)

    def test_video_precedente_ignorato(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cartella = base / "lezioni" / "storia"
            cartella.mkdir(parents=True)
            (cartella / "video_finale (precedente).mp4").write_bytes(b"v")
            voci = lezioni.elenca(base)
        self.assertEqual(len(voci), 1)
        self.assertIsNone(voci[0].video)

    def test_formatta_elenco_tabella(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "lezioni" / "storia").mkdir(parents=True)
            (base / "lezioni" / "storia" / "video_finale.mp4").write_bytes(b"v")
            (base / "lezioni" / "prova").mkdir()
            testo = lezioni.formatta_elenco(base)
        self.assertIn("LEZIONI", testo)
        self.assertIn("LEZIONE", testo)
        self.assertIn("storia", testo)
        self.assertIn("prova", testo)
        self.assertIn("2 lezione/i", testo)
        self.assertIn("si", testo)


class TestStatoRiepilogoJson(unittest.TestCase):
    """--ripresa distingue riepilogo.json mancante da illeggibile."""

    def test_assente_rotto_e_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for nome in ("senza", "rotto", "buono"):
                (base / "lezioni" / nome).mkdir(parents=True)
            (base / "lezioni" / "rotto" / "riepilogo.json").write_text(
                "{non-json", encoding="utf-8"
            )
            (base / "lezioni" / "buono" / "riepilogo.json").write_text(
                json.dumps({"stato": "video_pronto", "da_guardare": []}),
                encoding="utf-8",
            )
            voci = {v.nome: v for v in lezioni.elenca(base)}
        self.assertEqual(voci["senza"].riepilogo_json, "assente")
        self.assertEqual(voci["rotto"].riepilogo_json, "rotto")
        self.assertEqual(voci["buono"].riepilogo_json, "ok")


class TestIndiceLezioni(unittest.TestCase):
    def test_comando_rigenera_la_pagina(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cartella = base / "lezioni" / "storia"
            cartella.mkdir(parents=True)
            (cartella / "video_finale.mp4").write_bytes(b"v")
            with (
                mock.patch.object(config, "BASE_DIR", base),
                mock.patch.object(main, "BASE_DIR", base),
                mock.patch.object(
                    main, "bootstrap", side_effect=AssertionError("bootstrap non deve partire")
                ),
                self.assertRaises(SystemExit) as esito,
            ):
                main.main(["--indice-lezioni"])
            pagina = (base / "lezioni" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(esito.exception.code, 0)
        self.assertIn("storia", pagina)

    def test_senza_cartella_lezioni_esce_uno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with (
                mock.patch.object(config, "BASE_DIR", base),
                mock.patch.object(main, "BASE_DIR", base),
                self.assertRaises(SystemExit) as esito,
            ):
                main.main(["--indice-lezioni"])
        self.assertEqual(esito.exception.code, 1)


class TestConfrontoNellIndice(unittest.TestCase):
    """L'indice dice se un confine si e' mosso rispetto alla run precedente."""

    def _indice(self, base: Path, vecchio: dict[str, object] | None) -> str:
        cartella = base / "lezioni" / "storia"
        cache = cartella / ".cache"
        cache.mkdir(parents=True)
        (cache / "sync_report.json").write_text(
            json.dumps({"segments": [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 72.0}]}),
            encoding="utf-8",
        )
        if vecchio is not None:
            (cache / "sync_report_precedente.json").write_text(
                json.dumps(vecchio), encoding="utf-8"
            )
        return lezioni.indice_html(base)

    def test_confine_spostato_col_massimo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pagina = self._indice(
                Path(tmp),
                {"segments": [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 60.0}]},
            )
        self.assertIn("Rispetto alla run precedente:", pagina)
        self.assertIn("1 confine spostato (max 12.0s)", pagina)

    def test_confini_invariati_e_slide_in_piu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pagina = self._indice(
                Path(tmp), {"segments": [{"slide": 1, "start": 0.0}]}
            )
        self.assertIn("confini invariati, slide 1 -&gt; 2", pagina)

    def test_snapshot_di_abort_non_e_un_confronto(self) -> None:
        casi: list[dict[str, object]] = [
            {"segments": []},
            {"motivo_interruzione": "disco"},
        ]
        for vecchio in casi:
            with tempfile.TemporaryDirectory() as tmp:
                pagina = self._indice(Path(tmp), vecchio)
            self.assertNotIn("Rispetto alla run precedente", pagina)

    def test_senza_snapshot_nessuna_riga(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pagina = self._indice(Path(tmp), None)
        self.assertNotIn("Rispetto alla run precedente", pagina)

    def test_a_240px_la_griglia_e_una_colonna(self) -> None:
        # `minmax(250px, 1fr)` non scende sotto i 250px: a 240px la scheda
        # sbordava di 25px e la pagina scorreva di lato (visto nel browser).
        pagina = lezioni.indice_html(Path("."))
        self.assertIn("@media (max-width: 520px)", pagina)
        self.assertIn(".lezioni { grid-template-columns: 1fr; }", pagina)

    def test_cambio_di_numero_slide_compare_in_console(self) -> None:
        # "confini invariati, slide 2 -> 1": nessun confine si e' mosso ma una
        # slide e' sparita. Con il filtro sul prefisso la riga non usciva.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "lezioni" / "storia" / ".cache"
            cache.mkdir(parents=True)
            (cache / "sync_report.json").write_text(
                json.dumps({"segments": [{"slide": 1, "start": 0.0}]}), encoding="utf-8"
            )
            (cache / "sync_report_precedente.json").write_text(
                json.dumps(
                    {"segments": [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 60.0}]}
                ),
                encoding="utf-8",
            )
            testo = lezioni.formatta_elenco(base)
        self.assertIn("storia: confini invariati, slide 2 -> 1", testo)

    def test_elenco_console_mostra_solo_i_confini_mossi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._indice(
                base,
                {"segments": [{"slide": 1, "start": 0.0}, {"slide": 2, "start": 60.0}]},
            )
            (base / "lezioni" / "prova").mkdir()
            testo = lezioni.formatta_elenco(base)
        self.assertIn("storia: 1 confine spostato (max 12.0s)", testo)
        self.assertNotIn("prova:", testo)


class TestCliElencaLezioni(unittest.TestCase):
    def test_flag_parser(self) -> None:
        args = config.parse_args(["--elenca-lezioni"])
        self.assertTrue(args.elenca_lezioni)
        self.assertIn("--elenca-lezioni", config.build_parser().format_help())

    def test_clean_cache_non_si_combina(self) -> None:
        with self.assertRaises(SystemExit) as esito:
            config.parse_args(["--clean-cache", "--elenca-lezioni"])
        self.assertEqual(esito.exception.code, 2)

    def test_main_elenca_senza_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "lezioni" / "storia").mkdir(parents=True)
            buf = io.StringIO()
            with (
                mock.patch.object(config, "BASE_DIR", base),
                mock.patch.object(main, "BASE_DIR", base),
                mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                mock.patch.object(
                    main,
                    "bootstrap",
                    side_effect=AssertionError("bootstrap non deve partire"),
                ),
                contextlib.redirect_stdout(buf),
            ):
                main.main(["--elenca-lezioni"])
            testo = buf.getvalue()
        self.assertIn("LEZIONI", testo)
        self.assertIn("storia", testo)

    def test_fastpath_senza_moduli_pesanti(self) -> None:
        codice = (
            "import runpy, sys\n"
            "sys.path.insert(0, 'src')\n"
            "sys.argv = ['main.py', '--elenca-lezioni']\n"
            "try:\n"
            "    runpy.run_path('src/main.py', run_name='__main__')\n"
            "except SystemExit as e:\n"
            "    if e.code not in (0, None):\n"
            "        raise\n"
            "pesanti = [m for m in ('numpy', 'PIL', 'moviepy') if m in sys.modules]\n"
            "print('PESANTI=' + ','.join(pesanti))\n"
            "sys.exit(1 if pesanti else 0)\n"
        )
        radice = Path(__file__).resolve().parent.parent
        esito = subprocess.run(
            [sys.executable, "-c", codice],
            cwd=str(radice),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        self.assertEqual(esito.returncode, 0, f"stderr: {esito.stderr}")
        self.assertIn("PESANTI=", esito.stdout)
        self.assertIn("LEZIONI", esito.stdout)


if __name__ == "__main__":
    unittest.main()
