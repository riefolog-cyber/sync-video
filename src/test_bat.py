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

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hardware import project_root

RADICE = project_root()
# SYNC_VIDEO_FAST=1 salta i test che avviano davvero i launcher (i piu' lenti).
VELOCE = os.environ.get("SYNC_VIDEO_FAST", "") == "1"
SALTA_LAUNCHER = unittest.skipIf(VELOCE, "SYNC_VIDEO_FAST=1: test dei launcher saltato")
# Gli unici file tracciati ammessi in radice: il launcher, il prompt che si
# apre a ogni podcast e i due file di git. README e requirements stanno nelle
# loro cartelle.
ALLOWED_ROOT = frozenset(
    {
        "genera_video.bat",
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


def _cartella_temporanea() -> tempfile.TemporaryDirectory[str]:
    """Temporanea per i test che copiano `src/` in una cartella di prova.

    In un run parziale (`python -m unittest test_bat` da `src/`) `tempfile`
    puo' ripiegare sulla cwd, cioe' `src/`: copiare `src/` dentro una sua
    sottocartella copierebbe la destinazione stessa, all'infinito. In quel
    caso la prova sta nella radice del progetto (gia' coperta da `tmp*/`).
    """
    base = Path(tempfile.gettempdir()).resolve()
    if base.is_relative_to(RADICE / "src"):
        base = RADICE / "tmp-suite"
        base.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=base)


def _codice(testo: str) -> str:
    """Il .bat senza righe di commento (i nomi citati li' non contano)."""
    return "\n".join(
        riga for riga in testo.splitlines() if not RIGA_COMMENTO.match(riga)
    )


class TestTemporaneoSicuro(unittest.TestCase):
    def test_cartella_temporanea_fuori_da_src(self) -> None:
        # Simula un run parziale: tempfile ripiega sulla cwd (src/).
        with (
            mock.patch.object(tempfile, "gettempdir", return_value=str(RADICE / "src")),
            _cartella_temporanea() as tmp,
        ):
            self.assertFalse(Path(tmp).resolve().is_relative_to(RADICE / "src"))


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

    def test_file_chiave_nelle_cartelle_previste(self) -> None:
        """I file spostati restano dove il codice e i test li cercano."""
        for relativo in (
            "genera_video.bat",
            "PROMPT_PRESENTAZIONE (PREDEFINITO).md",
            "docs/README.md",
            "strumenti/requirements.txt",
            "strumenti/requirements-dev.txt",
            "src/config.py",
        ):
            with self.subTest(relativo=relativo):
                self.assertTrue((RADICE / relativo).is_file(), relativo)
        for vecchio in ("README.md", "requirements.txt"):
            with self.subTest(vecchio=vecchio):
                self.assertFalse((RADICE / vecchio).exists(), vecchio)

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

    def test_bat_hanno_righe_crlf(self) -> None:
        # cmd.exe legge male le righe con il solo LF: i .bat restano CRLF,
        # senza CR isolati ne' doppi.
        for percorso in _bat():
            with self.subTest(bat=percorso.name):
                byte = percorso.read_bytes()
                self.assertNotIn(b"\r\r", byte)
                self.assertEqual(
                    byte.count(b"\r\n"), byte.count(b"\n"), "righe con solo LF"
                )
                self.assertEqual(
                    byte.count(b"\r\n"), byte.count(b"\r"), "CR isolati"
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


class TestPulisciLezioni(unittest.TestCase):
    """pulisci.bat deve raggiungere gli artefatti rigenerabili delle lezioni.

    `lezioni/NOME/temp_slides` e `lezioni/NOME/.cache/verify_frames` non
    stanno nella cache del progetto: la pulizia della cache non li toccava.
    """

    def test_pulisce_temp_slides_e_verify_frames_delle_lezioni(self) -> None:
        testo = (STRUMENTI / "pulisci.bat").read_text(encoding="utf-8")
        self.assertIn('if exist "lezioni" for /d %%L in ("lezioni\\*") do (', testo)
        self.assertIn('"%%~L\\temp_slides"', testo)
        self.assertIn('"%%~L\\.cache\\verify_frames"', testo)
        self.assertIn('"%%~L\\.cache" "%%~L\\.cache\\ppt_pdf"', testo)

    def test_sorgente_nomina_i_tmp_di_cache_e_lezioni(self) -> None:
        # I .tmp della copia atomica stanno sia nella cache del progetto (anche
        # spostata da .env) sia in quella di ogni lezione: i due cicli devono
        # restare nel sorgente.
        testo = (STRUMENTI / "pulisci.bat").read_text(encoding="utf-8")
        self.assertIn(
            'for %%C in ("!CACHE_REALE!" "!CACHE_REALE!\\ppt_pdf") do (', testo
        )
        self.assertIn(
            'for %%C in ("%%~L\\.cache" "%%~L\\.cache\\ppt_pdf") do (', testo
        )
        self.assertIn('if exist "%%~C\\*.tmp"', testo)
        self.assertIn(
            "echo   file .tmp rimasti nella cache del progetto (anche spostata da .env)",
            testo,
        )
        self.assertIn("echo   e in lezioni\\*\\.cache", testo)

    def test_elenchi_di_spazio_pulibile_allineati_a_pulisci_bat(self) -> None:
        # spazio_pulibile() decide quanto dire prima della conferma: i suoi
        # elenchi devono restare quelli che il launcher cancella davvero.
        import cache_maintenance as cm

        testo = (STRUMENTI / "pulisci.bat").read_text(encoding="utf-8")
        righe_prodotti = [
            r for r in testo.splitlines() if r.lstrip().startswith("for %%F in (")
        ]
        self.assertEqual(len(righe_prodotti), 1)
        prodotti = tuple(re.findall(r'"([^"]+)"', righe_prodotti[0]))
        self.assertEqual(prodotti, cm._PRODOTTI_PULITA)
        for nome in cm._CARTELLE_PULITA:
            with self.subTest(cartella=nome):
                self.assertIn(nome.replace("/", "\\"), testo)
        for pattern in cm._PATTERN_RADICE_PULITA:
            with self.subTest(pattern=pattern):
                self.assertIn(f'"{pattern}"', testo)
        self.assertIn('"%%~L\\*.tmp.mp4"', testo)
        self.assertIn('"%%~C\\*.tmp"', testo)

    def test_pulisce_i_video_temporanei(self) -> None:
        # Un encoding interrotto lascia video_finale.<id>.tmp.mp4: il nome e'
        # unico, video.py lo toglie solo dopo 24 ore, pulisci.bat subito.
        testo = (STRUMENTI / "pulisci.bat").read_text(encoding="utf-8")
        self.assertIn('if exist "*.tmp.mp4"', testo)
        self.assertIn('if exist "%%~L\\*.tmp.mp4"', testo)
        self.assertIn("*.tmp.mp4", testo.split("Procedi?", 1)[0])

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "pulisci.bat e' un launcher Windows")
    def test_esecuzione_rimuove_gli_artefatti_delle_lezioni_senza_toccare_input_e_modelli(
        self,
    ) -> None:
        """Esegue davvero pulisci.bat in una copia temporanea del progetto."""
        with _cartella_temporanea() as tmp:
            root = Path(tmp)
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            (root / "presentazione.pdf").write_bytes(b"pdf")
            (root / "podcast.m4a").write_bytes(b"audio")
            (root / "riepilogo_condiviso.html").write_text(
                "<html></html>", encoding="utf-8"
            )
            (root / "video_finale.anteprime.png").write_bytes(b"png")
            (root / "video_finale.123.456.tmp.mp4").write_bytes(b"tmp video")
            # I backup del video dell'utente NON sono prodotti rigenerabili.
            (root / "video_finale (precedente).mp4").write_bytes(b"backup")
            # Log ruotati da --log-file e cache di ruff in strumenti/.
            (root / "run.log").write_text("log", encoding="utf-8")
            (root / "run.log.1").write_text("log vecchio", encoding="utf-8")
            (root / "run.log.3").write_text("log vecchio", encoding="utf-8")
            (root / "strumenti" / ".ruff_cache").mkdir(exist_ok=True)
            (root / "strumenti" / ".ruff_cache" / "x").write_bytes(b"x")
            cache = root / ".cache"
            for nome in ("embedding_model", "huggingface", "whisper_openvino_small"):
                (cache / nome).mkdir(parents=True)
                (cache / nome / "pesi.bin").write_bytes(b"x" * 10)
            (cache / "slides_orfano.json").write_text("{}", encoding="utf-8")
            lezione = root / "lezioni" / "alfa"
            (lezione / "temp_slides").mkdir(parents=True)
            (lezione / "video_finale (precedente).mp4").write_bytes(b"backup")
            (lezione / "temp_slides" / "slide1.png").write_bytes(b"png")
            verify = lezione / ".cache" / "verify_frames"
            verify.mkdir(parents=True)
            (verify / "frame1.png").write_bytes(b"png")
            (lezione / ".cache" / ".slides_x.123.456.tmp").write_bytes(b"tronc")
            ppt_pdf = lezione / ".cache" / "ppt_pdf"
            ppt_pdf.mkdir()
            (ppt_pdf / ".presentazione.pdf.123.456.tmp").write_bytes(b"tronc")
            (lezione / ".cache" / "slides_viva.json").write_text("{}", encoding="utf-8")
            (lezione / "video_finale.789.1.tmp.mp4").write_bytes(b"tmp video lezione")
            (lezione / "presentazione.pdf").write_bytes(b"pdf lezione")
            (lezione / "podcast.m4a").write_bytes(b"audio lezione")
            # Input con nomi diversi da quelli predefiniti: la pulizia non usa
            # wildcard sugli input, quindi restano anche questi.
            (root / "registrazione.mp3").write_bytes(b"mp3 root")
            (lezione / "registrazione.mp3").write_bytes(b"mp3 lezione")
            (lezione / "slides.pdf").write_bytes(b"pdf altro")

            env = os.environ.copy()
            # La suite isola la cache con SYNC_VIDEO_CACHE_DIR: qui serve la
            # cache della cartella temporanea, non quella dei test.
            env.pop("SYNC_VIDEO_CACHE_DIR", None)
            # Il TEMP di sistema su alcuni PC non e' scrivibile: lo puntiamo a
            # una cartella temporanea (la sonda di pulisci.bat sta nel progetto).
            appoggio = root / "temp"
            appoggio.mkdir()
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

            def _pulisci(*extra: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        "cmd.exe", "/c", str(root / "strumenti" / "pulisci.bat"),
                        "--forza", "--no-pause", *extra,
                    ],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    check=False,
                    env=env,
                )

            esito = _pulisci()
            self.assertEqual(esito.returncode, 0, esito.stdout + esito.stderr)
            self.assertIn("Pulizia finita", esito.stdout)
            # La sonda del launcher (cache|spazio) non resta nel progetto.
            self.assertFalse((root / ".sync_video_sonda.txt").exists())
            # Senza --modelli il banner finale lo dice.
            self.assertIn("i modelli ML", esito.stdout)
            self.assertIn("si rimuovono solo con --modelli", esito.stdout)
            self.assertFalse((lezione / "temp_slides").exists())
            self.assertFalse(verify.exists())
            self.assertEqual(list((lezione / ".cache").glob("*.tmp")), [])
            self.assertEqual(list(ppt_pdf.glob("*.tmp")), [])
            self.assertTrue((lezione / ".cache" / "slides_viva.json").is_file())
            self.assertEqual((root / "presentazione.pdf").read_bytes(), b"pdf")
            self.assertEqual((root / "podcast.m4a").read_bytes(), b"audio")
            self.assertEqual((lezione / "presentazione.pdf").read_bytes(), b"pdf lezione")
            self.assertEqual((lezione / "podcast.m4a").read_bytes(), b"audio lezione")
            self.assertEqual((root / "registrazione.mp3").read_bytes(), b"mp3 root")
            self.assertEqual(
                (lezione / "registrazione.mp3").read_bytes(), b"mp3 lezione"
            )
            self.assertEqual((lezione / "slides.pdf").read_bytes(), b"pdf altro")
            # Prodotti rigenerabili che prima restavano sul disco.
            self.assertFalse((root / "riepilogo_condiviso.html").exists())
            self.assertFalse((root / "video_finale.anteprime.png").exists())
            self.assertFalse((root / "video_finale.123.456.tmp.mp4").exists())
            self.assertFalse((lezione / "video_finale.789.1.tmp.mp4").exists())
            self.assertFalse((root / "run.log").exists())
            self.assertFalse((root / "run.log.1").exists())
            self.assertFalse((root / "run.log.3").exists())
            self.assertFalse((root / "strumenti" / ".ruff_cache").exists())
            # I backup (precedente) restano: sono la copia dell'utente.
            self.assertEqual(
                (root / "video_finale (precedente).mp4").read_bytes(), b"backup"
            )
            self.assertEqual(
                (lezione / "video_finale (precedente).mp4").read_bytes(), b"backup"
            )
            for nome in ("embedding_model", "huggingface", "whisper_openvino_small"):
                self.assertTrue((cache / nome / "pesi.bin").is_file(), nome)
            self.assertFalse((cache / "slides_orfano.json").exists())
            # Una seconda esecuzione di seguito non deve fallire: non c'e'
            # piu' nulla da pulire, ma il launcher esce comunque 0.
            secondo = _pulisci()
            self.assertEqual(
                secondo.returncode, 0, secondo.stdout + secondo.stderr
            )
            self.assertIn("Pulizia finita", secondo.stdout)
            # --lezioni rimuove le cartelle di lezione, senza toccare gli input.
            con_lezioni = _pulisci("--lezioni")
            self.assertEqual(
                con_lezioni.returncode, 0, con_lezioni.stdout + con_lezioni.stderr
            )
            self.assertIn("Pulizia finita", con_lezioni.stdout)
            self.assertFalse(lezione.exists())
            self.assertEqual((root / "presentazione.pdf").read_bytes(), b"pdf")
            self.assertEqual((root / "podcast.m4a").read_bytes(), b"audio")

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "pulisci.bat e' un launcher Windows")
    def test_esecuzione_pulisce_i_tmp_nella_cache_spostata(self) -> None:
        """Cache spostata da .env: i .tmp si rimuovono anche li', i modelli no."""
        with _cartella_temporanea() as tmp:
            root = Path(tmp)
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            (root / "presentazione.pdf").write_bytes(b"pdf")
            (root / "podcast.m4a").write_bytes(b"audio")
            spostata = root / "cache-spostata"
            (spostata / "embedding_model").mkdir(parents=True)
            (spostata / "embedding_model" / "pesi.bin").write_bytes(b"x" * 10)
            (spostata / "slides_orfano.json").write_text("{}", encoding="utf-8")
            (spostata / ".slides_x.1.2.tmp").write_bytes(b"tronc")
            ppt_pdf = spostata / "ppt_pdf"
            ppt_pdf.mkdir()
            (ppt_pdf / ".presentazione.pdf.1.2.tmp").write_bytes(b"tronc")

            env = os.environ.copy()
            env["SYNC_VIDEO_CACHE_DIR"] = str(spostata)
            appoggio = root / "temp"
            appoggio.mkdir()
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
            esito = subprocess.run(
                [
                    "cmd.exe", "/c", str(root / "strumenti" / "pulisci.bat"),
                    "--forza", "--no-pause",
                ],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
                env=env,
            )
            self.assertEqual(esito.returncode, 0, esito.stdout + esito.stderr)
            self.assertIn("Pulizia finita", esito.stdout)
            self.assertEqual(list(spostata.glob("*.tmp")), [])
            self.assertFalse(ppt_pdf.exists())
            self.assertFalse((spostata / "slides_orfano.json").exists())
            self.assertTrue((spostata / "embedding_model" / "pesi.bin").is_file())

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "pulisci.bat e' un launcher Windows")
    def test_esecuzione_con_modelli_rimuove_i_pesi_ml(self) -> None:
        with _cartella_temporanea() as tmp:
            root = Path(tmp)
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            cache = root / ".cache"
            for nome in ("embedding_model", "huggingface"):
                (cache / nome).mkdir(parents=True)
                (cache / nome / "pesi.bin").write_bytes(b"x" * 10)
            (cache / "slides_orfano.json").write_text("{}", encoding="utf-8")

            env = os.environ.copy()
            env.pop("SYNC_VIDEO_CACHE_DIR", None)
            appoggio = root / "temp"
            appoggio.mkdir()
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
            esito = subprocess.run(
                [
                    "cmd.exe", "/c", str(root / "strumenti" / "pulisci.bat"),
                    "--modelli", "--forza", "--no-pause",
                ],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
                env=env,
            )
            self.assertEqual(esito.returncode, 0, esito.stdout + esito.stderr)
            self.assertIn("Pulizia finita", esito.stdout)
            # --forza salta la domanda dedicata sui modelli.
            self.assertNotIn("Confermi la rimozione dei modelli ML", esito.stdout)
            # Il banner finale NON deve dire che i modelli sono intatti.
            self.assertIn(
                "I modelli ML sono stati rimossi con --modelli.", esito.stdout
            )
            self.assertNotIn("si rimuovono solo con --modelli", esito.stdout)
            self.assertFalse((cache / "embedding_model").exists())
            self.assertFalse((cache / "huggingface").exists())

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "pulisci.bat e' un launcher Windows")
    def test_esecuzione_in_cartella_con_spazi_e_accenti(self) -> None:
        """Il percorso del progetto puo' avere spazi e lettere accentate."""
        with _cartella_temporanea() as tmp:
            root = Path(tmp) / "Sync Video \u00e0\u00e8"
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            (root / "presentazione.pdf").write_bytes(b"pdf")
            (root / "podcast.m4a").write_bytes(b"audio")
            cache = root / ".cache"
            cache.mkdir()
            (cache / "embedding_model").mkdir()
            (cache / "embedding_model" / "pesi.bin").write_bytes(b"x" * 10)
            (cache / "slides_orfano.json").write_text("{}", encoding="utf-8")
            (root / "temp_slides").mkdir()
            (root / "temp_slides" / "slide1.png").write_bytes(b"png")

            env = os.environ.copy()
            env.pop("SYNC_VIDEO_CACHE_DIR", None)
            appoggio = Path(tmp) / "temp"
            appoggio.mkdir()
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
            esito = subprocess.run(
                [
                    "cmd.exe", "/c", str(root / "strumenti" / "pulisci.bat"),
                    "--forza", "--no-pause",
                ],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
                env=env,
            )
            self.assertEqual(esito.returncode, 0, esito.stdout + esito.stderr)
            self.assertIn("Pulizia finita", esito.stdout)
            self.assertFalse((root / "temp_slides").exists())
            self.assertFalse((cache / "slides_orfano.json").exists())
            self.assertTrue((cache / "embedding_model" / "pesi.bin").is_file())
            self.assertEqual((root / "presentazione.pdf").read_bytes(), b"pdf")
            self.assertEqual((root / "podcast.m4a").read_bytes(), b"audio")

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "pulisci.bat e' un launcher Windows")
    def test_modelli_senza_forza_chiede_conferma(self) -> None:
        """--modelli senza --forza non cancella nulla finche' non dici si'."""
        with _cartella_temporanea() as tmp:
            root = Path(tmp)
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            cache = root / ".cache"
            (cache / "embedding_model").mkdir(parents=True)
            (cache / "embedding_model" / "pesi.bin").write_bytes(b"x" * 10)
            (cache / "slides_orfano.json").write_text("{}", encoding="utf-8")

            env = os.environ.copy()
            env.pop("SYNC_VIDEO_CACHE_DIR", None)
            appoggio = root / "temp"
            appoggio.mkdir()
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

            def _esegui(risposta: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        "cmd.exe", "/c", str(root / "strumenti" / "pulisci.bat"),
                        "--modelli", "--no-pause",
                    ],
                    cwd=str(root),
                    input=risposta,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    check=False,
                    env=env,
                )

            no = _esegui("n\n")
            self.assertEqual(no.returncode, 0, no.stdout + no.stderr)
            self.assertIn("Confermi la rimozione dei modelli ML", no.stdout)
            self.assertIn("Pulizia annullata", no.stdout)
            self.assertTrue((cache / "embedding_model" / "pesi.bin").is_file())
            self.assertTrue((cache / "slides_orfano.json").is_file())

            # Invio vuoto: il default di [s/N] e' no, quindi si annulla.
            vuoto = _esegui("\n")
            self.assertEqual(vuoto.returncode, 0, vuoto.stdout + vuoto.stderr)
            self.assertIn("Pulizia annullata", vuoto.stdout)
            self.assertTrue((cache / "embedding_model" / "pesi.bin").is_file())

            si = _esegui("s\n")
            self.assertEqual(si.returncode, 0, si.stdout + si.stderr)
            self.assertIn("Pulizia finita", si.stdout)
            self.assertFalse((cache / "embedding_model").exists())
            self.assertFalse((cache / "slides_orfano.json").exists())

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "pulisci.bat e' un launcher Windows")
    def test_conferma_da_stdin_in_cartella_con_spazi_e_accenti(self) -> None:
        """La conferma [S/n] funziona anche con spazi e accenti nel percorso."""
        with _cartella_temporanea() as tmp:
            root = Path(tmp) / "Sync Video \u00e0\u00e8"
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            (root / "presentazione.pdf").write_bytes(b"pdf")
            (root / "podcast.m4a").write_bytes(b"audio")
            (root / "temp_slides").mkdir()
            (root / "temp_slides" / "slide1.png").write_bytes(b"png")

            env = os.environ.copy()
            env.pop("SYNC_VIDEO_CACHE_DIR", None)
            appoggio = Path(tmp) / "temp"
            appoggio.mkdir()
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

            def _esegui(risposta: str, *extra: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        "cmd.exe", "/c", str(root / "strumenti" / "pulisci.bat"),
                        *extra, "--no-pause",
                    ],
                    cwd=str(root),
                    input=risposta,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    check=False,
                    env=env,
                )

            no = _esegui("n\n")
            self.assertEqual(no.returncode, 0, no.stdout + no.stderr)
            self.assertIn("Procedi?", no.stdout)
            self.assertIn("Spazio che verra' liberato", no.stdout)
            self.assertIn("Pulizia annullata", no.stdout)
            self.assertTrue((root / "temp_slides" / "slide1.png").is_file())

            # Invio vuoto: il default di [S/n] e' si', quindi cancella.
            vuoto = _esegui("\n")
            self.assertEqual(vuoto.returncode, 0, vuoto.stdout + vuoto.stderr)
            self.assertIn("Pulizia finita", vuoto.stdout)
            self.assertFalse((root / "temp_slides").exists())

            (root / "temp_slides").mkdir()
            (root / "temp_slides" / "slide1.png").write_bytes(b"png")
            si = _esegui("s\n")
            self.assertEqual(si.returncode, 0, si.stdout + si.stderr)
            self.assertIn("Pulizia finita", si.stdout)
            self.assertFalse((root / "temp_slides").exists())
            self.assertEqual((root / "presentazione.pdf").read_bytes(), b"pdf")
            self.assertEqual((root / "podcast.m4a").read_bytes(), b"audio")

            # Con --forza si salta la domanda e anche la riga dello spazio
            # liberabile (serve solo per decidere): niente input, nessun prompt.
            (root / "temp_slides").mkdir()
            (root / "temp_slides" / "slide1.png").write_bytes(b"png")
            forza = _esegui("", "--forza")
            self.assertEqual(forza.returncode, 0, forza.stdout + forza.stderr)
            self.assertIn("Pulizia finita", forza.stdout)
            self.assertNotIn("Spazio che verra' liberato", forza.stdout)
            self.assertNotIn("Procedi?", forza.stdout)
            self.assertFalse((root / "temp_slides").exists())

    @SALTA_LAUNCHER
    @unittest.skipUnless(os.name == "nt", "i .bat sono launcher Windows")
    def test_genera_video_e_prova_in_cartella_con_spazi_e_accenti(self) -> None:
        """I launcher partono anche con spazi e accenti nel percorso."""
        with _cartella_temporanea() as tmp:
            root = Path(tmp) / "Sync Video \u00e0\u00e8"
            ignora = shutil.ignore_patterns(
                "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache"
            )
            shutil.copytree(RADICE / "src", root / "src", ignore=ignora)
            shutil.copytree(STRUMENTI, root / "strumenti", ignore=ignora)
            shutil.copy2(RADICE / "genera_video.bat", root / "genera_video.bat")
            # diagnostica.py vero esegue la verifica del PC (rete, hardware):
            # qui interessa solo che il launcher arrivi al Python giusto con
            # spazi e accenti nel percorso, quindi si usa uno stub.
            (root / "src" / "diagnostica.py").write_text(
                "import sys\nprint('diagnostica di prova')\nsys.exit(0)\n",
                encoding="utf-8",
            )
            appoggio = Path(tmp) / "temp"
            appoggio.mkdir()
            # genera_video.bat controlla solo che `where ffmpeg` lo trovi:
            # un file vuoto basta a non far partire winget.
            (appoggio / "ffmpeg.exe").write_bytes(b"")
            env = os.environ.copy()
            env.pop("SYNC_VIDEO_CACHE_DIR", None)
            for variabile in ("TEMP", "TMP", "TMPDIR"):
                env[variabile] = str(appoggio)
            env["SYNC_VIDEO_NO_VENV"] = "1"
            env["SYNC_VIDEO_NO_PYTHON_INSTALL"] = "1"
            env["CHECK_UPDATES"] = "0"
            env["VERIFY_VIDEO"] = "0"
            env["PATH"] = os.pathsep.join(
                [str(Path(sys.executable).parent), str(appoggio), env.get("PATH", "")]
            )
            for comando, atteso in (
                ([str(root / "genera_video.bat"), "--no-pause", "--version"], 0),
                ([str(root / "strumenti" / "prova.bat"), "--no-pause", "--version"], 0),
                # Filtro inesistente: controlli.py esce 2 senza lanciare nulla.
                (
                    [
                        str(root / "strumenti" / "controlli.bat"),
                        "--no-pause",
                        "filtro-inesistente",
                    ],
                    2,
                ),
                ([str(root / "strumenti" / "diagnostica.bat"), "--no-pause"], 0),
            ):
                with self.subTest(launcher=Path(comando[0]).name):
                    esito = subprocess.run(
                        ["cmd.exe", "/c", *comando],
                        cwd=str(root),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=120,
                        check=False,
                        env=env,
                    )
                    self.assertEqual(esito.returncode, atteso, esito.stdout + esito.stderr)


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
