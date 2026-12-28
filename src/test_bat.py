#!/usr/bin/env python3
"""Guardie sui launcher .bat (prima installazione su Windows).

Tre classi di guasti silenziosi, tutte gia' sfiorate lavorando a questi file:
- byte non ASCII: cmd.exe li esegue come comandi anche con chcp 65001
  (ogni .bat lo scrive nel proprio header: SOLO ASCII);
- goto/call verso etichette inesistenti: nessun errore, il flusso cade nella
  riga dopo e il .bat fa un'altra cosa in silenzio;
- `>` non escapato in un `title`/`echo`: cmd.exe lo legge come redirezione e
  crea un file vuoto col nome che segue la freccia.

Esegui con: python -m unittest test_bat -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from hardware import project_root

RADICE = project_root()
# Gli unici file tracciati ammessi in radice: il launcher, il README che
# GitHub mostra, le dipendenze che il codice cerca, e i due file di git.
ALLOWED_ROOT = frozenset(
    {
        "genera_video.bat",
        "README.md",
        "requirements.txt",
        ".gitignore",
        ".gitattributes",
        # Il prompt NotebookLM: sta in radice perche' si apre a ogni nuovo
        # podcast (scelta dell'utente), non e' documentazione da consultare.
        "PROMPT_PRESENTAZIONE (PREDEFINITO).md",
    }
)
# I launcher di servizio stanno in strumenti/: in radice resta il solo
# genera_video.bat, il file che l'utente deve trovare e cliccare.
STRUMENTI = RADICE / "strumenti"

ETICHETTA = re.compile(r"(?m)^:([A-Za-z0-9_]+)")
GOTO = re.compile(r"(?i)\bgoto\s+:?([A-Za-z0-9_]+)")
CALL_LABEL = re.compile(r"(?i)\bcall\s+:([A-Za-z0-9_]+)")
GOTO_DINAMICO = re.compile(r"(?i)\bgoto\s*[%!]")
CALL_DINAMICO = re.compile(r"(?i)\bcall\s*[%!]")
RIGA_COMMENTO = re.compile(r"(?im)^\s*(rem(\s|$)|::)")

# :eof e' di cmd.exe (fine file), non va definita.
PREDEFINITE = frozenset({"eof"})


def _bat() -> list[Path]:
    return sorted(RADICE.glob("*.bat")) + sorted(STRUMENTI.glob("*.bat"))


def _codice(testo: str) -> str:
    """Il .bat senza righe di commento (i nomi citati li' non contano)."""
    return "\n".join(
        riga for riga in testo.splitlines() if not RIGA_COMMENTO.match(riga)
    )


class TestDisposizione(unittest.TestCase):
    """In radice resta il solo launcher: il resto dei .bat va in strumenti/."""

    def test_radice_ha_solo_il_launcher(self) -> None:
        self.assertEqual([p.name for p in RADICE.glob("*.bat")], ["genera_video.bat"])

    def test_radice_tracciata_ha_solo_i_file_previsti(self) -> None:
        """La radice e' del launcher, non un ripostiglio.

        Ci sono gia' finiti mypy.ini, ruff.toml, requirements-dev.txt e due
        .md: ogni volta spostarli ha richiesto di aggiornare comandi, CI e
        documentazione. Il test fissa l'elenco attuale, cosi' un file nuovo
        in radice non passa in silenzio: o lo si mette altrove, o si aggiunge
        qui con il motivo.

        Si guarda `git ls-files`: i file dell'utente (podcast, PDF, log) non
        sono tracciati e restano liberi. Su uno ZIP senza .git il test salta.
        """
        import subprocess

        try:
            esito = subprocess.run(
                ["git", "ls-files", "--cached"],
                cwd=RADICE,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            self.skipTest("git non disponibile")
        if esito.returncode != 0:
            self.skipTest("non e' un checkout git")
        # git stampa percorsi con `/`: quelli con uno slash stanno in sottocartelle.
        tracciati = sorted(r for r in esito.stdout.splitlines() if r and "/" not in r)
        self.assertEqual(tracciati, sorted(ALLOWED_ROOT))

    def test_launcher_trova_l_helper(self) -> None:
        launcher = (RADICE / "genera_video.bat").read_text(encoding="utf-8")
        # Il percorso si fissa in STRUMENTI prima del parsing: dopo uno
        # `shift` %~dp0 vale la cartella corrente, non quella del .bat.
        self.assertIn('set "STRUMENTI=%~dp0strumenti\\"', launcher)
        self.assertIn('call "%STRUMENTI%_python.bat"', launcher)
        self.assertTrue((STRUMENTI / "_python.bat").exists())

    def test_ogni_launcher_fissa_la_cartella_prima_di_shift(self) -> None:
        """`shift` azzera %0: senza STRUMENTI la call cerca l'helper nella cwd.

        Difetto vero, non teorico: dopo uno `shift` (lettura di --no-pause)
        `%~dp0` vale la cartella corrente. I launcher funzionavano solo perche'
        stavano nella radice, cioe' nella stessa cartella della cwd.
        """
        for percorso in sorted(STRUMENTI.glob("*.bat")):
            if percorso.name == "_python.bat":
                continue  # helper chiamato, non chiamante: nessuno shift
            with self.subTest(bat=percorso.name):
                testo = percorso.read_text(encoding="utf-8")
                self.assertIn('set "STRUMENTI=%~dp0"', testo)
                self.assertNotIn('call "%~dp0_python.bat"', testo)


class TestBatAscii(unittest.TestCase):
    def test_solo_ascii(self) -> None:
        self.assertTrue(_bat(), "nessun .bat trovato: RADICE sbagliata?")
        for percorso in _bat():
            with self.subTest(bat=percorso.name):
                try:
                    percorso.read_bytes().decode("ascii")
                except UnicodeDecodeError as e:
                    self.fail(
                        f"{percorso.name}: byte non ASCII a offset {e.start} "
                        "(cmd.exe lo esegue come comando)"
                    )


class TestBatEtichette(unittest.TestCase):
    def test_niente_goto_call_dinamici(self) -> None:
        """I salti devono restare statici, o questo controllo non li vede."""
        for percorso in _bat():
            with self.subTest(bat=percorso.name):
                codice = _codice(percorso.read_text(encoding="utf-8", errors="replace"))
                self.assertFalse(GOTO_DINAMICO.search(codice), "goto dinamico: estendi il controllo")
                # `call "%~dp0..."` e' un percorso quotato, non una variabile:
                # la regex cerca %/! e le virgolette non la attivano.
                self.assertFalse(CALL_DINAMICO.search(codice), "call dinamica: estendi il controllo")

    def test_ogni_goto_e_call_ha_etichetta(self) -> None:
        """Le etichette cmd sono case-insensitive: si confronta in minuscolo."""
        for percorso in _bat():
            with self.subTest(bat=percorso.name):
                codice = _codice(percorso.read_text(encoding="utf-8", errors="replace"))
                definite = {e.lower() for e in ETICHETTA.findall(codice)} | PREDEFINITE
                usate = {u.lower() for u in GOTO.findall(codice)}
                usate |= {u.lower() for u in CALL_LABEL.findall(codice)}
                mancanti = sorted(usate - definite)
                self.assertEqual(mancanti, [], f"etichette mai definite: {mancanti}")


class TestBatRedirezioni(unittest.TestCase):
    """`title ... -> Audio` creava un file vuoto `Audio` a ogni run.

    cmd.exe legge il `>` come redirezione dell'output del comando, `title` non
    scrive niente, e il file resta a 0 byte nella cartella di lavoro. Si e'
    scoperto solo guardando cosa compariva nella radice del progetto (il file
    era poi escluso a mano da .gitignore e dal bundle diagnostico).
    """

    COMANDO = re.compile(r"(?im)^\s*(?:title|echo)\b")
    # Un `>` preceduto da `^` e' letterale: cmd.exe lo stampa e non redirige.
    NON_ESCAPATO = re.compile(r"(?<!\^)>")

    def test_frecce_escapate(self) -> None:
        for percorso in _bat():
            with self.subTest(bat=percorso.name):
                for numero, riga in enumerate(
                    percorso.read_text(encoding="utf-8", errors="replace").splitlines(), 1
                ):
                    if RIGA_COMMENTO.match(riga) or not self.COMANDO.match(riga):
                        continue
                    if self.NON_ESCAPATO.search(riga):
                        self.fail(
                            f"{percorso.name}:{numero}: `>` non escapato crea un file: {riga.strip()}"
                        )


class TestInstallaCuda(unittest.TestCase):
    """Il rimedio per la GPU deve restare quello che serve davvero."""

    def test_installa_le_due_librerie_e_verifica(self) -> None:
        percorso = STRUMENTI / "installa_cuda.bat"
        self.assertTrue(percorso.exists(), "manca installa_cuda.bat")
        testo = percorso.read_text(encoding="utf-8")
        self.assertIn("nvidia-cublas-cu12", testo)
        self.assertIn('"nvidia-cudnn-cu12==9.*"', testo)
        # CTranslate2 usa LoadLibraryA (ricerca standard): winmode=0 e' la
        # stessa ricerca, mentre il default di ctypes ignora il PATH.
        self.assertIn("winmode=0", testo)
        self.assertIn("'User'", testo)

    def test_pip_usa_l_interprete_selezionato(self) -> None:
        # Il rimedio di config.py mostra "py -m pip", ma qui py puo' puntare a
        # un interprete diverso da quello scelto (venv). Tutto deve passare da
        # PY_CMD, e una selezione vuota va fermata.
        testo = (STRUMENTI / "installa_cuda.bat").read_text(encoding="utf-8")
        self.assertIn("!PY_CMD! -m pip install", testo)
        self.assertNotIn("py -m pip", _codice(testo))
        self.assertIn("if not defined PY_CMD goto senza_python", testo)


class TestPythonInstaller(unittest.TestCase):
    """L'installer scaricato non va mai eseguito senza verifica."""

    @staticmethod
    def _testo() -> str:
        return (STRUMENTI / "_python.bat").read_text(encoding="utf-8")

    def test_firma_prima_dellesecuzione(self) -> None:
        testo = self._testo()
        self.assertIn("Get-AuthenticodeSignature", testo)
        self.assertIn("$f.Status -ne 'Valid'", testo)
        self.assertLess(
            testo.index("Get-AuthenticodeSignature"),
            testo.index('"%_SETUP_EXE%" /quiet'),
        )

    def test_download_con_retry_e_timeout(self) -> None:
        testo = self._testo()
        self.assertIn("--retry 3", testo)
        self.assertIn("--max-time 300", testo)

    def test_solo_installer_con_nome_esatto_e_versione_verificata(self) -> None:
        testo = self._testo()
        # Niente wildcard: su ARM prendeva il primo .exe, anche di versione
        # diversa da quella calcolata in _PY_FULL.
        self.assertNotIn("python-*-amd64.exe", testo)
        self.assertIn('python-%_PY_FULL%-amd64.exe', testo)
        self.assertIn("_PY_VER_INSTALL", testo)


class TestWingetFFmpeg(unittest.TestCase):
    def test_scope_user_allineato_a_config(self) -> None:
        # config._try_system_install usa lo scope utente (nessun admin): qui
        # non puo' installare in machine scope senza divergere dal rimedio.
        testo = (RADICE / "genera_video.bat").read_text(encoding="utf-8")
        righe = [
            r
            for r in testo.splitlines()
            if r.lstrip().startswith("winget install") and "FFmpeg" in r
        ]
        self.assertEqual(len(righe), 1, "riga winget ffmpeg non trovata")
        self.assertIn("--scope user", righe[0])
