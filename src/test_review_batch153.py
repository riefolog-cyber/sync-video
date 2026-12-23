#!/usr/bin/env python3
"""Batch 153: glossario della lezione (nomi veri + correzioni esplicite).

Verifica:
- `leggi_glossario` accetta nomi, commenti e `sbagliato -> giusto`, e rifiuta
  con riga e motivo cio' che e' scritto male (o un file che non si legge);
- `correct_transcript_names(..., glossario=...)` applica prima le frasi del
  glossario (vincono sul dizionario noto), aggiunge i nomi al vocabolario per
  la correzione a una lettera, e lascia ambigue le parole vicine a due nomi;
- `--glossario FILE` e `glossario.txt` automatico: un file indicato e rotto
  ferma l'avvio con codice 2, un glossario.txt trovato per caso si ignora con
  un avviso.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

import config
import main
from chunks import Word
from transcription import (
    Glossario,
    correct_transcript_names,
    leggi_glossario,
)


def _parole(*voci: tuple[str, float]) -> list[Word]:
    grezze: list[dict[str, Any]] = [
        {"word": testo, "start": t, "end": t + 1.0} for testo, t in voci
    ]
    return cast("list[Word]", grezze)


def _fine(parola: Word) -> float:
    return float(cast("dict[str, Any]", parola)["end"])


class TestLeggiGlossario(unittest.TestCase):
    def _leggi(self, testo: str) -> Glossario:
        with tempfile.TemporaryDirectory() as tmp:
            percorso = Path(tmp) / "glossario.txt"
            percorso.write_text(testo, encoding="utf-8")
            return leggi_glossario(percorso)

    def test_nomi_commenti_e_correzioni(self) -> None:
        g = self._leggi(
            "# nomi del corso\n"
            "Marcel Proust\n"
            "\n"
            "Heidegger   # commento in coda\n"
            "mark chiuse -> Herbert Marcuse\n"
        )
        self.assertEqual(g.nomi, ("Marcel Proust", "Heidegger"))
        self.assertEqual(g.frasi, ((("mark", "chiuse"), "Herbert Marcuse"),))

    def test_file_mancante(self) -> None:
        with self.assertRaises(ValueError):
            leggi_glossario(Path(tempfile.gettempdir()) / "non-esiste-glossario.txt")

    def test_riga_corrotta_dice_la_riga(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self._leggi("Marcuse\n-> senza sinistra\n")
        self.assertIn("riga 2", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self._leggi("sbagliato ->\n")
        self.assertIn("riga 1", str(ctx.exception))
        with self.assertRaises(ValueError):
            self._leggi("12345\n")


class TestCorrezioneConGlossario(unittest.TestCase):
    def test_glossario_vince_sul_dizionario_noto(self) -> None:
        parole = _parole(("mark", 0.0), ("chiuse", 1.0), ("e", 2.0))
        correzioni: list[str] = []
        uscita = correct_transcript_names(
            parole,
            correzioni=correzioni,
            glossario=Glossario(frasi=((("mark", "chiuse"), "Herbert Marcuse"),)),
        )
        self.assertEqual([p["word"] for p in uscita], ["Herbert Marcuse", "e"])
        self.assertIn("mark chiuse -> Herbert Marcuse", correzioni)
        self.assertAlmostEqual(_fine(uscita[0]), 2.0)  # fine dell'ultima del gruppo

    def test_nome_del_glossario_corregge_a_una_lettera(self) -> None:
        parole = _parole(("prost", 0.0), ("altro", 1.0))
        senza = correct_transcript_names(parole)
        self.assertEqual(senza[0]["word"], "prost")
        con = correct_transcript_names(parole, glossario=Glossario(nomi=("Proust",)))
        self.assertEqual(con[0]["word"], "proust")

    def test_ambiguo_fra_due_nomi_resta_com_e(self) -> None:
        parole = _parole(("marcal", 0.0),)
        uscita = correct_transcript_names(
            parole, glossario=Glossario(nomi=("Marcel", "Marcol"))
        )
        self.assertEqual(uscita[0]["word"], "marcal")

    def test_nome_di_tre_lettere_non_entra_nel_vocabolario(self) -> None:
        # Sotto i 4 caratteri la distanza 1 tocca troppe parole comuni: resta
        # il vocabolario del deck; la correzione esplicita invece lo copre.
        parole = _parole(("zhu", 0.0),)
        uscita = correct_transcript_names(parole, glossario=Glossario(nomi=("Zhu",)))
        self.assertEqual(uscita[0]["word"], "zhu")

    def test_senza_glossario_comportamento_di_sempre(self) -> None:
        parole = _parole(("mark", 0.0), ("chiuse", 1.0))
        uscita = correct_transcript_names(parole, glossario=Glossario())
        self.assertEqual([p["word"] for p in uscita], ["marcuse"])


class TestCaricaGlossario(unittest.TestCase):
    def test_nessun_file_glossario_vuoto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(main, "BASE_DIR", Path(tmp)):
            self.assertEqual(main._carica_glossario(""), Glossario())

    def test_glossario_txt_automatico(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "glossario.txt").write_text("Heidegger\n", encoding="utf-8")
            with mock.patch.object(main, "BASE_DIR", base):
                g = main._carica_glossario("")
        self.assertEqual(g.nomi, ("Heidegger",))

    def test_percorso_esplicito_mancante_esce_due(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(main, "BASE_DIR", Path(tmp)),
            self.assertRaises(SystemExit) as ctx,
            self.assertLogs("slide2video", level="ERROR"),
        ):
            main._carica_glossario("manca.txt")
        self.assertEqual(ctx.exception.code, 2)

    def test_percorso_esplicito_valido(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "nomi.txt").write_text("Kant\nkant -> Immanuel Kant\n", encoding="utf-8")
            with mock.patch.object(main, "BASE_DIR", base):
                g = main._carica_glossario("nomi.txt")
        self.assertEqual(g.nomi, ("Kant",))
        self.assertEqual(g.frasi, ((("kant",), "Immanuel Kant"),))

    def test_automatico_corrotto_si_ignora_con_avviso(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "glossario.txt").write_text("-> rotto\n", encoding="utf-8")
            with (
                mock.patch.object(main, "BASE_DIR", base),
                self.assertLogs("slide2video", level="WARNING") as logs,
            ):
                g = main._carica_glossario("")
        self.assertEqual(g, Glossario())
        self.assertIn("ignorato", "\n".join(str(r) for r in logs.output))

    def test_esplicito_corrotto_esce_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "glossario.txt").write_text("123\n", encoding="utf-8")
            with (
                mock.patch.object(main, "BASE_DIR", base),
                self.assertRaises(SystemExit) as ctx,
                self.assertLogs("slide2video", level="ERROR"),
            ):
                main._carica_glossario("glossario.txt")
        self.assertEqual(ctx.exception.code, 2)

    def test_glossario_accanto_al_video_ha_la_precedenza(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lezione = base / "lezioni" / "storia"
            lezione.mkdir(parents=True)
            (base / "glossario.txt").write_text("Radice\n", encoding="utf-8")
            (lezione / "glossario.txt").write_text("Lezione\n", encoding="utf-8")
            with mock.patch.object(main, "BASE_DIR", base):
                g = main._carica_glossario("", accanto=lezione)
        self.assertEqual(g.nomi, ("Lezione",))

    def test_tutte_le_lezioni_rifiuta_glossario(self) -> None:
        with (
            self.assertRaises(SystemExit) as ctx,
            self.assertLogs("slide2video", level="ERROR"),
        ):
            config.parse_args(["--tutte-le-lezioni", "--glossario", "nomi.txt"])
        self.assertEqual(ctx.exception.code, 2)

    def test_flag_cli(self) -> None:
        self.assertEqual(config.parse_args(["--glossario", "nomi.txt"]).glossario, "nomi.txt")
        self.assertEqual(config.parse_args([]).glossario, "")


if __name__ == "__main__":
    unittest.main()
