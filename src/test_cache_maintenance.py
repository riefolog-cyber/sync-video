#!/usr/bin/env python3
"""Test del modulo cache_maintenance (--cache-du / --clean-cache).

Esegui con: python -m unittest test_cache_maintenance -v
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cache_maintenance import (
    _dir_size,
    _rimuovi_link,
    cache_disk_usage,
    cache_disk_usage_completo,
    clean_cache,
    descrizione_pulizia_cache,
    format_bytes,
    lezioni_cache_dirs,
    lezioni_disk_usage,
    parziali_modelli_bytes,
    riepilogo_svuotamento,
    spazio_pulibile,
    spazio_recuperabile,
    svuota_cache,
)


class TestFormatBytes(unittest.TestCase):
    def test_unita(self) -> None:
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(512), "512 B")
        self.assertEqual(format_bytes(2048), "2.0 KB")
        self.assertEqual(format_bytes(3 * 1024 * 1024), "3.0 MB")
        self.assertEqual(format_bytes(2 * 1024**3), "2.0 GB")


class TestCacheLezioni(unittest.TestCase):
    def test_solo_le_lezioni_con_la_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "lezioni" / "con-cache" / ".cache"
            cache.mkdir(parents=True)
            (cache / "dato.json").write_bytes(b"x" * 10)
            (base / "lezioni" / "senza-cache").mkdir()
            self.assertEqual(lezioni_disk_usage(base), [("con-cache", 10)])

    def test_cartella_lezioni_assente_non_esplode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lezioni_disk_usage(Path(tmp)), [])

    def test_nascoste_e_link_esclusi(self) -> None:
        # Stesse regole di lezioni.elenca: una cartella nascosta o una cache che
        # e' un collegamento non si misura e non si pulisce.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for nome in ("vera", ".nascosta", "link"):
                (base / "lezioni" / nome / ".cache").mkdir(parents=True)
            (base / "lezioni" / "vera" / ".cache" / "a.json").write_bytes(b"x" * 7)
            with mock.patch(
                "cache_maintenance._e_link",
                side_effect=lambda p: p.parent.name == "link",
            ):
                nomi = [nome for nome, _ in lezioni_cache_dirs(base)]
            self.assertEqual(nomi, ["vera"])


class TestDescrizionePulizia(unittest.TestCase):
    def test_include_i_parziali_rimossi(self) -> None:
        esito = {
            "orphan_json": 2,
            "embed_npz": 3,
            "verify_frames": 4,
            "parziali": 5,
            "model_bytes": 0,
        }
        messaggio = descrizione_pulizia_cache(esito)
        self.assertIn("5 parziali vecchi", messaggio)
        self.assertIn("2 JSON orfani", messaggio)
        self.assertIn("3 embedding", messaggio)
        self.assertIn("4 frame", messaggio)


class TestCacheDu(unittest.TestCase):
    def test_ordina_dal_piu_pesante(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "piccolo.json").write_bytes(b"x" * 100)
            pesante = base / "pesante"
            pesante.mkdir()
            (pesante / "a.bin").write_bytes(b"y" * 5000)
            righe = dict(cache_disk_usage(base))
            self.assertGreater(righe["pesante/"], righe["piccolo.json"])

    def test_cartella_mancante(self) -> None:
        self.assertEqual(cache_disk_usage(Path(tempfile.gettempdir()) / "non-esiste-xyz"), [])

    def test_spazio_recuperabile_conta_frame_e_parziali_vecchi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vf = base / "verify_frames"
            vf.mkdir()
            (vf / "a.png").write_bytes(b"x" * 300)
            parziali = base / "parziali"
            parziali.mkdir()
            vecchio = parziali / "vecchio.json"
            vecchio.write_bytes(b"y" * 200)
            os.utime(vecchio, (1, 1))
            recente = parziali / "recente.json"
            recente.write_bytes(b"z" * 400)
            self.assertEqual(spazio_recuperabile(base), 500)

    def test_spazio_recuperabile_senza_cache(self) -> None:
        self.assertEqual(spazio_recuperabile(Path(tempfile.gettempdir()) / "non-esiste-xyz"), 0)


class TestParzialiModelliDu(unittest.TestCase):
    def test_conta_solo_i_file_incompleti_dei_modelli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            modello = base / "embedding_model" / "sotto"
            modello.mkdir(parents=True)
            (modello / "pesi.onnx").write_bytes(b"x" * 100)
            (modello / "pesi.onnx.incomplete").write_bytes(b"y" * 30)
            (modello / "altro.part").write_bytes(b"z" * 20)
            # Un incompleto fuori dalle cartelle modello non conta qui.
            (base / "fuori.incomplete").write_bytes(b"w" * 50)
            self.assertEqual(parziali_modelli_bytes(base), 50)

    def test_senza_modelli_e_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(parziali_modelli_bytes(Path(tmp)), 0)

    def test_una_scansione_sola_da_peso_e_incompleti(self) -> None:
        """cache_disk_usage_completo da gli stessi numeri delle due funzioni."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            modello = base / "huggingface" / "blobs"
            modello.mkdir(parents=True)
            (modello / "pesi.bin").write_bytes(b"x" * 100)
            (modello / "pesi.bin.incomplete").write_bytes(b"y" * 30)
            (base / "fuori.incomplete").write_bytes(b"z" * 50)
            (base / "dato.json").write_bytes(b"w" * 10)
            righe, incompleti = cache_disk_usage_completo(base)
            self.assertEqual(righe, cache_disk_usage(base))
            self.assertEqual(dict(righe)["huggingface/"], 130)
            self.assertEqual(incompleti, parziali_modelli_bytes(base))
            self.assertEqual(incompleti, 30)

    def test_scansione_completa_cache_assente(self) -> None:
        self.assertEqual(
            cache_disk_usage_completo(Path(tempfile.gettempdir()) / "non-esiste-xyz"),
            ([], 0),
        )


class TestSpazioPulibile(unittest.TestCase):
    def test_somma_cache_prodotti_e_lezioni(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / ".cache"
            (cache / "embedding_model").mkdir(parents=True)
            (cache / "embedding_model" / "pesi.onnx").write_bytes(b"x" * 100)
            (cache / "embedding_model" / "pesi.onnx.incomplete").write_bytes(b"y" * 40)
            (cache / "slides.json").write_bytes(b"z" * 10)
            (base / "temp_slides").mkdir()
            (base / "temp_slides" / "slide1.png").write_bytes(b"p" * 25)
            (base / "video_finale.mp4").write_bytes(b"v" * 300)
            (base / "video_finale (precedente).mp4").write_bytes(b"b" * 999)
            lezione = base / "lezioni" / "alfa"
            (lezione / "temp_slides").mkdir(parents=True)
            (lezione / "temp_slides" / "s.png").write_bytes(b"q" * 5)
            (lezione / "video_finale.1.2.tmp.mp4").write_bytes(b"t" * 7)
            # 10 + 40 (incompleto del modello) + 25 + 300 + 5 + 7; il backup
            # (precedente) e i pesi del modello NON si contano.
            self.assertEqual(spazio_pulibile(base, cache), 387)
            # Con --modelli anche i pesi del modello si contano.
            self.assertEqual(spazio_pulibile(base, cache, tieni_modelli=False), 487)

    def test_cartelle_assenti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertEqual(spazio_pulibile(base, base / ".cache"), 0)

    def test_link_e_giunzioni_non_si_contano(self) -> None:
        # Un link punta fuori dalla cartella: contarlo sembra spazio liberato
        # che non esiste, e seguirlo farebbe sommare il bersaglio.
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch(
                "cache_maintenance._e_link",
                side_effect=lambda p: p.name == "collegamento",
            ),
        ):
            base = Path(tmp)
            fuori = base / "fuori"
            fuori.mkdir()
            (fuori / "peso.bin").write_bytes(b"x" * 500)
            cache = base / ".cache"
            cache.mkdir()
            (cache / "collegamento").mkdir()
            (cache / "collegamento" / "peso.bin").write_bytes(b"y" * 900)
            (cache / "dato.json").write_bytes(b"z" * 10)
            self.assertEqual(spazio_pulibile(base, cache), 10)


class TestCleanCache(unittest.TestCase):
    def test_non_tocca_housekeeping_ne_modelli(self) -> None:
        import main as m

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old = m.CACHE_DIR
            m.CACHE_DIR = base
            try:
                (base / "machine_setup.json").write_text("{}")
                (base / "sync_report.json").write_text("{}")
                (base / "slides_vecchio_300_ita.json").write_text("{}")
                modelli = base / "embedding_model"
                modelli.mkdir()
                (modelli / "pesi.bin").write_bytes(b"z" * 1000)
                esito = clean_cache(base, include_models=False)
                self.assertEqual(esito["orphan_json"], 1)
                self.assertTrue((base / "machine_setup.json").exists())
                self.assertTrue((base / "sync_report.json").exists())
                self.assertTrue(modelli.exists())
                self.assertEqual(esito["model_bytes"], 0)
            finally:
                m.CACHE_DIR = old

    def test_include_models_rimuove_pesi(self) -> None:
        import main as m

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old = m.CACHE_DIR
            m.CACHE_DIR = base
            try:
                modelli = base / "embedding_model"
                modelli.mkdir()
                (modelli / "pesi.bin").write_bytes(b"z" * 1000)
                esito = clean_cache(base, include_models=True)
                self.assertFalse(modelli.exists())
                self.assertGreater(esito["model_bytes"], 0)
            finally:
                m.CACHE_DIR = old

    def test_le_cache_dei_materiali_correnti_restano(self) -> None:
        # `--clean-cache` lanciata da sola non conosce gli input della cartella:
        # senza `active_keys` cancellava anche slide e trascrizione di QUESTA
        # coppia, e la run dopo rifaceva OCR e Whisper da zero (minuti buttati).
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "slides_abc_300_ita.json").write_text("{}")
            (base / "transcript_abc_ita_small.json").write_text("{}")
            (base / "slides_vecchio_300_ita.json").write_text("{}")
            esito = clean_cache(
                base, active_keys={"slides_abc_300_ita", "transcript_abc_ita_small"}
            )
            self.assertEqual(esito["orphan_json"], 1)
            self.assertTrue((base / "slides_abc_300_ita.json").exists())
            self.assertTrue((base / "transcript_abc_ita_small.json").exists())
            self.assertFalse((base / "slides_vecchio_300_ita.json").exists())

    def test_clean_orphans_false_tiene_le_cache_di_contenuto(self) -> None:
        # Per le cache delle lezioni non ci sono `active_keys`: il passo degli
        # orfani cancellerebbe trascrizione e OCR di ogni lezione.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "slides_vecchio_300_ita.json").write_text("{}", encoding="utf-8")
            (base / "verify_frames").mkdir()
            (base / "verify_frames" / "a.png").write_bytes(b"x")

            esito = clean_cache(base, clean_orphans=False)

            self.assertEqual(esito["orphan_json"], 0)
            self.assertTrue((base / "slides_vecchio_300_ita.json").exists())
            self.assertEqual(esito["verify_frames"], 1)

    def test_dichiara_i_byte_liberati(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "slides_vecchio_300_ita.json").write_bytes(b"x" * 1000)
            vf = base / "verify_frames"
            vf.mkdir()
            (vf / "a.png").write_bytes(b"y" * 500)
            esito = clean_cache(base)
            self.assertEqual(esito["bytes"], 1500)
            self.assertIn("1.5 KB liberati", descrizione_pulizia_cache(esito))

    def test_svuota_verify_frames(self) -> None:
        import main as m

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old = m.CACHE_DIR
            m.CACHE_DIR = base
            try:
                vf = base / "verify_frames"
                vf.mkdir()
                (vf / "f1.png").write_bytes(b"a" * 10)
                (vf / "f2.png").write_bytes(b"b" * 10)
                esito = clean_cache(base)
                self.assertEqual(esito["verify_frames"], 2)
                self.assertEqual(list(vf.glob("*.png")), [])
            finally:
                m.CACHE_DIR = old

    def test_pulizia_frame_azzera_frame_check_nel_report(self) -> None:
        # I mismatches del report citano i frame (tempo + slide): se la pulizia
        # cancella i PNG, il report non deve continuare a citare file inesistenti.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vf = base / "verify_frames"
            vf.mkdir()
            (vf / "seg00_t10.0_slide02.png").write_bytes(b"frame")
            report = {
                "frame_check": {
                    "checked": 1,
                    "coherent": 0,
                    "mismatches": [{"slide": 2, "time": 10.0}],
                },
                "rio": "resta",
            }
            (base / "sync_report.json").write_text(json.dumps(report), encoding="utf-8")

            esito = clean_cache(base)

            self.assertEqual(esito["verify_frames"], 1)
            self.assertEqual(list(vf.glob("*.png")), [])
            rimasto = json.loads((base / "sync_report.json").read_text(encoding="utf-8"))
            self.assertIsNone(rimasto["frame_check"])
            self.assertEqual(rimasto["rio"], "resta")

    def test_senza_pulizia_frame_il_report_resta(self) -> None:
        # Con clean_verify_frames=False i frame (e il loro riferimento) restano.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(
                json.dumps({"frame_check": {"checked": 1, "coherent": 1, "mismatches": []}}),
                encoding="utf-8",
            )
            clean_cache(base, clean_verify_frames=False)
            rimasto = json.loads((base / "sync_report.json").read_text(encoding="utf-8"))
            self.assertIsNotNone(rimasto["frame_check"])

    def test_pota_solo_i_parziali_vecchi(self) -> None:
        # I parziali servono alla ripresa: quelli recenti RESTANO, quelli di
        # una settimana fa non servono piu' a nessuno.
        import os
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            parziali = base / "parziali"
            parziali.mkdir()
            vecchio = parziali / "vecchio.json"
            vecchio.write_text("{}", encoding="utf-8")
            recente = parziali / "recente.json"
            recente.write_text("{}", encoding="utf-8")
            otto_giorni = time.time() - 8 * 86400
            os.utime(vecchio, (otto_giorni, otto_giorni))

            esito = clean_cache(base)

            self.assertEqual(esito["parziali"], 1)
            self.assertFalse(vecchio.exists())
            self.assertTrue(recente.exists(), "il parziale recente serve alla ripresa")

    def test_la_potatura_embedding_usa_la_cartella_indicata(self) -> None:
        # Prima la potatura usava la cartella globale di semantic_sync: contava
        # i file qui e ne cancellava altri. Qui si verifica che agisca sulla
        # cartella indicata e che la cache vera resti intatta.
        import os
        import time

        from semantic_sync import _EMBED_CACHE_DIR as cache_vera

        def _quanti_veri() -> int:
            return len(list(cache_vera.glob("emb_*.npz"))) if cache_vera.exists() else 0

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            emb = base / "embedding_cache"
            emb.mkdir()
            vecchio = emb / "emb_vecchio.npz"
            vecchio.write_bytes(b"x" * 10)
            quaranta_giorni = time.time() - 40 * 86400
            os.utime(vecchio, (quaranta_giorni, quaranta_giorni))

            prima_vera = _quanti_veri()
            esito = clean_cache(base)
            dopo_vera = _quanti_veri()

            self.assertEqual(esito["embed_npz"], 1)
            self.assertFalse(vecchio.exists())
            self.assertEqual(prima_vera, dopo_vera, "la cache vera non va toccata")


class TestSvuotaCacheLink(unittest.TestCase):
    """Symlink e giunzioni: si rimuove il link, mai il bersaglio."""

    @unittest.skipUnless(os.name == "nt", "giunzioni NTFS solo su Windows")
    def test_giunzione_rimossa_senza_toccare_il_bersaglio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            bersaglio = base / "bersaglio"
            bersaglio.mkdir()
            (bersaglio / "peso.bin").write_bytes(b"x" * 1000)
            giunzione = cache / "giunzione"
            esito_mklink = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(giunzione), str(bersaglio)],
                capture_output=True,
                text=True,
                check=False,
            )
            if esito_mklink.returncode != 0:
                self.skipTest(f"mklink /J non disponibile: {esito_mklink.stderr.strip()}")
            self.assertEqual(_dir_size(cache), 0, "la giunzione non e' peso della cache")
            esito = svuota_cache(cache)
            self.assertEqual(esito, {"rimossi": 1, "tenuti": 0, "errori": 0})
            self.assertFalse(giunzione.exists())
            self.assertTrue((bersaglio / "peso.bin").exists(), "il bersaglio non va toccato")

    def test_rimuovi_link_ripiega_su_rmdir_se_unlink_fallisce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            voce = Path(tmp) / "link"
            voce.mkdir()
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("directory symlink")):
                _rimuovi_link(voce)
            self.assertFalse(voce.exists())


class TestCacheNonLeggibile(unittest.TestCase):
    """ACL, share sparite e file in corsa non devono uccidere la manutenzione."""

    def test_cache_du_con_iterdir_negato_restituisce_vuoto(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(Path, "iterdir", side_effect=OSError("ACL")),
        ):
            self.assertEqual(cache_disk_usage(Path(tmp)), [])

    def test_dir_size_con_scandir_negato_restituisce_zero(self) -> None:
        import cache_maintenance

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(cache_maintenance.os, "scandir", side_effect=OSError("ACL")),
        ):
            self.assertEqual(_dir_size(Path(tmp)), 0)

    def test_dir_size_somma_sottocartelle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "a.bin").write_bytes(b"x" * 100)
            dentro = base / "dentro" / "piu_dentro"
            dentro.mkdir(parents=True)
            (dentro / "b.bin").write_bytes(b"y" * 250)
            self.assertEqual(_dir_size(base), 350)

    def test_clean_cache_con_glob_negato_non_solleva(self) -> None:
        # Anche l'ITERAZIONE di glob puo' fallire (non solo lo stat dei file):
        # --clean-cache deve finire con i conteggi a zero, non con un traceback.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "parziali").mkdir()
            (base / "parziali" / "vecchio.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(Path, "glob", side_effect=OSError("ACL")):
                esito = clean_cache(base)
            self.assertEqual(esito["orphan_json"], 0)
            self.assertEqual(esito["verify_frames"], 0)
            self.assertEqual(esito["parziali"], 0)

    def test_orfani_con_glob_negato_non_sollevano(self) -> None:
        from pipeline_cache import clean_orphan_cache

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(Path, "glob", side_effect=OSError("ACL")),
        ):
            self.assertEqual(clean_orphan_cache(set(), cache_dir=Path(tmp)), 0)


class TestParzialiModelli(unittest.TestCase):
    """I download di modello incompiuti si tolgono anche se i pesi restano."""

    def test_svuota_cache_toglie_i_pezzi_incompleti_ma_tiene_i_pesi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hub = base / "huggingface" / "hub" / "modello"
            hub.mkdir(parents=True)
            (hub / "pesi.safetensors").write_bytes(b"x" * 10)
            (hub / "pesi.safetensors.incomplete").write_bytes(b"x" * 5)
            (hub / "download.part").write_bytes(b"x" * 5)
            ov = base / "whisper_openvino_small"
            ov.mkdir()
            (ov / "modello.bin").write_bytes(b"x" * 10)
            (ov / "modello.bin.tmp").write_bytes(b"x" * 5)
            (ov / "altro.download").write_bytes(b"x" * 5)

            esito = svuota_cache(base)

            self.assertEqual(esito["tenuti"], 2)
            self.assertEqual(esito["parziali"], 4)
            self.assertEqual(esito["errori"], 0)
            self.assertTrue((hub / "pesi.safetensors").is_file())
            self.assertTrue((ov / "modello.bin").is_file())
            self.assertEqual(list(base.rglob("*.incomplete")), [])
            self.assertEqual(list(base.rglob("*.part")), [])
            self.assertEqual(list(base.rglob("*.tmp")), [])
            self.assertEqual(list(base.rglob("*.download")), [])
            riga = riepilogo_svuotamento(esito)
            self.assertIn("4 file di modello incompleti rimossi", riga)

    def test_senza_parziali_non_compare_la_voce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "embedding_model").mkdir()
            (base / "embedding_model" / "pesi.onnx").write_bytes(b"x" * 10)
            esito = svuota_cache(base)
            self.assertNotIn("parziali", esito)
            self.assertNotIn("incompleti", riepilogo_svuotamento(esito))


if __name__ == "__main__":
    unittest.main()
