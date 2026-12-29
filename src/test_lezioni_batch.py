#!/usr/bin/env python3
"""Test di ``--tutte-le-lezioni``: blocco su tutte le cartelle di lezioni/. """

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import lezioni_batch
import main
import ui


def _base_con_lezioni(tmp: str, nomi: tuple[str, ...]) -> Path:
    base = Path(tmp)
    for nome in nomi:
        (base / "lezioni" / nome).mkdir(parents=True)
    return base


class TestParseTutteLeLezioni(unittest.TestCase):
    def test_flag_parser_e_aiuto(self) -> None:
        args = config.parse_args(["--tutte-le-lezioni"])
        self.assertTrue(args.tutte_le_lezioni)
        self.assertIsNone(args.lezione_dir)
        self.assertIn("--tutte-le-lezioni", config.build_parser().format_help())

    def test_conflitti_rifiutati(self) -> None:
        for argv in (
            ["--tutte-le-lezioni", "--lezione", "storia"],
            ["--tutte-le-lezioni", "--elenca-lezioni"],
            ["--tutte-le-lezioni", "--clean-cache"],
            ["--tutte-le-lezioni", "--review"],
            ["--tutte-le-lezioni", "--solo-riepilogo"],
            ["--tutte-le-lezioni", "--solo-accessori"],
            ["--tutte-le-lezioni", "--output", "x.mp4"],
            ["--tutte-le-lezioni", "--log-file", "log.txt"],
        ):
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as tmp:
                with (
                    mock.patch.object(config, "BASE_DIR", Path(tmp)),
                    self.assertRaises(SystemExit) as esito,
                ):
                    config.parse_args(argv)
                self.assertEqual(esito.exception.code, 2)

    def test_dry_run_si_combina(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(config, "BASE_DIR", Path(tmp)),
        ):
            args = config.parse_args(["--tutte-le-lezioni", "--dry-run"])
        self.assertTrue(args.tutte_le_lezioni)
        self.assertTrue(args.dry_run)

    def test_ripresa_con_il_blocco_e_accettata(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(config, "BASE_DIR", Path(tmp)),
        ):
            args = config.parse_args(["--tutte-le-lezioni", "--ripresa"])
            self.assertTrue(args.ripresa_lezioni)
            self.assertTrue(config.parse_args(["--tutte-le-lezioni", "--resume"]).ripresa_lezioni)

    def test_ripresa_da_sola_e_rifiutata(self) -> None:
        with self.assertRaises(SystemExit) as esito:
            config.parse_args(["--ripresa"])
        self.assertEqual(esito.exception.code, 2)

    def test_senza_flag_blocco_toglie_solo_il_flag(self) -> None:
        self.assertEqual(
            lezioni_batch.senza_flag_blocco(["--tutte-le-lezioni", "--dry-run", "--debug"]),
            ["--dry-run", "--debug"],
        )


class TestMotivoEFormato(unittest.TestCase):
    def test_formatta_tempo(self) -> None:
        self.assertEqual(lezioni_batch.formatta_tempo(3.24), "3.2s")
        self.assertEqual(lezioni_batch.formatta_tempo(125.0), "2m05s")
        # Confine con i minuti: 59.96 arrotondava a "60.0s".
        self.assertEqual(lezioni_batch.formatta_tempo(59.96), "1m00s")
        self.assertEqual(lezioni_batch.formatta_tempo(59.94), "59.9s")
        self.assertEqual(len(lezioni_batch.formatta_tempo(99999.0)), 8)

    def test_motivo_da_log(self) -> None:
        self.assertEqual(lezioni_batch._motivo([], 0), "")
        self.assertEqual(lezioni_batch._motivo([], 3), "codice di uscita 3")
        self.assertEqual(
            lezioni_batch._motivo(["INFO | x", "ERROR | Nessun report da leggere"], 1),
            "Nessun report da leggere",
        )
        self.assertEqual(
            lezioni_batch._motivo(["banner", "❌ file mancante. "], 1),
            "file mancante",
        )
        self.assertEqual(
            lezioni_batch._motivo(["Traceback (most recent call last):"], 1),
            "errore non gestito (traceback)",
        )

    def test_tabella_faro_larghezza_e_colonne(self) -> None:
        esiti = [
            lezioni_batch.EsitoLezione("alfa", "ok", 12.34, ""),
            lezioni_batch.EsitoLezione(
                "beta", "errore", 75.0, "Nessun report da leggere in questa cartella lunghissima"
            ),
        ]
        with mock.patch.object(ui, "colori_attivi", return_value=False):
            testo = lezioni_batch.formatta_riepilogo(esiti)
        righe = testo.splitlines()
        self.assertIn("TUTTE LE LEZIONI", righe[0])
        riquadro = [r for r in righe if r.startswith(("╔", "║", "╠", "╚"))]
        self.assertTrue(riquadro[0].startswith("╔") and riquadro[0].endswith("╗"))
        self.assertTrue(riquadro[-1].startswith("╚") and riquadro[-1].endswith("╝"))
        for riga in riquadro:
            self.assertEqual(ui.larghezza_visibile(riga), ui.LARGHEZZA)
        self.assertIn("LEZIONE", testo)
        self.assertIn("TEMPO", testo)
        self.assertIn("MOTIVO", testo)
        self.assertIn("alfa", testo)
        self.assertIn("12.3s", testo)
        self.assertIn("1m15s", testo)
        self.assertIn("Nessun report da leggere", testo)
        self.assertIn("1 riuscite, 1 con errore", testo)

    def test_tabella_vuota(self) -> None:
        testo = lezioni_batch.formatta_riepilogo([])
        self.assertIn("Nessuna lezione", testo)
        self.assertIn("--lezione NOME", testo)


class TestEseguiTutte(unittest.TestCase):
    def test_salta_la_lezione_fallita_e_continua(self) -> None:
        chiamate: list[tuple[list[str], Path]] = []

        def runner(
            comando: list[str], cwd: Path, emetti: object
        ) -> tuple[int, list[str]]:
            chiamate.append((comando, cwd))
            nome = comando[comando.index("--lezione") + 1]
            if nome == "beta":
                return 1, ["INFO | inizio", "ERROR | Nessun report nella cartella"]
            if nome == "gamma":
                raise OSError("avvio negato")
            return 0, []

        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ("gamma", "alfa", "beta"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(
                    base, ["--tutte-le-lezioni", "--dry-run"], runner=runner
                )
            testo = buf.getvalue()

        self.assertEqual(codice, 1)
        self.assertEqual(
            [c[0][c[0].index("--lezione") + 1] for c in chiamate],
            ["alfa", "beta", "gamma"],
        )
        for comando, cwd in chiamate:
            self.assertEqual(comando[:4], [sys.executable, comando[1], "--lezione", comando[3]])
            self.assertEqual(comando[-1], "--dry-run")
            self.assertNotIn("--tutte-le-lezioni", comando)
            self.assertEqual(cwd, base)
        self.assertIn("alfa", testo)
        self.assertIn("beta", testo)
        self.assertIn("gamma", testo)
        self.assertIn("ok", testo)
        self.assertIn("errore", testo)
        self.assertIn("Nessun report nella", testo)
        self.assertIn("avvio non riuscito: avvio", testo)
        self.assertIn("1 riuscite, 2 con errore", testo)

    def test_tutte_riuscite_codice_zero(self) -> None:
        def runner(
            comando: list[str], cwd: Path, emetti: object
        ) -> tuple[int, list[str]]:
            return 0, []

        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ("alfa", "beta"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(base, [], runner=runner)
        self.assertEqual(codice, 0)
        self.assertIn("2 riuscite, 0 con errore", buf.getvalue())

    def test_ripresa_salta_solo_le_lezioni_veramente_pronte(self) -> None:
        chiamate: list[str] = []

        def runner(comando: list[str], cwd: Path, emetti: object) -> tuple[int, list[str]]:
            chiamate.append(comando[comando.index("--lezione") + 1])
            return 0, []

        def _lezione(base: Path, nome: str, stato: str) -> None:
            cartella = base / "lezioni" / nome
            cartella.mkdir(parents=True)
            (cartella / "video_finale.mp4").write_bytes(b"video")
            (cartella / "riepilogo.html").write_text("<html></html>", encoding="utf-8")
            (cartella / "riepilogo.json").write_text(
                json.dumps({"stato": stato, "da_guardare": []}), encoding="utf-8"
            )

        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ())
            _lezione(base, "pronta", "video_pronto")
            _lezione(base, "rotta", "interrotta")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(
                    base, ["--tutte-le-lezioni", "--ripresa"], runner=runner
                )
        self.assertEqual(codice, 0)
        # La lezione con video vecchio ma ultimo stato "interrotta" viene
        # rilanciata: non è pronta.
        self.assertEqual(chiamate, ["rotta"])
        self.assertIn("già pronta", buf.getvalue())

    def test_ripresa_con_riepilogo_json_mancante(self) -> None:
        # Una lezione vecchia senza riepilogo.json non ha esito: se video e
        # riepilogo HTML ci sono, --ripresa la salta lo stesso.
        chiamate: list[str] = []

        def runner(comando: list[str], cwd: Path, emetti: object) -> tuple[int, list[str]]:
            chiamate.append(comando[comando.index("--lezione") + 1])
            return 0, []

        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ("vecchia",))
            cartella = base / "lezioni" / "vecchia"
            (cartella / "video_finale.mp4").write_bytes(b"video")
            (cartella / "riepilogo.html").write_text("<html></html>", encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(
                    base, ["--tutte-le-lezioni", "--ripresa"], runner=runner
                )
        self.assertEqual(codice, 0)
        self.assertEqual(chiamate, [])
        self.assertIn("già pronta", buf.getvalue())

    def test_ripresa_rilancia_la_lezione_col_riepilogo_json_rotto(self) -> None:
        # Un JSON illeggibile non e' "pronto": la run successiva lo rigenera.
        chiamate: list[str] = []

        def runner(comando: list[str], cwd: Path, emetti: object) -> tuple[int, list[str]]:
            chiamate.append(comando[comando.index("--lezione") + 1])
            return 0, []

        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ("rotta",))
            cartella = base / "lezioni" / "rotta"
            (cartella / "video_finale.mp4").write_bytes(b"video")
            (cartella / "riepilogo.html").write_text("<html></html>", encoding="utf-8")
            (cartella / "riepilogo.json").write_text("{rotto", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                codice = lezioni_batch.esegui_tutte(
                    base, ["--tutte-le-lezioni", "--ripresa"], runner=runner
                )
        self.assertEqual(codice, 0)
        self.assertEqual(chiamate, ["rotta"])

    def test_nessuna_lezione(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(Path(tmp), [], runner=lambda *a: (0, []))
        self.assertEqual(codice, 0)
        self.assertIn("Nessuna lezione", buf.getvalue())

    def test_interruzione_dall_utente(self) -> None:
        def runner(
            comando: list[str], cwd: Path, emetti: object
        ) -> tuple[int, list[str]]:
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ("alfa", "beta"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codice = lezioni_batch.esegui_tutte(base, [], runner=runner)
        self.assertEqual(codice, 1)
        self.assertIn("interrotto dall'utente", buf.getvalue())
        # Anche la lezione mai partita compare: il riepilogo non puo' dire
        # "1 lezione/i" dopo aver annunciato "2 da eseguire".
        self.assertIn("non eseguita (interrotto)", buf.getvalue())
        self.assertIn("0 riuscite, 2 con errore", buf.getvalue())

    def test_runner_predefinito_mostra_e_raccoglie_la_coda(self) -> None:
        uscito: list[str] = []
        codice, righe = lezioni_batch._runner_predefinito(
            [sys.executable, "-c", "print('ciao'); import sys; sys.exit(3)"],
            Path.cwd(),
            uscito.append,
        )
        self.assertEqual(codice, 3)
        self.assertIn("ciao", righe)
        self.assertTrue(any("ciao" in r for r in uscito))


class TestMainBlocco(unittest.TestCase):
    def test_main_chiama_esegui_tutte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = _base_con_lezioni(tmp, ("storia",))
            chiamata: dict[str, object] = {}

            def finta(base_dir: Path, argv: list[str] | None = None) -> int:
                chiamata["base"] = base_dir
                chiamata["argv"] = list(argv) if argv else argv
                return 0

            with (
                mock.patch.object(config, "BASE_DIR", base),
                mock.patch.object(main, "BASE_DIR", base),
                mock.patch.object(main, "CACHE_DIR", base / ".cache"),
                mock.patch.object(lezioni_batch, "esegui_tutte", side_effect=finta),
                mock.patch.object(
                    main, "bootstrap", side_effect=AssertionError("bootstrap non deve partire")
                ),
                self.assertRaises(SystemExit) as esito,
            ):
                main.main(["--tutte-le-lezioni"])
        self.assertEqual(esito.exception.code, 0)
        self.assertEqual(chiamata["base"], base)
        self.assertEqual(chiamata["argv"], ["--tutte-le-lezioni"])


if __name__ == "__main__":
    unittest.main()
