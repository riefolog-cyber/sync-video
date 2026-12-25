#!/usr/bin/env python3
"""Batch 159: ``genera_video.bat`` fa il controllo aggiornamenti a ogni avvio.

Verifica il contratto del launcher e delle doc:
- di default il launcher NON salta il controllo: `CHECK_UPDATES` vale 1 e la
  chiamata a `main.py` passa `--no-update` (sola notifica, nessun prompt S/N);
- `--check-updates` porta a 2 e chiama `main.py` senza `--no-update` ne'
  `--no-update-check` (compare la domanda S/N, come `aggiornamenti.bat`);
- `--no-check-updates` (o `CHECK_UPDATES=0` da ambiente) passa
  `--no-update-check`: il controllo non tocca la rete;
- il .bat resta in solo ASCII e una delle tre chiamate deve vincere sempre
  (i tre rami sono esclusivi e tutti finiscono su `set EXIT_CODE`).
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BAT = ROOT / "genera_video.bat"


def _testo() -> str:
    return BAT.read_text(encoding="utf-8", errors="replace")


def _argomenti_main(riga: str) -> list[str]:
    """I flag passati a `main.py` in una riga di chiamata del .bat."""
    dentro = riga.split("src\\main.py", 1)[1]
    return re.findall(r"--[a-z-]+", dentro)


class TestControlloAggiornamentiNelLauncher(unittest.TestCase):
    def test_default_attivo_in_sola_notifica(self) -> None:
        testo = _testo()
        # Default 1, ma sovrascrivibile da ambiente: non un `set` secco che
        # cancellerebbe `set CHECK_UPDATES=0` fatto dall'utente.
        self.assertIn('if not defined CHECK_UPDATES set "CHECK_UPDATES=1"', testo)
        # Nessuna inizializzazione secca che cancellerebbe il `set
        # CHECK_UPDATES=0` fatto dall'utente nell'ambiente (l'assegnazione a 0
        # esiste solo dentro il ramo del flag --no-check-updates).
        righe_esatte = [r.strip() for r in testo.splitlines()]
        self.assertNotIn('set "CHECK_UPDATES=0"', righe_esatte)
        # La chiamata del ramo di default e' quella che passa --no-update.
        righe = [r for r in testo.splitlines() if "src\\main.py" in r]
        self.assertEqual(len(righe), 3, "attese tre chiamate (spento/notifica/prompt)")
        notifica = [r for r in righe if "--no-update " in r]
        self.assertEqual(len(notifica), 1, "una sola chiamata in sola notifica")
        argomenti = _argomenti_main(notifica[0])
        self.assertIn("--no-update", argomenti)
        self.assertIn("--no-confirm", argomenti)
        self.assertNotIn("--no-update-check", argomenti)

    def test_flag_check_updates_chiede_sn(self) -> None:
        testo = _testo()
        self.assertIn('if /i "%~1"=="--check-updates" set "CHECK_UPDATES=2"', testo)
        # Il ramo 2 e' l'unico che non passa ne' --no-update ne' --no-update-check.
        righe = [r for r in testo.splitlines() if "src\\main.py" in r]
        senza_flag = [
            r
            for r in righe
            if "--no-update" not in _argomenti_main(r)
            and "--no-update-check" not in _argomenti_main(r)
        ]
        self.assertEqual(len(senza_flag), 1)
        self.assertIn("--no-confirm", _argomenti_main(senza_flag[0]))

    def test_flag_no_check_updates_spegne_il_controllo(self) -> None:
        testo = _testo()
        self.assertIn('if /i "%~1"=="--no-check-updates" set "CHECK_UPDATES=0"', testo)
        righe = [r for r in testo.splitlines() if "src\\main.py" in r]
        spento = [r for r in righe if "--no-update-check" in _argomenti_main(r)]
        self.assertEqual(len(spento), 1)
        # Il ramo spento e' raggiunto da CHECK_UPDATES=0, non da un flag di main.
        self.assertIn('if "%CHECK_UPDATES%"=="0" goto avvio_senza_check', testo)

    def test_rami_esclusivi_e_uscita_conservata(self) -> None:
        testo = _testo()
        self.assertIn('if "%CHECK_UPDATES%"=="2" goto avvio_con_prompt', testo)
        self.assertIn(":avvio_senza_check", testo)
        self.assertIn(":avvio_con_prompt", testo)
        # Tutti i rami passano da qui: il codice di uscita di main non si perde
        # (endlocal lo azzererebbe, vedi il test del batch 21).
        self.assertIn(":avvio_fatto", testo)
        self.assertEqual(testo.count('set "EXIT_CODE=%ERRORLEVEL%"'), 1)

    def test_solo_ascii(self) -> None:
        # cmd.exe con chcp 65001 esegue i commenti accentati come comandi.
        grezzi = BAT.read_bytes()
        self.assertIsNone(
            next((b for b in grezzi if b > 127), None), "caratteri non ASCII nel .bat"
        )


class TestDocumentazione(unittest.TestCase):
    def test_doc_dicono_il_nuovo_default(self) -> None:
        comandi = (ROOT / "docs" / "comandi.md").read_text(encoding="utf-8")
        setup = (ROOT / "docs" / "setup.md").read_text(encoding="utf-8")
        for testo in (comandi, setup):
            self.assertIn("--no-check-updates", testo)
        self.assertIn("sola notifica", comandi)
        self.assertIn("sola NOTIFICA", setup)
        # La frase vecchia ("di default passa --no-update-check") non deve
        # restare: raccontava il comportamento opposto.
        self.assertNotIn("di default passa `--no-update-check`", comandi)


if __name__ == "__main__":
    unittest.main()
