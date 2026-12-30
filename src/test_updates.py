#!/usr/bin/env python3
"""
Test unitari per `updates` (controllo aggiornamenti pacchetti).
Non tocca la rete: mocka PyPI e la cache.

Esegui con: python -m unittest test_updates -v
"""

import json
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import config
import updates


class _TempCacheMixin:
    """Reindirizza UPDATES_CACHE su un file temporaneo per i test."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.cache_path = Path(self.tmp_dir.name) / "updates_check.json"
        patcher = mock.patch("updates.UPDATES_CACHE", self.cache_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp_dir.cleanup)
        # Il controllo su cache hit riverifica l'installata di ogni voce: nei
        # test la cache e' l'unica fonte di verita' (nessuna installazione reale).
        def installed_da_cache(pip_name):
            try:
                dati = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            for voce in dati.get("outdated", []):
                if voce.get("name") == pip_name:
                    return voce.get("installed")
            return None

        patcher = mock.patch("updates._installed_version", side_effect=installed_da_cache)
        patcher.start()
        self.addCleanup(patcher.stop)


class TestInstalledVersion(unittest.TestCase):
    def test_known_package(self):
        self.assertIsInstance(updates._installed_version("numpy"), str)

    def test_missing_package_returns_none(self):
        self.assertIsNone(updates._installed_version("pacchetto-inesistente-xyz"))


class TestPinned(unittest.TestCase):
    def test_fastembed_pinned(self):
        self.assertTrue(updates._is_pinned("fastembed"))

    def test_openvino_not_pinned(self):
        self.assertFalse(updates._is_pinned("openvino"))


class TestInstalledConstraints(unittest.TestCase):
    """La scansione delle dipendenze installate, con metadata finta.

    E' la parte che permette di dire "questo aggiornamento non esiste": PyPI
    dice cosa e' pubblicato, la metadata installata dice cosa regge insieme.
    """

    class _Dist:
        """Distribuzione finta: i tre soli attributi che la scansione legge."""

        def __init__(self, name, version, requires):
            self.metadata = {"Name": name}
            self.version = version
            self.requires = requires

    def _scan(self, dists):
        # Qui si verifica la sola metadata installata: i vincoli del progetto
        # hanno test dedicati, altrimenti si sommerebbero a ogni asserzione.
        with mock.patch("updates.importlib.metadata.distributions", return_value=dists), mock.patch(
            "updates._project_constraints", return_value={}
        ):
            return updates._installed_constraints()

    def test_raccoglie_gli_specifier(self):
        vincoli = self._scan([self._Dist("fastembed", "0.5.1", ["pillow (>=10.3.0,<11.0.0)"])])
        self.assertEqual(vincoli["pillow"], [("fastembed", "0.5.1", "<11.0.0,>=10.3.0")])

    def test_salta_i_requisiti_senza_versione(self):
        # "pillow" senza specifier non vieta niente: registrarlo bloccherebbe
        # qualunque candidata.
        self.assertEqual(self._scan([self._Dist("x", "1.0", ["pillow"])]), {})

    def test_salta_i_marker_che_non_valgono_qui(self):
        # Un requisito valido solo su un'altra piattaforma non deve contare:
        # il blocco dipenderebbe dall'ambiente sbagliato.
        self.assertEqual(self._scan([self._Dist("x", "1.0", ['pillow<11; python_version < "2.0"'])]), {})

    def test_metadata_illeggibile_non_solleva(self):
        class Rotta:
            @property
            def metadata(self):
                raise RuntimeError("metadata illeggibile")

            version = "1.0"
            requires: tuple[str, ...] = ()

        self.assertEqual(self._scan([Rotta()]), {})


class TestBlockers(unittest.TestCase):
    """`_blockers`: chi vieta la versione candidata, secondo quello che e' installato.

    Caso reale misurato il 2026-10-10: Pillow 12 esiste su PyPI, ma fastembed
    0.5.1 dichiara `pillow<11.0.0` e moviepy 2.2.1 `pillow<12.0`. Il report
    annunciava "pillow 10.4.0 -> 12.3.0 — major version" e invitava a
    `pip install -U pillow`, che pero' resta su 10.x (il resolver non sale oltre
    il tetto) e, con la versione fissata a mano, fallisce con ResolutionImpossible.
    """

    @staticmethod
    def _vincoli():
        """Vincoli come li restituisce `_installed_constraints` (finti, ma della forma vera)."""
        return {
            "pillow": [
                ("fastembed", "0.5.1", "<11.0.0,>=10.3.0"),
                ("moviepy", "2.2.1", "<12.0,>=9.2.0"),
            ],
            "numpy": [("pandas", "2.2.0", ">=1.22.4")],
        }

    def test_versione_vietata_dalle_dipendenze(self):
        motivi = updates._blockers("pillow", "12.3.0", self._vincoli())
        self.assertEqual(len(motivi), 2)
        self.assertIn("fastembed 0.5.1 impone <11.0.0,>=10.3.0", motivi)

    def test_versione_ammessa_non_e_bloccata(self):
        # 10.4.0 soddisfa entrambi gli specifier: e' il motivo per cui pip ci sta,
        # e per cui "-> 12.3.0" non era un'azione possibile.
        self.assertEqual(updates._blockers("pillow", "10.4.0", self._vincoli()), [])

    def test_specifier_minimo_vieta_le_versioni_vecchie(self):
        self.assertEqual(updates._blockers("numpy", "1.0.0", self._vincoli()), ["pandas 2.2.0 impone >=1.22.4"])

    def test_pacchetto_senza_vincoli(self):
        self.assertEqual(updates._blockers("tqdm", "99.0", self._vincoli()), [])

    def test_un_pacchetto_non_blocca_se_stesso(self):
        self.assertEqual(
            updates._blockers("pillow", "12.0.0", {"pillow": [("pillow", "10.4.0", "<11")]}),
            [],
        )

    def test_versione_illeggibile_non_accusa_nessuno(self):
        # Meglio tacere (voce normale) che inventare un blocco.
        self.assertEqual(updates._blockers("pillow", "non-una-versione", self._vincoli()), [])

    def test_nome_normalizzato(self):
        self.assertEqual(len(updates._blockers("Pillow", "12.3.0", self._vincoli())), 2)


class TestProjectConstraints(unittest.TestCase):
    """I cap di requirements.txt/config._REQUIRED_PACKAGES vanno visti dal bloccante.

    La metadata installata dice cosa regge insieme, ma il tetto `av<19` (o
    `pillow<11`) e' dichiarato dal progetto: senza leggerlo, un upgrade che lo
    viola veniva annunciato come installabile.
    """

    def test_vincoli_da_requirements_e_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "strumenti").mkdir()
            req = Path(tmp) / "strumenti" / "requirements.txt"
            req.write_text(
                "# commento\n"
                "av>=12,<19\n"
                "pillow>=10.0.0,<11\n"
                "fastembed==0.5.1\n"
                "foo<1; python_version < '2.0'\n",
                encoding="utf-8",
            )
            with mock.patch("updates.BASE_DIR", Path(tmp)), mock.patch(
                "updates.importlib.metadata.distributions", return_value=[]
            ):
                vincoli = updates._installed_constraints()
        self.assertIn(("requirements.txt", "", "<19,>=12"), vincoli["av"])
        self.assertIn(("config._REQUIRED_PACKAGES", "", "<19,>=12"), vincoli["av"])
        self.assertTrue(any(sorgente == "requirements.txt" for sorgente, _, _ in vincoli["pillow"]))
        # I pin == non sono blocchi: sono gestiti da `pinned` e dal test A/B.
        self.assertNotIn("fastembed", vincoli)
        # Marker che non vale qui: nessun vincolo inventato.
        self.assertNotIn("foo", vincoli)

    def test_candidata_che_viola_un_cap_del_progetto_e_bloccata(self):
        vincoli = {"av": [("requirements.txt", "", "<19,>=12")]}
        motivi = updates._blockers("av", "19.0.1", vincoli)
        self.assertEqual(len(motivi), 1)
        self.assertIn("requirements.txt", motivi[0])
        self.assertIn("<19", motivi[0])


class TestCheckUpdates(_TempCacheMixin, unittest.TestCase):
    def test_fresh_cache_skips_network(self):
        self.cache_path.write_text(
            json.dumps({"ts": 1e15, "outdated": [{"name": "x", "installed": "1", "latest": "2"}]}),
            encoding="utf-8",
        )
        with mock.patch("updates._latest_version_pypi") as net:
            result = updates.check_updates(ttl_hours=6)
            net.assert_not_called()
        self.assertEqual(len(result), 1)

    def test_expired_cache_queries_network(self):
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        with mock.patch(
            "updates._latest_version_pypi",
            side_effect=lambda p: {"numpy": "9.9.9", "tqdm": "1.0.0"}.get(p),
        ), mock.patch("updates._installed_version", side_effect=lambda p: {"numpy": "1.0.0"}.get(p)):
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["name"], "numpy")
        self.assertEqual(result[0]["latest"], "9.9.9")

    def test_network_down_is_not_cached_as_all_updated(self):
        """PyPI irraggiungibile non può diventare "tutti aggiornati" in cache.

        Prima: ogni pacchetto dava None, la lista restava vuota, la cache
        veniva scritta comunque e la run successiva (entro TTL) stampava
        "tutti aggiornati" — per 6 ore, indistinguibile dal caso in cui la rete
        funziona davvero. Ora la cache non viene scritta e l'avviso dice
        perché non è stato possibile verificare.
        """
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        prima = self.cache_path.read_text(encoding="utf-8")
        with mock.patch("updates._latest_version_pypi", return_value=None), mock.patch(
            "updates._installed_version", return_value="1.0.0"
        ):
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual(result, [])
        # la cache NON deve essere stata riscritta: il TTL non consuma il check,
        # quindi la run successiva ritenta invece di fidarsi di un "tutto
        # aggiornato" che non e' mai stato verificato
        self.assertEqual(self.cache_path.read_text(encoding="utf-8"), prima)

    def test_partial_network_failure_still_reports_real_updates(self):
        # Se qualcuno risponde, il report e' utilizzabile: i pacchetti senza
        # risposta vengono solo scartati (con un debug), non tuteliamo tutto.
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        with mock.patch(
            "updates._latest_version_pypi",
            side_effect=lambda p: "9.9.9" if p == "numpy" else None,
        ), mock.patch("updates._installed_version", return_value="1.0.0"):
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual([d["name"] for d in result], ["numpy"])
        self.assertTrue(self.cache_path.exists())

    def test_la_versione_bloccata_viene_marcata(self):
        """Una candidata vietata dalle dipendenze installate si marca `blocked`.

        PyPI risponde "esiste" e basta: senza il confronto con la metadata
        installata il report non puo' sapere che pip non ci arriverebbe.
        """
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        vincoli = {"pillow": [("fastembed", "0.5.1", "<11.0.0,>=10.3.0")]}
        with mock.patch(
            "updates._latest_version_pypi", side_effect=lambda p: "12.3.0" if p == "pillow" else None
        ), mock.patch(
            "updates._installed_version", side_effect=lambda p: "10.4.0" if p == "pillow" else None
        ), mock.patch("updates._installed_constraints", return_value=vincoli):
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual([d["name"] for d in result], ["pillow"])
        self.assertEqual(result[0]["blocked"], ["fastembed 0.5.1 impone <11.0.0,>=10.3.0"])

    def test_i_vincoli_si_leggono_una_volta_sola(self):
        # Una scansione della metadata per TUTTI i candidati, non una a testa.
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        with mock.patch("updates._latest_version_pypi", return_value="9.9.9"), mock.patch(
            "updates._installed_version", return_value="1.0.0"
        ), mock.patch("updates._installed_constraints", return_value={}) as scan:
            result = updates.check_updates(ttl_hours=6)
        scan.assert_called_once()
        self.assertGreater(len(result), 1)

    def test_cap_del_progetto_blocca_l_upgrade(self):
        """av 19 e' fuori dal cap `av<19`: va marcato blocked senza metadata di terzi."""
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "strumenti").mkdir()
            (Path(tmp) / "strumenti" / "requirements.txt").write_text("av>=12,<19\n", encoding="utf-8")
            with mock.patch("updates.BASE_DIR", Path(tmp)), mock.patch(
                "updates.importlib.metadata.distributions", return_value=[]
            ), mock.patch(
                "updates._latest_version_pypi", side_effect=lambda p: "19.0.1" if p == "av" else None
            ), mock.patch("updates._installed_version", side_effect=lambda p: "18.0.1" if p == "av" else None):
                result = updates.check_updates(ttl_hours=6)
        self.assertEqual([d["name"] for d in result], ["av"])
        self.assertTrue(any("requirements.txt" in motivo for motivo in result[0]["blocked"]))

    def test_cache_hit_con_installata_cambiata_rifa_il_controllo(self):
        """Entro TTL, ma l'installata e' cambiata: NON si rinnova una cache vuota.

        Caso reale: pip ha installato, health-check ko, cache mantenuta. Al prossimo
        avvio la voce sembra stale; il vecchio codice scriveva ts=now con
        outdated=[] e diceva "tutti aggiornati" per 6 ore senza aver verificato.
        Ora la cache si invalida e il controllo si rifa' subito.
        """
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [{"name": "numpy", "installed": "1.0.0", "latest": "9.9.9"}],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch(
            "updates._installed_version",
            side_effect=lambda p: "2.0.0" if p == "numpy" else None,
        ), mock.patch(
            "updates._latest_version_pypi",
            side_effect=lambda p: "9.9.9" if p == "numpy" else None,
        ) as net:
            result = updates.check_updates(ttl_hours=6)
        net.assert_called()
        self.assertEqual([d["name"] for d in result], ["numpy"])
        # La cache riscritta riflette il controllo appena fatto (installata
        # aggiornata), non un timestamp fresco con la lista vuota.
        dati = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertEqual(dati["outdated"][0]["installed"], "2.0.0")

    def test_installed_none_non_e_conteggiato_come_errore_rete(self):
        """Pacchetto non installato: si salta, senza avvisare che PyPI e' down."""
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        with mock.patch("updates._latest_version_pypi", return_value="9.9.9"), mock.patch(
            "updates._installed_version", return_value=None
        ), mock.patch("updates.log") as log:
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual(result, [])
        avvisi = " ".join(str(a) for c in log.warning.call_args_list for a in c.args)
        self.assertNotIn("PyPI non raggiungibile", avvisi)

    def test_latest_none_avvisa_e_non_scrive_cache(self):
        """Solo `latest is None` (PyPI muto) fa scattare l'avviso di rete."""
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        with mock.patch("updates._latest_version_pypi", return_value=None), mock.patch(
            "updates._installed_version", return_value="1.0.0"
        ), mock.patch("updates.log") as log:
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual(result, [])
        avvisi = " ".join(str(a) for c in log.warning.call_args_list for a in c.args)
        self.assertIn("PyPI non raggiungibile", avvisi)

    def test_rete_down_con_pacchetti_opzionali_non_installati_non_scrive_cache(self):
        """ARM: i pacchetti opzionali mancano; con la rete down non dire 'tutti aggiornati'.

        Il denominatore e' quello dei pacchetti INSTALLATI: confrontare con
        len(_PACKAGES) faceva scattare la cache vuota quando solo una parte dei
        pacchetti era presente (e nessuno rispondeva).
        """
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        prima = self.cache_path.read_text(encoding="utf-8")
        installati = {"numpy", "tqdm"}
        with mock.patch("updates._latest_version_pypi", return_value=None), mock.patch(
            "updates._installed_version",
            side_effect=lambda p: "1.0.0" if p in installati else None,
        ), mock.patch("updates.log") as log:
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual(result, [])
        self.assertEqual(self.cache_path.read_text(encoding="utf-8"), prima)
        self.assertTrue(log.warning.called)
        avviso = log.warning.call_args_list[0]
        self.assertIn("PyPI non raggiungibile", str(avviso.args[0]))
        self.assertEqual(avviso.args[1:], (2, 2))  # 2 installati senza risposta su 2 installati

    def test_fallimento_parziale_senza_aggiornamenti_non_scrive_cache_vuota(self):
        """Se un pacchetto installato non risponde, non certificare 'tutti aggiornati'."""
        self.cache_path.write_text(json.dumps({"ts": 0, "outdated": []}), encoding="utf-8")
        prima = self.cache_path.read_text(encoding="utf-8")
        with mock.patch(
            "updates._latest_version_pypi",
            side_effect=lambda p: "1.0.0" if p == "numpy" else None,
        ), mock.patch("updates._installed_version", return_value="1.0.0"):
            result = updates.check_updates(ttl_hours=6)
        self.assertEqual(result, [])
        self.assertEqual(self.cache_path.read_text(encoding="utf-8"), prima)


class TestReadCache(_TempCacheMixin, unittest.TestCase):
    def test_timestamp_stringa_restituisce_cache_vuota(self):
        """Un ts non numerico faceva TypeError e bloccava main()."""
        self.cache_path.write_text(
            json.dumps({"ts": "non-un-numero", "outdated": [{"name": "x"}]}), encoding="utf-8"
        )
        self.assertEqual(updates._read_cache(), {})

    def test_timestamp_numerico_valido(self):
        self.cache_path.write_text(json.dumps({"ts": 1e15, "outdated": []}), encoding="utf-8")
        self.assertEqual(updates._read_cache()["ts"], 1e15)

    def test_timestamp_intero_enorme_restituisce_cache_vuota(self):
        self.cache_path.write_text(
            '{"ts": ' + "9" * 400 + ', "outdated": [{"name": "x"}]}', encoding="utf-8"
        )
        self.assertEqual(updates._read_cache(), {})


class TestIsNewer(unittest.TestCase):
    """Confronto delle versioni per ORDINE, non per disuguaglianza di stringhe.

    `latest != installed` segnalava come outdated anche un downgrade e ogni
    versione con suffisso locale, quindi pacchetti gia' aggiornati finivano in
    _upgradable e l'utente veniva invitato a reinstallarli a ogni run.
    """

    def test_real_upgrades(self):
        for latest, installed in [("1.28.0", "1.27.0"), ("2.5.1", "2.5.0"), ("0.5.1", "0.4.9"), ("1.10.0", "1.9.0")]:
            with self.subTest(latest=latest, installed=installed):
                self.assertTrue(updates._is_newer(latest, installed))

    def test_downgrade_is_not_an_upgrade(self):
        self.assertFalse(updates._is_newer("1.26.3", "1.27.0"))

    def test_local_version_is_not_an_upgrade(self):
        # 2.5.0+cu124 e' piu' recente di 2.5.0: va lasciata stare (succede
        # con torch/cuda, openvino e pacchetti vendorizzati).
        self.assertFalse(updates._is_newer("2.5.0", "2.5.0+cu124"))

    def test_same_version(self):
        self.assertFalse(updates._is_newer("1.0.0", "1.0.0"))

    def test_unparseable_is_treated_as_newer(self):
        # Meglio segnalare un aggiornamento reale che perderlo.
        self.assertTrue(updates._is_newer("qualcosa", "1.0.0"))


class TestPrintUpdates(unittest.TestCase):
    def test_no_updates(self):
        with mock.patch("config.log.info") as info:
            updates.print_updates([])
        self.assertTrue(any("aggiornati" in str(c.args) for c in info.call_args_list))

    def test_with_updates_marks_pinned(self):
        data = [
            {"name": "fastembed", "installed": "0.5.1", "latest": "0.8.0", "pinned": True, "note": "pin"},
            {"name": "tqdm", "installed": "1.0", "latest": "1.1", "pinned": False, "note": ""},
        ]
        with mock.patch("config.log.info") as info:
            updates.print_updates(data)
        full = [" ".join(str(a) for a in c.args) for c in info.call_args_list]
        self.assertTrue(any("fastembed" in line and "pin" in line for line in full))
        self.assertTrue(any("tqdm" in line for line in full))

    def test_la_voce_bloccata_spiega_e_non_invita(self):
        """Chi e' bloccato si legge nel report, ma non entra nell'invito a `pip install -U`.

        Un invito a un comando che non porta alla versione annunciata e' peggio
        del silenzio: l'utente lo esegue, non succede nulla e la segnalazione si
        ripresenta identica alla run successiva.
        """
        data = [
            {
                "name": "pillow",
                "installed": "10.4.0",
                "latest": "12.3.0",
                "pinned": False,
                "major": True,
                "note": "",
                "blocked": [
                    "fastembed 0.5.1 impone <11.0.0,>=10.3.0",
                    "moviepy 2.2.1 impone <12.0,>=9.2.0",
                ],
            },
            {
                "name": "tqdm",
                "installed": "4.66.0",
                "latest": "4.67.0",
                "pinned": False,
                "major": False,
                "note": "",
                "blocked": [],
            },
        ]
        with mock.patch("config.log.info") as info:
            updates.print_updates(data)
        full = [" ".join(str(a) for a in c.args) for c in info.call_args_list]

        righe_pillow = [line for line in full if "pillow" in line and "->" in line]
        self.assertEqual(len(righe_pillow), 1)
        # il motivo vince sull'etichetta "major version": dice perche' non c'e' niente da fare
        self.assertIn("bloccato da fastembed 0.5.1 impone <11.0.0,>=10.3.0", righe_pillow[0])
        self.assertIn("+1", righe_pillow[0])  # il secondo bloccante si conta, non si nasconde
        self.assertNotIn("major version", righe_pillow[0])

        # l'avviso finale nomina i bloccati (trasparenza) ma non li propone
        avvisi = [line for line in full if "Non disponibili in questo ambiente" in line]
        self.assertEqual(len(avvisi), 1)
        self.assertIn("pillow", avvisi[0])
        self.assertTrue(any("pip install -U" in line for line in full))  # per tqdm

    def test_solo_voci_bloccate_niente_invito(self):
        data = [
            {
                "name": "pillow",
                "installed": "10.4.0",
                "latest": "12.3.0",
                "pinned": False,
                "major": True,
                "note": "",
                "blocked": ["fastembed 0.5.1 impone <11.0.0,>=10.3.0"],
            }
        ]
        with mock.patch("config.log.info") as info:
            updates.print_updates(data)
        full = [" ".join(str(a) for a in c.args) for c in info.call_args_list]
        self.assertFalse(any("pip install -U" in line for line in full))
        self.assertTrue(any("bloccato" in line for line in full))


class TestUpgradable(unittest.TestCase):
    def test_filters_pinned(self):
        data = [
            {"name": "numpy", "pinned": False},
            {"name": "fastembed", "pinned": True},
        ]
        names = [d["name"] for d in updates._upgradable(data)]
        self.assertEqual(names, ["numpy"])

    def test_filters_major_jump(self):
        data = [
            {"name": "pillow", "pinned": False, "major": True},
            {"name": "tqdm", "pinned": False, "major": False},
        ]
        names = [d["name"] for d in updates._upgradable(data)]
        self.assertEqual(names, ["tqdm"])

    def test_no_pinned_left(self):
        self.assertEqual(updates._upgradable([{"name": "fastembed", "pinned": True}]), [])

    def test_filters_blocked(self):
        # Non e' una scelta come i pinnati: e' un aggiornamento che non esiste,
        # quindi non va offerto (ne' ora ne' alla prossima run).
        data = [
            {
                "name": "pillow",
                "pinned": False,
                "major": False,
                "blocked": ["fastembed 0.5.1 impone <11.0.0,>=10.3.0"],
            },
            {"name": "tqdm", "pinned": False, "major": False, "blocked": []},
        ]
        names = [d["name"] for d in updates._upgradable(data)]
        self.assertEqual(names, ["tqdm"])


class TestFrozenReasons(unittest.TestCase):
    """I motivi per cui una voce non si aggiorna: sono il complemento di `_upgradable`.

    Se i due elenchi divergessero, la diagnostica spiegherebbe cose diverse da quelle
    che il report esclude: il test qui sotto è il guardiano di quell'uguaglianza.
    """

    def test_nessun_motivo_se_si_aggiorna(self):
        self.assertEqual(updates._frozen_reasons({"pinned": False, "major": False, "blocked": []}), [])

    def test_bloccato(self):
        self.assertEqual(
            updates._frozen_reasons({"pinned": False, "major": False, "blocked": ["x impone <1"]}),
            ["bloccato dalle dipendenze installate"],
        )

    def test_motivi_multipli(self):
        motivi = updates._frozen_reasons({"pinned": True, "major": True, "blocked": ["x impone <1"]})
        self.assertEqual(len(motivi), 3)
        # il blocco è il motivo più forte: va letto per primo
        self.assertIn("bloccato", motivi[0])

    def test_fermi_e_aggiornabili_non_si_sovrappongono(self):
        for d in (
            {"name": "a", "pinned": False, "major": False, "blocked": []},
            {"name": "b", "pinned": True, "major": False, "blocked": []},
            {"name": "c", "pinned": False, "major": True, "blocked": []},
            {"name": "d", "pinned": False, "major": False, "blocked": ["x impone <1"]},
            {"name": "e", "pinned": True, "major": True, "blocked": ["x impone <1"]},
        ):
            with self.subTest(nome=d["name"]):
                self.assertEqual(
                    bool(updates._frozen_reasons(d)),
                    d not in updates._upgradable([d]),
                    "una voce ferma deve essere esattamente una voce non aggiornabile",
                )


class TestIsMajorJump(unittest.TestCase):
    def test_minor_is_not_major(self):
        self.assertFalse(updates._is_major_jump("10.4.0", "10.5.0"))

    def test_patch_is_not_major(self):
        self.assertFalse(updates._is_major_jump("1.28.0", "1.28.2"))

    def test_major_jump(self):
        self.assertTrue(updates._is_major_jump("10.4.0", "12.3.0"))

    def test_unparseable_is_cautious(self):
        self.assertTrue(updates._is_major_jump("unknown", "12.0.0"))


# Caso reale misurato il 2026-10-10, nella forma che produce `_installed_constraints`:
# pillow 12 esiste, ma fastembed 0.5.1 e moviepy 2.2.1 la escludono.
_VINCOLI_PILLOW = [
    ("fastembed", "0.5.1", "<11.0.0,>=10.3.0"),
    ("moviepy", "2.2.1", "<12.0,>=9.2.0"),
    ("ImageIO", "2.38.0", ">=8.3.2"),
    ("pytesseract", "0.3.13", ">=8.0.0"),
]
_VERSIONI_PILLOW = ["8.0.0", "9.2.0", "10.3.0", "10.4.0", "11.0.0", "11.3.0", "12.3.0"]


def _voce_pillow():
    """La voce che `diagnose_frozen_packages` produce per pillow (caso reale)."""
    with mock.patch("updates._is_pinned", side_effect=lambda nome: nome == "fastembed"):
        voce = updates._frozen_diagnosis(
            "pillow", "10.4.0", "12.3.0", list(_VINCOLI_PILLOW), list(_VERSIONI_PILLOW)
        )
    voce["reasons"] = ["bloccato dalle dipendenze installate", "salto di major version"]
    return voce


class TestAllCompatibleVersions(unittest.TestCase):
    """L'elenco COMPLETO delle versioni installabili, che serve alla diagnostica.

    È lo stesso filtro di `_latest_compatible` (regola unica in `_installable_releases`):
    l'ultimo test lo verifica per costruzione, così le due funzioni non possono divergere
    su cosa è installabile.
    """

    def test_ordine_crescente(self):
        data = _pypi(**{"2.0.0": [_file()], "1.0.0": [_file()], "1.10.0": [_file()]})
        self.assertEqual(updates._all_compatible_versions(data), ["1.0.0", "1.10.0", "2.0.0"])

    def test_salta_pre_release_yanked_e_python_incompatibile(self):
        data = _pypi(
            **{
                "1.0.0": [_file()],
                "2.0.0b1": [_file()],
                "3.0.0": [_file(yanked=True)],
                "4.0.0": [_file(requires_python=_PY_IRRAGGIUNGIBILE)],
            }
        )
        self.assertEqual(updates._all_compatible_versions(data), ["1.0.0"])

    def test_nessuna_versione_utilizzabile(self):
        self.assertEqual(updates._all_compatible_versions(_pypi(**{"1.0.0": []})), [])

    def test_la_piu_alta_e_la_stessa_che_dice_latest_compatible(self):
        # invariante fra le due funzioni: se divergessero, il "tetto" della diagnostica
        # e l'aggiornamento annunciato dal report parlerebbero di due liste diverse
        data = _pypi(
            **{"1.0.0": [_file()], "1.5.0": [_file()], "2.0.0b1": [_file()], "3.0.0": [_file(yanked=True)]}
        )
        self.assertEqual(updates._all_compatible_versions(data)[-1], updates._latest_compatible(data))


class TestMaxSatisfying(unittest.TestCase):
    """`_max_satisfying`: la più alta versione che TUTTI i vincoli accettano.

    È il mattone del "fin dove si arriva": il tetto effettivo e l'effetto di ogni singolo
    vincolo si calcolano entrambi qui, quindi una sua svista falserebbe ogni riga del
    referto.
    """

    def test_la_piu_alta_che_soddisfa_tutti(self):
        self.assertEqual(updates._max_satisfying(_VERSIONI_PILLOW, ["<11.0.0,>=10.3.0", ">=8.3.2"]), "10.4.0")

    def test_senza_vincoli_e_la_piu_alta_in_assoluto(self):
        self.assertEqual(updates._max_satisfying(_VERSIONI_PILLOW, []), "12.3.0")

    def test_nessuna_versione_soddisfa(self):
        self.assertIsNone(updates._max_satisfying(_VERSIONI_PILLOW, [">=13.0"]))

    def test_versioni_non_note_non_sono_impossibile(self):
        # None da entrambe le parti: il chiamante distingue "non lo so" da "impossibile"
        # guardando `versions is None` (vedi `versions_known`), quindi il contratto è che
        # l'elenco non disponibile torni None e non una lista vuota
        self.assertIsNone(updates._max_satisfying(None, [">=1"]))
        self.assertIsNone(updates._max_satisfying([], [">=1"]))

    def test_specifier_illeggibile_ignorato(self):
        # stesso criterio di _blockers: un vincolo scritto male non produce un verdetto
        self.assertEqual(updates._max_satisfying(["1.0.0"], ["!=boh", ">=0.5"]), "1.0.0")

    def test_versioni_illeggibili_saltate(self):
        self.assertEqual(updates._max_satisfying(["boh", "1.0.0"], [">=0.1"]), "1.0.0")


class TestFrozenDiagnosis(unittest.TestCase):
    """Il calcolo puro del referto: tetto effettivo ed effetto di ogni singolo vincolo."""

    # `versions=None` è un caso del contratto (PyPI non ha risposto), quindi il default
    # non può essere None: va passato esplicitamente da chi lo vuole testare.
    def _diagnosi(self, vincoli=None, versions=_VERSIONI_PILLOW):
        with mock.patch("updates._is_pinned", side_effect=lambda nome: nome == "fastembed"):
            return updates._frozen_diagnosis(
                "pillow",
                "10.4.0",
                "12.3.0",
                list(_VINCOLI_PILLOW if vincoli is None else vincoli),
                list(versions) if versions is not None else None,
            )

    def test_tetto_effettivo(self):
        # non 12.3.0: il tetto è la più alta che TUTTI i vincoli accettano
        self.assertEqual(self._diagnosi()["ceiling"], "10.4.0")

    def test_solo_i_vincoli_che_escludono_la_candidata(self):
        self.assertEqual([c[0] for c in self._diagnosi()["excluders"]], ["fastembed", "moviepy"])

    def test_leve_una_per_volta(self):
        # sciogliendo moviepy non si guadagna nulla: il tetto resta quello di fastembed
        leva = self._diagnosi()["levers"]
        self.assertEqual([(m["by"], m["reachable"]) for m in leva], [("fastembed", "11.3.0"), ("moviepy", "10.4.0")])

    def test_leva_su_un_pacchetto_a_sua_volta_pinnato(self):
        # il muro di pillow è il pin di fastembed: senza dirlo, la diagnostica manderebbe
        # a cercare la leva nel posto sbagliato
        leva = self._diagnosi()["levers"]
        self.assertTrue(leva[0]["source_pinned"])
        self.assertFalse(leva[1]["source_pinned"])

    def test_pin_del_progetto_e_una_leva_a_se(self):
        d = self._diagnosi(vincoli=[(updates._PIN_SOURCE, "", "==0.5.1")], versions=["0.5.1", "0.9.0"])
        self.assertEqual(d["ceiling"], "0.5.1")
        self.assertTrue(d["levers"][0]["project_pin"])
        self.assertFalse(d["levers"][0]["source_pinned"])
        self.assertEqual(d["levers"][0]["reachable"], "0.9.0")

    def test_versioni_non_note(self):
        d = self._diagnosi(versions=None)
        self.assertFalse(d["versions_known"])
        self.assertIsNone(d["ceiling"])
        self.assertIsNone(d["levers"][0]["reachable"])
        # i vincoli locali restano: si possono comunque elencare, quelli non dipendono da PyPI
        self.assertEqual(len(d["constraints"]), 4)

    def test_nessun_vincolo_esclude(self):
        d = self._diagnosi(vincoli=[("pytesseract", "0.3.13", ">=8.0.0")])
        self.assertEqual(d["excluders"], [])
        self.assertEqual(d["levers"], [])
        self.assertEqual(d["ceiling"], "12.3.0")


def _righe_log(info):
    """Le righe di log come le legge un test: stringa di formato + argomenti, uniti."""
    return [" ".join(str(a) for a in c.args) for c in info.call_args_list]


class TestDiagnoseFrozenPackages(unittest.TestCase):
    """La parte con I/O: quali voci si diagnosticano, e con quali vincoli."""

    @staticmethod
    def _voci():
        """Cosa ha trovato il check aggiornamenti: un aggiornabile e due voci ferme."""
        return [
            {
                "name": "tqdm",
                "installed": "4.66.0",
                "latest": "4.67.0",
                "pinned": False,
                "major": False,
                "note": "",
                "blocked": [],
            },
            {
                "name": "pillow",
                "installed": "10.4.0",
                "latest": "12.3.0",
                "pinned": False,
                "major": True,
                "note": "",
                "blocked": ["fastembed 0.5.1 impone <11.0.0,>=10.3.0"],
            },
        ]

    def test_si_diagnosticano_solo_i_fermi(self):
        with mock.patch("updates.check_updates", return_value=self._voci()), mock.patch(
            "updates._installed_constraints",
            return_value={"pillow": [("fastembed", "0.5.1", "<11.0.0,>=10.3.0")]},
        ), mock.patch("updates._available_versions", return_value=["10.4.0", "12.3.0"]), mock.patch(
            "updates._pinned_requirement", return_value=None
        ), mock.patch("updates._is_pinned", return_value=False):
            diagnosi = updates.diagnose_frozen_packages()
        # tqdm si aggiorna da solo: non c'e' niente da spiegare
        self.assertEqual([d["name"] for d in diagnosi], ["pillow"])
        self.assertEqual(
            diagnosi[0]["reasons"], ["bloccato dalle dipendenze installate", "salto di major version"]
        )

    def test_il_pin_del_progetto_entra_fra_i_vincoli(self):
        # senza il pin, un pacchetto fermo per scelta del progetto sembrerebbe fermo
        # senza motivo
        voci = [dict(self._voci()[1], name="fastembed", pinned=True)]
        with mock.patch("updates.check_updates", return_value=voci), mock.patch(
            "updates._installed_constraints", return_value={}
        ), mock.patch("updates._available_versions", return_value=["0.5.1", "0.9.0"]), mock.patch(
            "updates._pinned_requirement", return_value="==0.5.1"
        ), mock.patch("updates._is_pinned", return_value=True):
            diagnosi = updates.diagnose_frozen_packages()
        self.assertEqual(diagnosi[0]["constraints"], [(updates._PIN_SOURCE, "", "==0.5.1")])
        self.assertEqual(diagnosi[0]["ceiling"], "0.5.1")

    def test_niente_fermo_non_scansiona_la_metadata(self):
        with mock.patch("updates.check_updates", return_value=[self._voci()[0]]), mock.patch(
            "updates._installed_constraints"
        ) as scan:
            self.assertEqual(updates.diagnose_frozen_packages(), [])
        scan.assert_not_called()


class TestPrintFrozenDiagnosis(unittest.TestCase):
    """Il referto: si legge chi vincola cosa, e non si invita a installare niente."""

    def test_nessun_fermo(self):
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([])
        self.assertTrue(any("Nessun pacchetto fermo" in riga for riga in _righe_log(info)))

    def test_mostra_chi_vincola_e_chi_ammette(self):
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([_voce_pillow()])
        testo = "\n".join(_righe_log(info))
        self.assertIn("fastembed", testo)
        self.assertIn("esclude 12.3.0", testo)
        self.assertIn("ammette 12.3.0", testo)

    def test_tetto_e_leve(self):
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([_voce_pillow()])
        righe = _righe_log(info)
        testo = "\n".join(righe)
        tetti = [riga for riga in righe if "tetto" in riga]
        self.assertEqual(len(tetti), 1)
        self.assertIn("10.4.0", tetti[0])  # il tetto, non la candidata
        self.assertIn("vanno sciolti 2 vincoli", testo)
        # una leva per vincolo, con la versione che si raggiungerebbe sciogliendo quello
        self.assertTrue(any("senza" in r and "fastembed" in r and "11.3.0" in r for r in righe))
        self.assertTrue(any("senza" in r and "moviepy" in r and "nessun guadagno" in r for r in righe))
        self.assertIn("a sua volta pinnato dal progetto", testo)

    def test_non_invita_a_installare(self):
        # e' un referto: niente comandi da copiare, nessuna domanda. Chi legge deve
        # capire cosa lo frena, non ricevere un altro suggerimento da eseguire.
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([_voce_pillow()])
        self.assertFalse(any("pip install" in riga for riga in _righe_log(info)))

    def test_senza_versioni_dice_che_non_sa(self):
        voce = _voce_pillow()
        voce["versions_known"] = False
        voce["ceiling"] = None
        for leva in voce["levers"]:
            leva["reachable"] = None
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([voce])
        testo = "\n".join(_righe_log(info))
        self.assertIn("tetto non calcolabile", testo)
        self.assertIn("non calcolabile (PyPI non ha risposto)", testo)
        self.assertNotIn("nessun guadagno", testo)

    def test_major_senza_vincoli_escludenti(self):
        # un salto di major non ha bisogno di colpevoli: la candidata è installabile, è
        # il tool che non la fa da solo. Il referto lo dice invece di lasciare il vuoto.
        voce = updates._frozen_diagnosis(
            "numpy", "1.26.0", "2.0.0", [("pandas", "2.2.0", ">=1.22.4")], ["1.26.0", "2.0.0"]
        )
        voce["reasons"] = ["salto di major version"]
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([voce])
        testo = "\n".join(_righe_log(info))
        self.assertIn("non è esclusa da nessun vincolo", testo)
        self.assertIn("il freno è la riga 'motivo'", testo)

    def test_pin_del_progetto(self):
        voce = updates._frozen_diagnosis(
            "fastembed", "0.5.1", "0.9.0", [(updates._PIN_SOURCE, "", "==0.5.1")], ["0.5.1", "0.9.0"]
        )
        voce["reasons"] = ["pinnato dal progetto"]
        with mock.patch("config.log.info") as info:
            updates.print_frozen_diagnosis([voce])
        testo = "\n".join(_righe_log(info))
        self.assertIn("pin del progetto", testo)
        self.assertIn("scelta del progetto", testo)
        self.assertIn("va sciolto 1 vincolo", testo)


class TestRunFrozenReport(unittest.TestCase):
    """La diagnostica e' un referto: non chiede conferme e non installa niente."""

    def test_non_chiede_e_non_installa(self):
        with mock.patch("updates.diagnose_frozen_packages", return_value=[]) as diag, mock.patch(
            "updates.print_frozen_diagnosis"
        ) as stampa, mock.patch("builtins.input") as inp, mock.patch("updates._pip_upgrade") as upg:
            updates.run_frozen_report()
        diag.assert_called_once_with(ttl_hours=0.0)
        stampa.assert_called_once_with([])
        inp.assert_not_called()
        upg.assert_not_called()


class TestRunUpdateCheck(_TempCacheMixin, unittest.TestCase):
    def test_no_updates_no_prompt(self):
        self.cache_path.write_text(json.dumps({"ts": 1e15, "outdated": []}), encoding="utf-8")
        with mock.patch("builtins.input") as inp, mock.patch("updates._pip_upgrade") as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
            inp.assert_not_called()
            upg.assert_not_called()

    def test_prompt_yes_upgrades_non_pinned(self):
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {"name": "numpy", "installed": "1", "latest": "2", "pinned": False, "note": ""},
                        {"name": "fastembed", "installed": "1", "latest": "2", "pinned": True, "note": "pin"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="s"), mock.patch("updates._pip_upgrade") as upg, mock.patch(
            "updates._run_pinned_ab_test", return_value=None
        ):
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_called_once_with(["numpy==2"])
        self.assertFalse(self.cache_path.exists())

    def test_upgrade_fallito_non_invalida_la_cache(self):
        """Con health-check ko la cache resta: non si perde il controllo gia' fatto."""
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {"name": "numpy", "installed": "1", "latest": "2", "pinned": False, "note": ""},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="s"), mock.patch(
            "updates._pip_upgrade", return_value=False
        ) as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_called_once_with(["numpy==2"])
        self.assertTrue(self.cache_path.exists())

    def test_pinned_equivalent_included_in_upgrade(self):
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {"name": "fastembed", "installed": "1", "latest": "2", "pinned": True, "note": "pin"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="s"), mock.patch("updates._pip_upgrade") as upg, mock.patch(
            "updates._run_pinned_ab_test", return_value="EQUIVALENTE"
        ), mock.patch("updates._aggiorna_pin") as pin:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_called_once_with(["fastembed==2"])
        # Il pin va persistito, ma i test non devono mai scrivere davvero
        # requirements.txt né il file di override nella cache.
        pin.assert_called_once_with({"fastembed": "2"})

    def test_pinned_divergent_stays_pinned(self):
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {"name": "fastembed", "installed": "1", "latest": "2", "pinned": True, "note": "pin"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="s"), mock.patch("updates._pip_upgrade") as upg, mock.patch(
            "updates._run_pinned_ab_test", return_value="DIVERGENTE"
        ):
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_not_called()

    def test_gate_no_skips_ab_and_leaves_pinned(self):
        """Risposta N al cancello: nessun test A/B, pinnati come ora."""
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {"name": "fastembed", "installed": "1", "latest": "2", "pinned": True, "note": "pin"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="n"), mock.patch("updates._pip_upgrade") as upg, mock.patch(
            "updates._run_pinned_ab_test"
        ) as ab:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        ab.assert_not_called()
        upg.assert_not_called()

    def test_major_not_upgraded_automatically(self):
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {
                            "name": "pillow",
                            "installed": "10.4.0",
                            "latest": "12.3.0",
                            "pinned": False,
                            "major": True,
                            "note": "",
                        },
                        {
                            "name": "tqdm",
                            "installed": "1.0",
                            "latest": "1.1",
                            "pinned": False,
                            "major": False,
                            "note": "",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="s"), mock.patch("updates._pip_upgrade") as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_called_once_with(["tqdm==1.1"])

    def test_prompt_no_skips(self):
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {"name": "tqdm", "installed": "1.0", "latest": "1.1", "pinned": False, "note": ""},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("builtins.input", return_value="n"), mock.patch("updates._pip_upgrade") as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_not_called()

    def test_bloccato_non_viene_offerto(self):
        """Se l'unico candidato e' bloccato non si chiede niente, perche' non c'e' cosa installare."""
        self._cache_con_bloccato(solo_pillow=True)
        with mock.patch("builtins.input") as inp, mock.patch("updates._pip_upgrade") as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        inp.assert_not_called()
        upg.assert_not_called()

    def test_bloccato_escluso_dal_batch(self):
        # I bloccati non viaggiano insieme agli aggiornabili: si aggiorna tqdm,
        # pillow no (e la cache si invalida solo se qualcosa e' stato installato).
        self._cache_con_bloccato(solo_pillow=False)
        with mock.patch("builtins.input", return_value="s"), mock.patch("updates._pip_upgrade") as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        upg.assert_called_once_with(["tqdm==4.67.0"])

    def test_ab_script_esiste_dove_lo_cerca_il_test(self):
        """Il percorso dello script A/B deve esistere davvero.

        Dopo lo spostamento del codice in src/ il vecchio percorso non
        esisteva più e il verdetto era sempre "test non disponibile".
        """
        from config import BASE_DIR

        candidati = [
            BASE_DIR / "src" / "scripts" / "check_fastembed_upgrade.py",
            BASE_DIR / "scripts" / "check_fastembed_upgrade.py",
        ]
        self.assertTrue(any(p.exists() for p in candidati))

    def test_pinnato_bloccato_non_fa_il_test_ab(self):
        """Un pinnato bloccato non finisce nel test A/B.

        Il test crea una venv temporanea e installa il candidato: se il grafo
        delle dipendenze non lo installa, il verdetto non sarebbe spendibile.
        """
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": 1e15,
                    "outdated": [
                        {
                            "name": "fastembed",
                            "installed": "0.5.1",
                            "latest": "0.8.0",
                            "pinned": True,
                            "major": True,
                            "note": "pin",
                            "blocked": ["qualcosa 1.0 impone <0.6"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("updates._run_pinned_ab_test") as ab, mock.patch("builtins.input") as inp, mock.patch(
            "updates._pip_upgrade"
        ) as upg:
            updates.run_update_check(ttl_hours=6, ask_to_update=True)
        ab.assert_not_called()
        inp.assert_not_called()
        upg.assert_not_called()

    def _cache_con_bloccato(self, *, solo_pillow: bool) -> None:
        """Cache con pillow bloccato (major, ma non pinnato) e, se richiesto, tqdm aggiornabile."""
        outdated = [
            {
                "name": "pillow",
                "installed": "10.4.0",
                "latest": "12.3.0",
                "pinned": False,
                "major": True,
                "note": "",
                "blocked": ["fastembed 0.5.1 impone <11.0.0,>=10.3.0"],
            }
        ]
        if not solo_pillow:
            outdated.append(
                {
                    "name": "tqdm",
                    "installed": "4.66.0",
                    "latest": "4.67.0",
                    "pinned": False,
                    "major": False,
                    "note": "",
                    "blocked": [],
                }
            )
        self.cache_path.write_text(json.dumps({"ts": 1e15, "outdated": outdated}), encoding="utf-8")


class TestBootstrapEnvBlocked(unittest.TestCase):
    """Bootstrap: solo gli errori di ambiente contano come "installato ma
    bloccato"; un ModuleNotFoundError (pacchetto o dipendenza davvero
    mancante) deve essere segnalato come mancante e quindi installato."""

    def test_missing_package_is_not_blocked(self):
        from config import _is_env_blocked_import

        self.assertFalse(
            _is_env_blocked_import(
                "faster_whisper", ModuleNotFoundError("No module named 'faster_whisper'")
            )
        )
        self.assertFalse(
            _is_env_blocked_import("moviepy", ModuleNotFoundError("No module named 'numpy'"))
        )

    def test_env_blocked_import_is_true(self):
        from config import _is_env_blocked_import

        # DLL di PyAV bloccata su Windows / ffmpeg di sistema mancante
        self.assertTrue(_is_env_blocked_import("faster_whisper", ImportError("DLL load failed")))
        self.assertTrue(_is_env_blocked_import("moviepy", RuntimeError("ffmpeg missing")))

    def test_other_packages_never_blocked(self):
        from config import _is_env_blocked_import

        self.assertFalse(_is_env_blocked_import("numpy", ImportError("x")))
        self.assertFalse(_is_env_blocked_import("pymupdf", RuntimeError("x")))


# Python che nessuna delle versioni di CI soddisfa: serve per i test su
# requires_python senza dipendere dalla versione in esecuzione.
_PY_IRRAGGIUNGIBILE = ">=3.99"
_PY_QUALSIASI = ">=3.9"


def _file(yanked=False, requires_python=_PY_QUALSIASI, filename="x.whl"):
    # Il default e' un vincolo compatibile, cosi' le asserzioni storiche restano
    # valide. Alcune wheel reali (pydub) hanno requires_python=None e vanno
    # accettate: pip le installa lo stesso. I test dedicati coprono quel caso.
    return {"filename": filename, "yanked": yanked, "requires_python": requires_python}


def _pypi(**releases):
    return {"releases": dict(releases.items())}


class TestLatestCompatible(unittest.TestCase):
    """La "latest" deve essere una versione che pip installerebbe davvero."""

    def test_sceglie_la_piu_alta(self):
        data = _pypi(**{"1.0.0": [_file()], "1.5.0": [_file()], "2.0.0": [_file()]})
        self.assertEqual(updates._latest_compatible(data), "2.0.0")

    def test_salta_pre_release(self):
        # pip senza --pre non installa una beta: annunciarla sarebbe un falso
        # aggiornamento (il report direbbe "1.0.0 -> 2.0.0b1" e pip non farebbe nulla)
        data = _pypi(**{"1.0.0": [_file()], "2.0.0b1": [_file()]})
        self.assertEqual(updates._latest_compatible(data), "1.0.0")

    def test_salta_release_interamente_yanked(self):
        data = _pypi(**{"1.0.0": [_file()], "2.0.0": [_file(yanked=True)]})
        self.assertEqual(updates._latest_compatible(data), "1.0.0")

    def test_requires_python_dal_primo_file_utile(self):
        # files[0] è yanked e dichiara un Python più nuovo: non deve escludere
        # la release, perché esiste un file che il Python corrente lo accetta
        data = _pypi(
            **{
                "2.0.0": [
                    _file(yanked=True, requires_python=_PY_IRRAGGIUNGIBILE),
                    _file(requires_python=_PY_QUALSIASI),
                ]
            }
        )
        self.assertEqual(updates._latest_compatible(data), "2.0.0")

    def test_salta_requires_python_incompatibile(self):
        data = _pypi(**{"1.0.0": [_file()], "2.0.0": [_file(requires_python=_PY_IRRAGGIUNGIBILE)]})
        self.assertEqual(updates._latest_compatible(data), "1.0.0")

    def test_solo_sdist_senza_metadata_non_e_installabile(self):
        """La vecchia regola accettava una release la cui unica fonte era un sdist.

        PyPI dice che il file c'e', non che pip lo costruisce davvero: senza
        requires_python non si sa nemmeno se il Python corrente e' ammesso.
        """
        data = _pypi(
            **{
                "1.0.0": [_file()],
                "2.0.0": [_file(filename="x.tar.gz", requires_python=None)],
            }
        )
        self.assertEqual(updates._latest_compatible(data), "1.0.0")

    def test_wheel_senza_requires_python_e_installabile(self):
        """pydub 0.25.1 ha solo una wheel con requires_python=null.

        Era letta come "release non installabile", quindi pydub risultava
        irraggiungibile a ogni avvio e la cache del controllo aggiornamenti
        non veniva mai scritta. pip, invece, quella wheel la installa.
        """
        data = _pypi(**{"1.0.0": [_file()], "2.0.0": [_file(requires_python=None)]})
        self.assertEqual(updates._latest_compatible(data), "2.0.0")

    def test_wheel_compatibile_basta_anche_con_sdist_incompatibile(self):
        data = _pypi(
            **{
                "2.0.0": [
                    _file(filename="x.tar.gz", requires_python=_PY_IRRAGGIUNGIBILE),
                    _file(requires_python=_PY_QUALSIASI),
                ]
            }
        )
        self.assertEqual(updates._latest_compatible(data), "2.0.0")

    def test_wheel_yanked_e_solo_file_senza_vincolo_resta_installabile(self):
        data = _pypi(
            **{
                "2.0.0": [
                    _file(yanked=True, requires_python=_PY_QUALSIASI),
                    _file(requires_python=None),
                ]
            }
        )
        self.assertEqual(updates._latest_compatible(data), "2.0.0")

    def test_salta_release_senza_file_e_versioni_illeggibili(self):
        data = _pypi(**{"1.0.0": [_file()], "2.0.0": [], "boh": [_file()]})
        self.assertEqual(updates._latest_compatible(data), "1.0.0")

    def test_nessuna_release_utilizzabile(self):
        data = _pypi(**{"1.0.0": [_file(yanked=True)]})
        self.assertIsNone(updates._latest_compatible(data))


def _urlopen_con(contenuto: bytes):
    """Finto urlopen che restituisce il JSON indicato."""
    gestore = mock.MagicMock()
    gestore.__enter__.return_value.read.return_value = contenuto
    return gestore


class TestLatestVersionPypiNonSolleva(unittest.TestCase):
    """`_latest_version_pypi` è interrogata in un thread pool: mai eccezioni."""

    def test_json_valido(self):
        data = json.dumps({"releases": {"1.0.0": [_file()]}}).encode()
        with mock.patch("updates.urllib.request.urlopen", return_value=_urlopen_con(data)):
            self.assertEqual(updates._latest_version_pypi("qualsiasi"), "1.0.0")

    def test_errore_interno_non_solleva(self):
        data = json.dumps({"releases": {"1.0.0": [_file()]}}).encode()
        with mock.patch("updates.urllib.request.urlopen", return_value=_urlopen_con(data)), mock.patch(
            "updates._latest_compatible", side_effect=RuntimeError("versione assurda")
        ), mock.patch("updates.log"):
            self.assertIsNone(updates._latest_version_pypi("qualsiasi"))

    def test_rete_assente_non_solleva(self):
        with mock.patch("updates.urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertIsNone(updates._latest_version_pypi("qualsiasi"))


class TestTailLines(unittest.TestCase):
    def test_ultime_righe_non_vuote(self):
        testo = "prima\n\nseconda\n   \nterza\n"
        self.assertEqual(updates._tail_lines(testo, 2), ["seconda", "terza"])

    def test_testo_vuoto(self):
        self.assertEqual(updates._tail_lines(None), [])


class TestPipUpgrade(unittest.TestCase):
    def _risultato(self, returncode, stdout="", stderr=""):
        return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)

    def test_successo_mostra_la_riga_di_pip(self):
        res = self._risultato(0, stdout="Successfully installed numpy-1.26.4")
        with mock.patch("updates.subprocess.run", return_value=res) as run, mock.patch(
            "updates._health_check", return_value=True
        ), mock.patch("updates.log") as log:
            self.assertTrue(updates._pip_upgrade(["numpy==1.26.4"]))
        comando = run.call_args.args[0]
        self.assertEqual(comando[-1], "numpy==1.26.4")
        messaggi = " ".join(str(argomento) for chiamata in log.info.call_args_list for argomento in chiamata.args)
        self.assertIn("Successfully installed numpy-1.26.4", messaggi)

    def test_upgrade_strategy_only_if_needed_e_requisiti_completi(self):
        """Mai `-U nome` nudo: pip deve mirare alla versione annunciata."""
        res = self._risultato(0, stdout="Successfully installed numpy-9.9.9")
        with mock.patch("updates.subprocess.run", return_value=res) as run, mock.patch(
            "updates._health_check", return_value=True
        ), mock.patch("updates.log"):
            self.assertTrue(updates._pip_upgrade(["numpy==9.9.9"]))
        comando = run.call_args.args[0]
        self.assertEqual(comando[4:], ["-U", "--upgrade-strategy", "only-if-needed", "numpy==9.9.9"])

    def test_log_mostra_lo_stesso_comando_eseguito(self):
        """La riga stampata comprende strategia e requisiti nome==versione, come il run."""
        res = self._risultato(0, stdout="Successfully installed numpy-9.9.9")
        with mock.patch("updates.subprocess.run", return_value=res) as run, mock.patch(
            "updates._health_check", return_value=True
        ), mock.patch("updates.log") as log:
            self.assertTrue(updates._pip_upgrade(["numpy==9.9.9"]))
        comando = run.call_args.args[0]
        righe = " ".join(str(a) for c in log.info.call_args_list for a in c.args)
        self.assertIn(" ".join(comando), righe)

    def test_health_check_fallito_restituisce_false(self):
        """Exit 0 di pip non basta: se il controllo fallisce l'upgrade non e' riuscito."""
        res = self._risultato(0, stdout="Successfully installed numpy-9.9.9")
        with mock.patch("updates.subprocess.run", return_value=res), mock.patch(
            "updates._health_check", return_value=False
        ) as check, mock.patch("updates.log"):
            self.assertFalse(updates._pip_upgrade(["numpy==9.9.9"]))
        check.assert_called_once_with(["numpy==9.9.9"])

    def test_fallimento_mostra_le_ultime_righe_di_pip(self):
        # prima si vedeva solo "non-zero exit status 1": inutile per capire se
        # è la rete, un conflitto di versioni o i permessi
        res = self._risultato(1, stderr="ERROR: ResolutionImpossible\nERROR: No matching distribution found")
        with mock.patch("updates.subprocess.run", return_value=res), mock.patch("updates.log") as log:
            self.assertFalse(updates._pip_upgrade(["numpy>=1.26.0"]))
        # il codice di uscita di pip è il primo argomento della prima riga
        self.assertEqual(log.warning.call_args_list[0].args[1], 1)
        messaggi = " ".join(str(argomento) for chiamata in log.warning.call_args_list for argomento in chiamata.args)
        self.assertIn("No matching distribution", messaggi)

    def test_fallimento_senza_stderr_usa_stdout(self):
        res = self._risultato(2, stdout="qualcosa e' andato storto")
        with mock.patch("updates.subprocess.run", return_value=res), mock.patch("updates.log") as log:
            self.assertFalse(updates._pip_upgrade(["numpy"]))
        messaggi = " ".join(str(argomento) for chiamata in log.warning.call_args_list for argomento in chiamata.args)
        self.assertIn("qualcosa e' andato storto", messaggi)

    def test_timeout(self):
        with mock.patch(
            "updates.subprocess.run", side_effect=subprocess.TimeoutExpired("pip", 900)
        ), mock.patch("updates.log"):
            self.assertFalse(updates._pip_upgrade(["numpy"]))


class TestHealthCheck(unittest.TestCase):
    """L'import gira in un interprete pulito; `pip check` e' qualificato, non globale.

    ``importlib.import_module`` nel processo corrente dava sempre il modulo gia'
    caricato (il test A/B lo ha importato), quindi verificava il codice VECCHIO.
    `pip check` invece e' globale: un conflitto preesistente non puo' far
    fallire un upgrade valido.
    """

    @staticmethod
    def _res(returncode, stdout="", stderr=""):
        return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)

    def test_import_in_interprete_pulito_e_non_da_sys_modules(self):
        with mock.patch("updates.subprocess.run", return_value=self._res(0)) as run, mock.patch.object(
            updates.importlib, "import_module"
        ) as importa, mock.patch.object(updates, "log"):
            self.assertTrue(updates._health_check(["av==18.0.0", "openvino-genai==2024.0"]))
        importa.assert_not_called()
        comando_import = run.call_args_list[0].args[0]
        self.assertEqual(comando_import[:3], [sys.executable, "-I", "-c"])
        self.assertIn("av", comando_import[3])
        self.assertIn("openvino_genai", comando_import[3])  # nome di import, non nome pip
        self.assertEqual(run.call_args_list[1].args[0], [sys.executable, "-m", "pip", "check"])

    def test_import_ko_restituisce_false_senza_pip_check(self):
        errore = self._res(1, stderr="ModuleNotFoundError: No module named 'av'")
        with mock.patch("updates.subprocess.run", return_value=errore) as run, mock.patch.object(
            updates, "log"
        ) as log:
            self.assertFalse(updates._health_check(["av==18.0.0"]))
        self.assertEqual(len(run.call_args_list), 1)  # pip check non viene nemmeno lanciato
        self.assertTrue(log.warning.called)

    def test_conflitto_preesistente_non_fa_fallire(self):
        # Conflitto DA VERO preesistente: nessun pacchetto aggiornato compare
        # nella riga. Se l'aggiornato fosse numpy, il conflitto sarebbe stato
        # causato proprio dall'upgrade e il health check dovrebbe fallire.
        check = self._res(1, stdout="altro 1.0 requires foo<2, but you have foo 3.0")
        with mock.patch(
            "updates.subprocess.run", side_effect=[self._res(0), check]
        ) as run, mock.patch.object(updates, "log") as log:
            self.assertTrue(updates._health_check(["numpy==2.0"]))
        self.assertEqual(len(run.call_args_list), 2)
        self.assertFalse(log.warning.called)

    def test_dipendenza_rotta_del_pacchetto_aggiornato_fa_fallire(self):
        check = self._res(1, stdout="numpy 2.0 requires pandas<2, but you have pandas 3.0")
        with mock.patch("updates.subprocess.run", side_effect=[self._res(0), check]), mock.patch.object(
            updates, "log"
        ) as log:
            self.assertFalse(updates._health_check(["numpy==2.0"]))
        self.assertTrue(log.warning.called)

    def test_pip_check_non_disponibile_non_fa_fallire(self):
        # E' uno smoke test: se pip check non gira, gli import sono gia' stati
        # verificati e non si annulla un upgrade per questo.
        with mock.patch(
            "updates.subprocess.run",
            side_effect=[self._res(0), subprocess.TimeoutExpired("pip", 120)],
        ), mock.patch.object(updates, "log"):
            self.assertTrue(updates._health_check(["numpy==2.0"]))

    def test_tutto_ok(self):
        with mock.patch(
            "updates.subprocess.run", side_effect=[self._res(0), self._res(0)]
        ) as run, mock.patch.object(updates, "log"):
            self.assertTrue(updates._health_check(["numpy==2"]))
        self.assertEqual(len(run.call_args_list), 2)


class TestUpgradeRequirement(unittest.TestCase):
    def test_versione_nota_diventa_requirement(self):
        self.assertEqual(
            updates._upgrade_requirement({"name": "numpy", "latest": "1.26.4"}), "numpy==1.26.4"
        )

    def test_versione_non_parseabile_resta_nome_nudo(self):
        self.assertEqual(updates._upgrade_requirement({"name": "numpy", "latest": "boh"}), "numpy")


class TestPinNote(unittest.TestCase):
    """La nota del pinnato deve seguire il pin aggiornato da `_aggiorna_pin`."""

    def test_nota_usa_il_pin_attuale(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "strumenti").mkdir()
            (Path(tmp) / "strumenti" / "requirements.txt").write_text(
                "fastembed==0.6.0; python_version >= '3.10'  # commento\n", encoding="utf-8"
            )
            with mock.patch("updates.BASE_DIR", Path(tmp)):
                nota = updates._pin_note("fastembed")
        self.assertEqual(nota, "pinnato a 0.6.0: embedding e5-large validati A/B")

    def test_senza_pin_resta_la_nota_storica(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("updates.BASE_DIR", Path(tmp)):
            self.assertEqual(updates._pin_note("fastembed"), updates._PINNED["fastembed"])


class TestRequiresPythonCompleto(unittest.TestCase):
    """Un `>=3.10.3` va accettato su 3.10.5, e basta una wheel compatibile."""

    def test_confronto_sulla_versione_completa(self):
        with mock.patch("updates.platform.python_version", return_value="3.10.5"):
            data = _pypi(**{"2.0.0": [_file(requires_python=">=3.10.3")]})
            self.assertEqual(updates._all_compatible_versions(data), ["2.0.0"])

    def test_basta_un_file_non_yanked_compatibile(self):
        with mock.patch("updates.platform.python_version", return_value="3.10.5"):
            data = _pypi(
                **{
                    "2.0.0": [
                        _file(requires_python=">=3.99"),
                        _file(requires_python=">=3.10.3"),
                    ]
                }
            )
            self.assertEqual(updates._latest_compatible(data), "2.0.0")

    def test_tutti_i_file_incompatibili_escludono_la_release(self):
        with mock.patch("updates.platform.python_version", return_value="3.10.5"):
            data = _pypi(
                **{
                    "2.0.0": [
                        _file(requires_python=">=3.99"),
                        _file(requires_python=">=3.11"),
                    ]
                }
            )
            self.assertIsNone(updates._latest_compatible(data))


class _AbFake(types.ModuleType):
    """Lo script A/B finto: nessuna venv e nessun modello davvero coinvolti."""

    def __init__(self, cand="embedding", venv=None):
        super().__init__("check_fastembed_upgrade")
        self.DEFAULT_SIM_MEAN_THRESHOLD = 0.90
        self.DEFAULT_DECISION_MATCH_THRESHOLD = 0.95
        self.cand = cand
        self.venv = venv
        self.candidate_calls = 0
        self.ultima_venv = None

    def collect_real_texts(self):
        return {"slides": ["slide"], "blocks": ["blocco"]}

    def baseline_embeddings(self, texts, model):
        return "baseline"

    def candidate_embeddings(self, texts, candidate, model, cache_dir, venv_dir=None):
        self.candidate_calls += 1
        self.ultima_venv = venv_dir
        if venv_dir is not None:
            venv_dir.mkdir(parents=True, exist_ok=True)
            (venv_dir / "sentinel.txt").write_text("x", encoding="utf-8")
        return self.cand, venv_dir or self.venv

    def compare(self, base, cand, n_slides):
        return {
            "cosine_mean": 0.99,
            "decision_match": 1.0,
            "argmax_match": 1.0,
            "n_blocks": 1,
            "verdict": "EQUIVALENTE",
            "threshold_sim_mean": self.DEFAULT_SIM_MEAN_THRESHOLD,
            "threshold_decision_match": self.DEFAULT_DECISION_MATCH_THRESHOLD,
        }


class _AbTestBase(unittest.TestCase):
    MODELLO = "modello-di-test"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache_dir = self.root / "cache"
        self.cache_dir.mkdir()
        self.report_path = self.cache_dir / "fastembed_ab.json"
        for target, valore in (
            ("updates.CACHE_DIR", self.cache_dir),
            ("updates.BASE_DIR", self.root),
        ):
            patcher = mock.patch(target, valore)
            patcher.start()
            self.addCleanup(patcher.stop)
        for nome, valore in (
            ("DEFAULT_EMBEDDING_MODEL", self.MODELLO),
            ("DEFAULT_EMBEDDING_CACHE_DIR", str(self.cache_dir / "embeddings")),
            ("DEFAULT_EMBED_BATCH", 32),
        ):
            patcher = mock.patch.object(config, nome, valore)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ab = _AbFake()
        patcher = mock.patch.dict(sys.modules, {"check_fastembed_upgrade": self.ab})
        patcher.start()
        self.addCleanup(patcher.stop)
        vecchio_path = list(sys.path)

        def ripristina_path():
            sys.path[:] = vecchio_path

        self.addCleanup(ripristina_path)
        self.pkg = {"name": "fastembed", "installed": "0.5.1", "latest": "0.8.0", "pinned": True}

    def _report(self, **modifiche):
        report = {
            "candidate": "0.8.0",
            "model": self.MODELLO,
            "installed": "0.5.1",
            "texts_hash": updates._hash_texts(["slide", "blocco"]),
            "threshold_sim_mean": 0.90,
            "threshold_decision_match": 0.95,
            "batch_size": 32,
            "ts": time.time(),
            "verdict": "DIVERGENTE",
        }
        report.update(modifiche)
        self.report_path.write_text(json.dumps(report), encoding="utf-8")


class TestAbReportCache(_AbTestBase):
    """Il verdetto si riusa solo se il contesto e' identico e il report e' fresco."""

    def test_report_valido_riutilizza_il_verdetto(self):
        self._report()
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "DIVERGENTE")
        self.assertEqual(self.ab.candidate_calls, 0)

    def test_installata_di_partenza_diversa_non_riutilizza(self):
        self._report(installed="0.4.0")
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertEqual(self.ab.candidate_calls, 1)

    def test_soglie_diverse_non_riutilizzano(self):
        self._report(threshold_sim_mean=0.5)
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertEqual(self.ab.candidate_calls, 1)

    def test_testi_diversi_non_riutilizzano(self):
        self._report(texts_hash="hash-di-altri-testi")
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertEqual(self.ab.candidate_calls, 1)

    def test_batch_diverso_non_riutilizza(self):
        # Baseline e candidata con padding per-batch diverso non sono confrontabili.
        self._report(batch_size=8)
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertEqual(self.ab.candidate_calls, 1)

    def test_report_scaduto_non_riutilizza(self):
        self._report(ts=time.time() - 8 * 86400)
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertEqual(self.ab.candidate_calls, 1)

    def test_report_senza_i_campi_nuovi_non_riutilizza(self):
        # I report scritti prima di questa correzione non hanno installed/hash/ts.
        self._report()
        report = json.loads(self.report_path.read_text(encoding="utf-8"))
        for chiave in ("installed", "texts_hash", "ts", "threshold_sim_mean", "threshold_decision_match"):
            report.pop(chiave, None)
        self.report_path.write_text(json.dumps(report), encoding="utf-8")
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertEqual(self.ab.candidate_calls, 1)

    def test_report_creato_contiene_i_campi_di_validazione(self):
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        report = json.loads(self.report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["installed"], "0.5.1")
        self.assertEqual(report["texts_hash"], updates._hash_texts(["slide", "blocco"]))
        self.assertEqual(report["candidate"], "0.8.0")
        self.assertEqual(report["model"], self.MODELLO)
        self.assertEqual(report["threshold_sim_mean"], 0.90)
        self.assertEqual(report["threshold_decision_match"], 0.95)
        self.assertEqual(report["batch_size"], 32)
        self.assertIsInstance(report["ts"], float)


class TestAbVenvCleanup(_AbTestBase):
    """La venv temporanea va rimossa anche se candidate_embeddings solleva.

    La cartella e' creata e posseduta da `_run_pinned_ab_test`: cosi' puo'
    pulirla anche quando la candidata non fa in tempo a restituirla.
    """

    def test_venv_rimossa_se_candidata_fallisce(self):
        self.ab.cand = None
        with mock.patch("updates.log"):
            self.assertIsNone(updates._run_pinned_ab_test(self.pkg))
        self.assertIsNotNone(self.ab.ultima_venv)
        self.assertFalse(self.ab.ultima_venv.exists())

    def test_venv_rimossa_anche_se_test_riesce(self):
        with mock.patch("updates.log"):
            self.assertEqual(updates._run_pinned_ab_test(self.pkg), "EQUIVALENTE")
        self.assertIsNotNone(self.ab.ultima_venv)
        self.assertFalse(self.ab.ultima_venv.exists())


class TestAggiornaPin(unittest.TestCase):
    """Il pin si aggiorna SOLO sui file temporanei, non su quelli del repo."""

    def test_modifica_solo_il_numero_e_scrive_override(self):
        req_reale = (
            Path(__file__).resolve().parent.parent / "strumenti" / "requirements.txt"
        )
        contenuto_reale = req_reale.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "strumenti").mkdir()
            req = root / "strumenti" / "requirements.txt"
            req.write_text(
                "# commento da preservare\n"
                "fastembed==0.5.1; python_version >= '3.10'  # nota da preservare\n"
                "numpy>=1.26.0\n",
                encoding="utf-8",
            )
            cache = root / ".cache"
            cache.mkdir()
            with mock.patch("updates.BASE_DIR", root), mock.patch("updates.CACHE_DIR", cache), mock.patch(
                "updates.log"
            ):
                updates._aggiorna_pin({"fastembed": "0.6.0"})
            testo = req.read_text(encoding="utf-8")
            self.assertIn("fastembed==0.6.0; python_version >= '3.10'  # nota da preservare", testo)
            self.assertIn("# commento da preservare", testo)
            self.assertIn("numpy>=1.26.0", testo)
            self.assertNotIn("0.5.1", testo)
            override = cache / "pin_overrides.json"
            self.assertEqual(json.loads(override.read_text(encoding="utf-8")), {"fastembed": "0.6.0"})
        self.assertEqual(req_reale.read_text(encoding="utf-8"), contenuto_reale)


class TestAskYesNo(unittest.TestCase):
    """La conferma opzionale non deve mai spaccare il programma."""

    def test_ctrl_c_risponde_no(self) -> None:
        """Ctrl+C come EOF: niente traceback, si prosegue senza aggiornare."""
        with (
            mock.patch("updates.sys.stdout.write"),
            mock.patch("updates.sys.stdout.flush"),
            mock.patch("builtins.input", side_effect=KeyboardInterrupt),
        ):
            self.assertFalse(updates._ask_yes_no("Aggiornare?"))

    def test_eof_risponde_no(self) -> None:
        with (
            mock.patch("updates.sys.stdout.write"),
            mock.patch("updates.sys.stdout.flush"),
            mock.patch("builtins.input", side_effect=EOFError),
        ):
            self.assertFalse(updates._ask_yes_no("Aggiornare?"))

    def test_risposte_affermative(self) -> None:
        for risposta in ("s", "si", "y", "YES"):
            with (
                self.subTest(risposta=risposta),
                mock.patch("updates.sys.stdout.write"),
                mock.patch("updates.sys.stdout.flush"),
                mock.patch("builtins.input", return_value=risposta),
            ):
                self.assertTrue(updates._ask_yes_no("Aggiornare?"))


class TestRispostaPypiLimitata(unittest.TestCase):
    def test_risposta_troppo_grande_ignorata(self) -> None:
        risposta = mock.MagicMock()
        risposta.__enter__.return_value.read.return_value = b"x" * 64
        with (
            mock.patch.object(updates, "_MAX_RISPOSTA", 16),
            mock.patch.object(updates.urllib.request, "urlopen", return_value=risposta),
        ):
            self.assertIsNone(updates._fetch_pypi_json("pacchetto"))


if __name__ == "__main__":
    unittest.main()
