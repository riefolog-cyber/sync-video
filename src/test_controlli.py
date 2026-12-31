#!/usr/bin/env python3
"""I controlli eseguiti da `controlli.py` devono coprire quelli della CI.

Perche' esiste: `controlli.py` promette "quello che gira in CI, piu' gli extra
locali". Se qualcuno aggiunge un passo alla CI e non al comando (o viceversa),
i due divergono in silenzio e la promessa diventa un'opinione. Qui le due
liste si confrontano: la CI si legge dal workflow, i passi dal codice.

COSA NON CATTURA, e va detto: si confrontano i MODULI eseguiti (`python -m X`),
non le loro opzioni riga per riga. Cambiare `mypy .` in `mypy --strict .` nella
CI senza aggiornare `controlli.py` non farebbe scattare nulla.

C'e' pero' un pezzo di configurazione che si controlla: ne' la CI ne'
`controlli.py` passano opzioni a mypy, girano entrambi con `mypy.ini`, e una
voce tolta da li' spegne il guardrail su tutte le run senza che nessuno dei
due elenchi di comandi cambi. `TestGuardrailTipizzazione` tiene le voci da
cui dipende la pulizia del codice.
"""

from __future__ import annotations

import contextlib
import io
import re
import tokenize
import unittest
from pathlib import Path
from unittest import mock

import controlli
from hardware import project_root

# I file che questo test legge (.github/workflows/ci.yml) stanno in radice,
# non in src/ dove vivono i moduli: `project_root()` risale fino a trovarla,
# mentre `Path(__file__).parent` punterebbe a src/ e il file non esisterebbe.
RADICE = project_root()
WORKFLOW = RADICE / ".github" / "workflows" / "ci.yml"
# La config sta in strumenti/ (fuori dalla radice): va passata con --config-file.
MYPY_INI = RADICE / "strumenti" / "mypy.ini"
RUFF_TOML = RADICE / "strumenti" / "ruff.toml"

# I moduli .py, in src/ e in src/scripts/: e' li' che vivono gli ignore.
SRC = Path(__file__).resolve().parent

# Un passo eseguito dal workflow: `run: python -m <modulo> ...`, anche in
# blocco `run: |`. NON matcha i commenti YAML.
_RUN = re.compile(r"(?m)^\s*(?:python|python3)\s+-m\s+(?P<modulo>[A-Za-z_][\w.]*)")


def _moduli_ci() -> set[str]:
    # Parsare il YAML invece di una regex sul testo grezzo: `run: |`, commenti
    # e `#` dentro il comando non devono spezzare la rilevazione.
    import yaml

    dati = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8", errors="replace")) or {}
    comandi: list[str] = []
    for job in (dati.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            run = step.get("run")
            if isinstance(run, str):
                comandi.append(run)
    moduli: set[str] = set()
    for cmd in comandi:
        for riga in cmd.splitlines():
            if riga.lstrip().startswith("#"):
                continue
            m = _RUN.search(riga)
            if m:
                moduli.add(m.group("modulo"))
    return moduli


def _moduli_controlli() -> set[str]:
    moduli: set[str] = set()
    for controllo in controlli._passi():
        argomenti = controllo.argomenti
        for i, arg in enumerate(argomenti):
            if arg == "-m" and i + 1 < len(argomenti):
                moduli.add(argomenti[i + 1])
    return moduli


# Moduli che la CI esegue ma che `controlli.py` non ripete: la copertura e' un
# report notturno (ora con soglia 80%), non un passo di `controlli.bat`;
# rilanciare la suite sotto coverage a ogni `controlli.bat` la raddoppierebbe.
# Se un giorno la copertura entra nei controlli, questa eccezione si toglie.
MODULI_SOLO_CI = frozenset({"coverage"})


class TestControlliCopronoLaCi(unittest.TestCase):
    def test_il_workflow_della_ci_esiste(self) -> None:
        self.assertTrue(WORKFLOW.exists(), f"{WORKFLOW} non c'e' piu'")

    def test_ogni_job_con_test_ha_lo_step_hardware(self) -> None:
        # `_RUN` non vede `python src/_debug_hardware.py` (non e' un -m).
        import yaml

        dati = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        for nome, job in dati["jobs"].items():
            if nome not in ("lint-typecheck-test", "windows-rapido"):
                continue
            comandi = [str(s.get("run", "")) for s in job.get("steps", [])]
            self.assertTrue(
                any("_debug_hardware.py" in c for c in comandi),
                f"{nome}: manca la diagnostica hardware",
            )

    def test_ogni_modulo_della_ci_ha_un_passo_nei_controlli(self) -> None:
        moduli_ci = _moduli_ci()
        self.assertTrue(moduli_ci, "nessun comando trovato nella CI: il test non sta guardando niente")
        mancanti = moduli_ci - _moduli_controlli() - MODULI_SOLO_CI
        self.assertEqual(mancanti, set(), f"la CI esegue {sorted(mancanti)} ma controlli.py non lo fa")

    def test_il_job_windows_verifica_ffmpeg_e_ha_un_ripiego(self) -> None:
        """Non basta l'exit code di Chocolatey per dire "ffmpeg c'e'".

        Misurato il 19/10/2026: il feed ha risposto 504, `choco install
        ffmpeg` e' uscito 0 senza installare niente, e il KO e' arrivato dal
        test del PC sano ("ffmpeg non trovato nel PATH") come se il codice
        fosse rotto. Il passo deve quindi controllare il binario e avere un
        ripiego che non dipende dalla rete (imageio-ffmpeg, gia' installato
        come dipendenza di moviepy).
        """
        import yaml

        dati = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        passi = [str(p.get("run", "")) for p in dati["jobs"]["windows-rapido"]["steps"] if "run" in p]
        testi = [t for t in passi if "ffmpeg" in t]
        self.assertTrue(testi, "nessun passo del job Windows nomina ffmpeg")
        passo = "\n".join(testi)
        self.assertIn("Get-Command ffmpeg", passo, "l'installazione va verificata sul binario, non sull'exit code")
        self.assertIn("imageio_ffmpeg", passo, "senza ripiego un 504 di Chocolatey fa fallire i test")

    def test_i_job_ubuntu_installano_ffmpeg_e_tesseract(self) -> None:
        """ubuntu-latest non porta piu' gli strumenti: li deve mettere la CI.

        Il 19/10/2026 ubuntu-latest e' passata a Ubuntu 26.04, che non ha
        ffmpeg ne' Tesseract preinstallati. Senza un passo dedicato li
        installa il bootstrap dentro la suite, dove ogni comando ha un
        timeout di 600s: su un mirror lento scade e test_disco e
        test_verifica_pc falliscono come se il codice fosse rotto (run
        39921954759, nightly 3.11). Qui si controlla che entrambi i job che
        eseguono i test su Linux li installino e ne verifichino il binario.
        """
        import yaml

        dati = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        for job in ("lint-typecheck-test", "nightly-full"):
            with self.subTest(job=job):
                passi = [str(p.get("run", "")) for p in dati["jobs"][job]["steps"] if "run" in p]
                testi = [t for t in passi if "ffmpeg" in t and "tesseract" in t]
                self.assertTrue(testi, f"il job {job} non installa ffmpeg e Tesseract")
                passo = "\n".join(testi)
                self.assertIn("command -v ffmpeg", passo, "l'installazione va verificata sul binario")
                self.assertIn("command -v tesseract", passo, "l'installazione va verificata sul binario")

    def test_la_ci_passa_la_config_di_ruff(self) -> None:
        """La config di ruff sta in strumenti/: va passata con --config.

        Senza, `ruff check .` dalla radice non trova nessun file di config:
        usa i default (line-length 88, nessun per-file-ignore) e diventa rosso
        su codice che qui e' volutamente a posto. Il passo va tenuto allineato
        a `controlli.py`, che la config la passa gia'.
        """
        self.assertTrue(RUFF_TOML.exists(), f"{RUFF_TOML} non c'e' piu'")
        testo_ci = WORKFLOW.read_text(encoding="utf-8", errors="replace")
        self.assertIn(
            "--config strumenti/ruff.toml",
            testo_ci,
            "la CI deve passare la config di ruff con --config",
        )
        passo = next(c for c in controlli._passi() if c.nome == "ruff")
        self.assertIn(str(RUFF_TOML), passo.argomenti)

    def test_il_type_check_copre_le_tre_piattaforme(self) -> None:
        # Prima si guardavano SOLO i passi di controlli.py: togliere darwin
        # dalla CI lasciava il test verde, proprio la divergenza che diceva
        # di impedire. Ora si confrontano le due liste, come promesso.
        testo_ci = WORKFLOW.read_text(encoding="utf-8", errors="replace")
        piattaforme_ci = set(re.findall(r"--platform\s+(\w+)", testo_ci))
        # Un passo mypy SENZA `--platform` gira su ubuntu-latest: li' la
        # piattaforma e' linux, anche se la parola non compare nella riga.
        if re.search(r"run:\s*python\s+-m\s+mypy\b(?![^\n]*--platform)", testo_ci):
            piattaforme_ci.add("linux")
        # La config sta in strumenti/: senza --config-file mypy userebbe i
        # default e il type-check perderebbe le sue regole in silenzio.
        self.assertIn(
            "--config-file strumenti/mypy.ini",
            testo_ci,
            "la CI deve passare la config di mypy con --config-file",
        )
        piattaforme: set[str] = set()
        for controllo in controlli._passi():
            argomenti = controllo.argomenti
            for i, arg in enumerate(argomenti):
                if arg == "--platform" and i + 1 < len(argomenti):
                    piattaforme.add(argomenti[i + 1])
        self.assertEqual(piattaforme_ci, {"win32", "linux", "darwin"})
        self.assertEqual(piattaforme, piattaforme_ci)


def _mypy_ini() -> dict[str, str]:
    """Voci di [mypy] in minuscolo: mypy accetta True/true, il test no."""
    import configparser

    # interpolation=None: un valore con un `%` (es. un formato) non deve
    # far esplodere la lettura con un InterpolationSyntaxError.
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(MYPY_INI, encoding="utf-8")
    if not parser.has_section("mypy"):
        return {}
    return {chiave: valore.strip().lower() for chiave, valore in parser.items("mypy")}


def _type_ignore() -> list[tuple[str, str]]:
    """(posizione, commento) per ogni `# type: ignore`, letto col tokenizer.

    Con `tokenize` e non con una regex: la parola `type: ignore` compare
    anche dentro i commenti che la spiegano (e in questo progetto ce ne sono
    diversi), e una regex la prenderebbe per una direttiva.
    """
    trovati: list[tuple[str, str]] = []
    for path in sorted(SRC.glob("*.py")) + sorted((SRC / "scripts").glob("*.py")):
        testo = path.read_text(encoding="utf-8", errors="replace")
        for token in tokenize.generate_tokens(io.StringIO(testo).readline):
            if token.type != tokenize.COMMENT:
                continue
            corpo = token.string[1:].strip()
            if corpo.startswith("type: ignore"):
                trovati.append((f"{path.name}:{token.start[0]}", corpo))
    return trovati


class TestGuardrailTipizzazione(unittest.TestCase):
    """La configurazione con cui girano i controlli, non i loro comandi.

    `mypy.ini` e' la stessa per la CI e per `controlli.py`: le opzioni stanno
    li', non nei comandi. Qui si proteggono le voci che rendono VISIBILE il
    debito di tipizzazione invece di nasconderlo.
    """

    def test_warn_unused_ignores_resta_acceso(self) -> None:
        # Batch 88: acceso il flag sono usciti tredici `type: ignore` morti,
        # sparsi in tutto il progetto. Senza la voce in mypy.ini il check
        # sparisce dal prossimo commit e nessuno se ne accorge: e' esattamente
        # il tipo di guardrail che si perde in silenzio.
        voci = _mypy_ini()
        self.assertEqual(
            voci.get("warn_unused_ignores"),
            "true",
            "mypy.ini: warn_unused_ignores deve restare acceso (un `type: ignore` inutile "
            "e' un commento morto che da li' in poi nasconde solo errori nuovi)",
        )

    def test_ogni_type_ignore_dice_cosa_silenzia(self) -> None:
        # `# type: ignore` nudo zittisce QUALSIASI errore su quella riga, anche
        # quello che comparira' domani: chi legge non sa cosa sta proteggendo e
        # il flag sopra non basta a dire se serviva. Con il codice esplicito
        # (`[arg-type]`, `[assignment]`...) un errore nuovo resta un errore.
        tutti = _type_ignore()
        self.assertGreaterEqual(len(tutti), 20, "la scansione non trova gli ignore: sta guardando nel posto sbagliato")
        senza_codice = [dove for dove, corpo in tutti if not corpo[len("type: ignore") :].lstrip().startswith("[")]
        self.assertEqual(senza_codice, [], "questi `type: ignore` non dicono cosa silenziano")

class TestTettiCoerenti(unittest.TestCase):
    """I tetti interni devono stare sotto il tetto del passo che li lancia."""

    def test_i_tre_mypy_di_debug_hardware_stanno_nel_passo(self) -> None:
        """3 mypy da 300s = 900s era ESATTAMENTE il tetto del passo.

        Con la somma pari al tetto, un mypy appeso sulla prima piattaforma
        faceva uccidere il passo dal timeout esterno: il genitore vede un
        "TIMEOUT: 'debug hardware' non e' terminato entro 900s" e perde il
        messaggio interno che dice QUALE mypy era appeso.
        """
        import _debug_hardware

        passo = next(c for c in controlli._passi() if "debug hardware" in c.nome.lower())
        self.assertLess(
            3 * _debug_hardware._MYPY_TIMEOUT,
            passo.timeout,
            "la somma dei mypy interni non lascia margine al passo",
        )


class TestTimeoutFigli(unittest.TestCase):
    """Nessun passo puo' restare appeso per sempre senza un KO che lo spieghi."""

    def test_ogni_passo_ha_un_timeout(self) -> None:
        for controllo in controlli._passi():
            with self.subTest(passo=controllo.nome):
                self.assertGreater(controllo.timeout, 0)

    def test_timeout_diventa_ko_con_motivo(self) -> None:
        import subprocess

        controllo = controlli.Controllo("finto", ["finto"], "prova", timeout=7)
        errore = subprocess.TimeoutExpired(["finto"], 7, output=b"output parziale")
        figlio = mock.MagicMock()
        figlio.__enter__.return_value = figlio
        figlio.communicate.side_effect = [errore, ("output parziale", "")]
        with (
            mock.patch("controlli.subprocess.Popen", return_value=figlio),
            mock.patch("controlli._uccidi_gruppo") as uccidi,
        ):
            esito = controlli._esegui(controllo)
        uccidi.assert_called_once_with(figlio)
        self.assertNotEqual(esito.codice, 0)
        self.assertIn("TIMEOUT", esito.output)
        self.assertIn("7s", esito.output)
        self.assertIn("output parziale", esito.output)

    def test_taskkill_fallito_uccide_almeno_il_figlio(self) -> None:
        import subprocess

        figlio = mock.MagicMock()
        figlio.pid = 1234
        fallito: subprocess.CompletedProcess[str] = subprocess.CompletedProcess([], 1)
        with (
            mock.patch.object(controlli.os, "name", "nt"),
            mock.patch("controlli.subprocess.run", return_value=fallito),
        ):
            controlli._uccidi_gruppo(figlio)
        figlio.kill.assert_called_once()

    def test_il_timeout_viene_passato_al_figlio(self) -> None:
        controllo = controlli.Controllo("finto", ["finto"], "prova", timeout=42)
        figlio = mock.MagicMock()
        figlio.__enter__.return_value = figlio
        figlio.communicate.return_value = ("", "")
        figlio.returncode = 0
        with mock.patch("controlli.subprocess.Popen", return_value=figlio) as apri:
            esito = controlli._esegui(controllo)
        self.assertEqual(esito.codice, 0)
        self.assertEqual(figlio.communicate.call_args.kwargs["timeout"], 42)
        self.assertTrue(apri.call_args.kwargs["start_new_session"])

    def test_su_timeout_viene_ucciso_l_intero_gruppo(self) -> None:
        """Non basta kill() del figlio: i suoi figli resterebbero appesi."""
        import subprocess

        controllo = controlli.Controllo("finto", ["finto"], "prova", timeout=1)
        errore = subprocess.TimeoutExpired(["finto"], 1)
        figlio = mock.MagicMock()
        figlio.__enter__.return_value = figlio
        figlio.communicate.side_effect = [errore, ("", "")]
        with (
            mock.patch("controlli.subprocess.Popen", return_value=figlio),
            mock.patch("controlli.os.name", "posix"),
            mock.patch("controlli.os.killpg", create=True) as killpg,
            mock.patch("controlli.signal.SIGKILL", 9, create=True),
        ):
            controlli._esegui(controllo)
        killpg.assert_called_once_with(figlio.pid, 9)



    def test_nipote_che_tiene_i_pipe_non_blocca_il_timeout(self) -> None:
        """Dopo la kill un nipote puo' tenere aperti stdout/stderr.

        In quel caso il `communicate()` finale aspetterebbe all'infinito: il
        "timeout" diventerebbe un hang, cioe' il difetto che questo comando
        esiste per evitare. Il ramo non lo eseguiva nessun test: qui il
        secondo `communicate` scade di nuovo e si controlla che l'esito sia
        comunque un KO con i flussi chiusi, non un'attesa senza fine.
        """
        import subprocess

        controllo = controlli.Controllo("finto", ["finto"], "prova", timeout=3)
        scaduto = subprocess.TimeoutExpired(["finto"], 3)
        figlio = mock.MagicMock()
        figlio.__enter__.return_value = figlio
        figlio.communicate.side_effect = [scaduto, scaduto]
        with (
            mock.patch("controlli.subprocess.Popen", return_value=figlio),
            mock.patch("controlli._uccidi_gruppo"),
        ):
            esito = controlli._esegui(controllo)
        self.assertEqual(esito.codice, 124)
        self.assertIn("TIMEOUT", esito.output)
        figlio.stdout.close.assert_called_once()
        figlio.stderr.close.assert_called_once()

    def test_un_figlio_vero_appeso_viene_ucciso(self) -> None:
        """Il timeout deve uccidere davvero, non solo essere simulato.

        I test qui sopra verificano le chiamate con un finto processo; questo
        lancia un figlio reale che dorme 30s con timeout di 1s. Se
        `_uccidi_gruppo` non funzionasse su una delle due piattaforme, qui si
        aspetterebbe mezzo minuto invece di tornare KO.
        """
        import sys
        import time

        controllo = controlli.Controllo(
            "dormiente",
            [sys.executable, "-c", "import time; time.sleep(30)"],
            "solo per il test",
            timeout=1,
        )
        inizio = time.monotonic()
        esito = controlli._esegui(controllo)
        durata = time.monotonic() - inizio
        self.assertEqual(esito.codice, 124)
        self.assertIn("dormiente", esito.output)
        self.assertLess(durata, 20.0, "il figlio appeso e' stato ucciso davvero")

class TestRiepilogoControlli(unittest.TestCase):
    """Il ramo di fallimento di `_esegui_controlli` nessuno lo aveva eseguito.

    La suite gira con tutto verde e `controlli.bat` in CI idem, quindi del
    riepilogo esisteva solo la strada dei controlli tutti OK: il blocco
    "DETTAGLIO DI ..." e la riga "ESITO: FALLITO" non erano mai stati
    stampati da niente. E' il testo che si legge nel momento peggiore (la
    CI rossa, o gli strumenti di sviluppo mancanti): se sbaglia il nome del
    controllo o l'uscita, la diagnosi parte dal passo sbagliato.
    """

    @staticmethod
    def _controlli(*nomi: str) -> list[controlli.Controllo]:
        return [controlli.Controllo(n, [n], f"perche' di {n}") for n in nomi]

    def _esegui(self, codici: dict[str, int], *nomi: str) -> tuple[int, str]:
        """(codice di uscita, stdout) con l'esito finto deciso da `codici`."""

        def finto(controllo: controlli.Controllo) -> controlli.Esito:
            codice = codici.get(controllo.nome, 0)
            return controlli.Esito(controllo, codice, 1.0, f"uscita di {controllo.nome}")

        catturato = io.StringIO()
        with (
            mock.patch.object(controlli, "_passi", return_value=self._controlli(*nomi)),
            mock.patch.object(controlli, "_esegui", side_effect=finto),
            # Gli strumenti di sviluppo devono risultare installati: qui si
            # prova il riepilogo, non il rimedio "installa requirements-dev".
            mock.patch.object(controlli, "_moduli_mancanti", return_value=[]),
            contextlib.redirect_stdout(catturato),
        ):
            codice = controlli._esegui_controlli([], None)
        return codice, catturato.getvalue()

    def test_un_controllo_rosso_esce_uno_e_si_nomina(self) -> None:
        codice, out = self._esegui({"ruff": 1}, "ruff", "mypy")
        self.assertEqual(codice, 1)
        self.assertIn("DETTAGLIO DI ruff (uscita 1)", out)
        self.assertIn("uscita di ruff", out)
        self.assertIn("ESITO: FALLITO - 1/2 controlli rossi: ruff", out)
        self.assertRegex(out, r"(?m)^\s*KO\s+ruff\s+1\.0s$")
        self.assertRegex(out, r"(?m)^\s*OK\s+mypy\s+1\.0s$")

    def test_solo_i_rossi_prendono_il_dettaglio(self) -> None:
        _, out = self._esegui({"mypy": 2}, "ruff", "mypy")
        self.assertIn("DETTAGLIO DI mypy (uscita 2)", out)
        self.assertNotIn("DETTAGLIO DI ruff", out)

    def test_tutto_verde_esce_zero_e_non_ha_dettagli(self) -> None:
        codice, out = self._esegui({}, "ruff", "mypy")
        self.assertEqual(codice, 0)
        self.assertIn("ESITO: TUTTO OK - 2/2 controlli verdi", out)
        self.assertNotIn("DETTAGLIO DI", out)

    def test_filtro_senza_riscontro_elenca_i_disponibili(self) -> None:
        catturato = io.StringIO()
        with (
            mock.patch.object(controlli, "_passi", return_value=self._controlli("ruff", "mypy")),
            contextlib.redirect_stdout(catturato),
        ):
            codice = controlli._esegui_controlli(["inesistente"], None)
        out = catturato.getvalue()
        self.assertEqual(codice, 2)
        self.assertIn("Nessun controllo corrisponde a: inesistente", out)
        self.assertIn("Disponibili: ruff, mypy", out)

if __name__ == "__main__":
    unittest.main()
