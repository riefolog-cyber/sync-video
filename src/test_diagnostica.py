#!/usr/bin/env python3
"""Test di `diagnostica.py`: il bundle da inviare, senza contenuti privati.

Il vincolo che conta: nomi di file e numeri SI', contenuti (audio, slide,
video, transcript, .env) MAI. Un regresso qui spedirebbe la voce dell'utente
a un estraneo.
"""

from __future__ import annotations

import json
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest import mock

import diagnostica


def _bundle_senza_verifica(radice: Path) -> Path:
    """scrivi_bundle senza eseguire davvero le 11 prove (rete compresa)."""
    with mock.patch.object(diagnostica, "_righe_verifica", return_value=["riga finta"]):
        return diagnostica.scrivi_bundle(radice)


class _RadiceFinta:
    """Cartella progetto simulata: materiali veri, .env con finto segreto."""

    def __init__(self, base: Path) -> None:
        self.base = base
        (base / "podcast.m4a").write_bytes(b"finto-audio")
        (base / "presentazione.pdf").write_bytes(b"finta-presentazione")
        (base / "video_finale.mp4").write_bytes(b"finto-video")
        (base / ".env").write_text("TOKEN=finto-segreto\n", encoding="utf-8")
        (base / "transcript_raw.txt").write_text("ciao [1.0s]\n", encoding="utf-8")
        (base / "genera_video.bat").write_text("finto", encoding="utf-8")

    def nomi_nello_zip(self, zip_path: Path) -> tuple[list[str], str]:
        with zipfile.ZipFile(zip_path) as archivio:
            nomi = archivio.namelist()
            testo = "\n".join(
                archivio.read(n).decode("utf-8", errors="replace")
                for n in nomi
                if n.endswith((".txt", ".json"))
            )
        return nomi, testo


class TestBundleSicuro(unittest.TestCase):
    def test_niente_contenuti_ne_segreti(self) -> None:
        with TemporaryDirectory() as tmp:
            radice = Path(tmp)
            _RadiceFinta(radice)
            percorso = _bundle_senza_verifica(radice)
            _, testo = _RadiceFinta(radice).nomi_nello_zip(percorso)
            for vietato in ("finto-audio", "finta-presentazione", "finto-video", "finto-segreto"):
                with self.subTest(vietato=vietato):
                    self.assertNotIn(vietato, testo)
            self.assertTrue(percorso.is_file())

    def test_nomi_presenti_numeri_presenti(self) -> None:
        """I nomi servono (dov'e' il file?), i contenuti no."""
        with TemporaryDirectory() as tmp:
            radice = Path(tmp)
            _RadiceFinta(radice)
            percorso = _bundle_senza_verifica(radice)
            nomi, testo = _RadiceFinta(radice).nomi_nello_zip(percorso)
            self.assertTrue(any(n.endswith("verifica.txt") for n in nomi))
            self.assertTrue(any(n.endswith("versioni.json") for n in nomi))
            self.assertTrue(any(n.endswith("run.json") for n in nomi))
            self.assertIn("podcast.m4a", testo)


class TestSoloNumeri(unittest.TestCase):
    def test_intero_enorme_scartato(self) -> None:
        self.assertIsNone(diagnostica._solo_numeri(10**400))
        self.assertEqual(diagnostica._solo_numeri({"ok": 1, "enorme": 10**400}), {"ok": 1})


class TestBundleRobusto(unittest.TestCase):
    def test_cartella_vuota_produce_comunque_zip(self) -> None:
        with TemporaryDirectory() as tmp:
            percorso = _bundle_senza_verifica(Path(tmp))
            self.assertTrue(percorso.is_file())

    def test_versione_sempre_presente(self) -> None:
        with TemporaryDirectory() as tmp:
            radice = Path(tmp)
            percorso = _bundle_senza_verifica(radice)
            with zipfile.ZipFile(percorso) as archivio:
                nomi = archivio.namelist()
                dati = json.loads(
                    archivio.read(next(n for n in nomi if n.endswith("versioni.json")))
                )
            self.assertIn("python", dati)
            self.assertIn("app", dati)

    def test_main_ritorna_zero_e_pulisce(self) -> None:
        with TemporaryDirectory() as tmp:
            radice = Path(tmp)
            with mock.patch.object(diagnostica, "project_root", return_value=radice):
                self.assertEqual(diagnostica.main(), 0)
            zips = list(radice.glob("diagnostica-*.zip"))
            self.assertEqual(len(zips), 1)
            # Solo lo zip resta: la cartella di lavoro viene rimossa.
            self.assertEqual(
                [p.name for p in radice.iterdir() if p.is_dir()], []
            )


class TestBundleConFileCheScompaiono(unittest.TestCase):
    def test_un_file_irraggiungibile_non_cancella_gli_altri(self) -> None:
        with TemporaryDirectory() as tmp:
            radice = Path(tmp)
            (radice / "buono.txt").write_bytes(b"x")
            (radice / "sparito.txt").write_bytes(b"y")
            reale = Path.stat

            def stat_finto(self: Any, *a: Any, **k: Any) -> Any:
                if self.name == "sparito.txt":
                    raise OSError("sparito")
                return reale(self, *a, **k)

            with mock.patch.object(Path, "stat", stat_finto):
                stato = diagnostica._stato_run(radice)
            nomi = [f["nome"] for f in cast("list[dict[str, object]]", stato["file_in_cartella"])]
            self.assertIn("buono.txt", nomi)
            self.assertNotIn("sparito.txt", nomi)

    def test_transcript_con_formato_inatteso_non_solleva(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "transcript_sporco.json").write_text("[1, 2, 3]", encoding="utf-8")
            conteggio = diagnostica._conta_parole(cache)
        self.assertEqual(conteggio["parole"], None)
        self.assertEqual(conteggio["nota"], "formato inatteso")


class TestCacheNelBundle(unittest.TestCase):
    def test_stato_run_riporta_pesi_cache_e_incompleti(self) -> None:
        with TemporaryDirectory() as tmp:
            radice = Path(tmp) / "progetto"
            radice.mkdir()
            cache = Path(tmp) / "cache"
            (cache / "embedding_model").mkdir(parents=True)
            (cache / "embedding_model" / "model.onnx").write_bytes(b"x" * 10)
            (cache / "embedding_model" / "model.incomplete").write_bytes(b"y" * 7)
            with mock.patch.object(diagnostica, "CACHE_DIR", cache):
                stato = diagnostica._stato_run(radice)
            self.assertEqual(stato["cache_download_incompleti_byte"], 7)
            voci = {
                v["voce"]: v["byte"]
                for v in cast("list[dict[str, object]]", stato["cache"])
            }
            self.assertEqual(voci["embedding_model/"], 17)


class TestStrutturaNelBundle(unittest.TestCase):
    """Il bundle dice se i file chiave del progetto sono al posto giusto."""

    def test_tutti_presenti(self) -> None:
        with TemporaryDirectory() as tmp:
            radice = Path(tmp)
            for relativo in diagnostica._STRUTTURA_ATTESA:
                percorso = radice / relativo
                percorso.parent.mkdir(parents=True, exist_ok=True)
                percorso.write_text("x", encoding="utf-8")
            stato = diagnostica._stato_struttura(radice)
        self.assertEqual(stato, {relativo: True for relativo in diagnostica._STRUTTURA_ATTESA})

    def test_cartella_vuota_tutti_assenti(self) -> None:
        with TemporaryDirectory() as tmp:
            stato = diagnostica._stato_struttura(Path(tmp))
        self.assertEqual(stato, {relativo: False for relativo in diagnostica._STRUTTURA_ATTESA})


class TestOscuraHome(unittest.TestCase):
    def test_varianti_con_barra_e_backslash(self) -> None:
        finta = Path(r"C:\Users\Mario")
        testo = r"uno C:\Users\Mario\Desktop, due C:/Users/mario/Documenti, tre c:\users\MARIO\x"
        with mock.patch.object(diagnostica.Path, "home", return_value=finta):
            oscurato = diagnostica._oscura_home(testo)
        self.assertNotIn("Mario", oscurato)
        self.assertIn("~/Desktop", oscurato)
        self.assertIn("~/Documenti", oscurato)


if __name__ == "__main__":
    unittest.main()
