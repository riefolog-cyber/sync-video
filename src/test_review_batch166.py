#!/usr/bin/env python3
"""Batch 166: la run scrive anche riepilogo.json; l'indice mostra l'esito.

Verifica:
- `riepilogo.scrivi_riepilogo` scrive `riepilogo.json` accanto a
  `riepilogo.html` (stessi numeri: schema 1, stato, verdetto), e NON lo scrive
  per la copia condivisibile;
- `lezioni._esito_lezione` legge `riepilogo.json` in modo tollerante (assente,
  rotto, non oggetto, stato sconosciuto -> stringa vuota);
- `lezioni.indice_html` mette sulle schede la pillola dell'esito («tutto
  verificato», «N da guardare», «run interrotta») solo quando il JSON c'e'.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import lezioni
import riepilogo


def _report(senza_dubbi: bool = True) -> dict[str, object]:
    return {
        "schema_report": 1,
        "segments": [
            {"slide": 1, "start": 0.0, "end": 10.0, "duration": 10.0},
            {"slide": 2, "start": 10.0, "end": 25.0, "duration": 15.0},
        ],
        "anchors": {
            "transitions": 1,
            "anchored": 1 if senza_dubbi else 0,
            "unanchored_slides": [] if senza_dubbi else [2],
            "mentions_off": [],
        },
        "notes": {"tempi": {"ocr": 8.0}},
    }


class TestJsonDallaRun(unittest.TestCase):
    def test_scrivi_riepilogo_scrive_anche_il_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            with self.assertLogs("slide2video", level="INFO"):
                scritto = riepilogo.scrivi_riepilogo(_report(), video)
            self.assertEqual(scritto, base / "riepilogo.html")
            dati = json.loads((base / "riepilogo.json").read_text(encoding="utf-8"))
            self.assertEqual(dati["schema"], riepilogo.SCHEMA_JSON)
            self.assertEqual(dati["stato"], "video_pronto")
            self.assertIn("verdetto", dati)

    def test_condiviso_non_scrive_il_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video_finale.mp4"
            video.write_bytes(b"v")
            with self.assertLogs("slide2video", level="INFO"):
                riepilogo.scrivi_riepilogo(_report(), video, condiviso=True)
            self.assertTrue((base / "riepilogo_condiviso.html").is_file())
            self.assertFalse((base / "riepilogo.json").exists())

    def test_dry_run_finisce_nel_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = base / "video_finale.mp4"
            with self.assertLogs("slide2video", level="INFO"):
                riepilogo.scrivi_riepilogo(
                    _report(), video, dry_run=True, video_presente=False
                )
            dati = json.loads((base / "riepilogo.json").read_text(encoding="utf-8"))
            self.assertEqual(dati["stato"], "dry_run")
            self.assertTrue(dati["dry_run"])


class TestEsitoNellIndice(unittest.TestCase):
    def _cartella(self, base: Path, nome: str, riepilogo_json: object | None) -> Path:
        cartella = base / "lezioni" / nome
        cartella.mkdir(parents=True)
        (cartella / "video_finale.mp4").write_bytes(b"v")
        if riepilogo_json is not None:
            testo = (
                riepilogo_json
                if isinstance(riepilogo_json, str)
                else json.dumps(riepilogo_json)
            )
            (cartella / "riepilogo.json").write_text(testo, encoding="utf-8")
        return cartella

    def test_lettura_tollerante_del_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            buona = self._cartella(
                base, "buona", {"stato": "video_pronto", "da_guardare": [{"voce": "x"}]}
            )
            self.assertEqual(
                lezioni._esito_e_stato_riepilogo(buona), ("video_pronto:1", "ok")
            )
            rotta = self._cartella(base, "rotta", "{non json")
            self.assertEqual(lezioni._esito_e_stato_riepilogo(rotta), ("", "rotto"))
            lista = self._cartella(base, "lista", [1, 2])
            self.assertEqual(lezioni._esito_e_stato_riepilogo(lista), ("", "rotto"))
            senza = self._cartella(base, "senza", None)
            self.assertEqual(lezioni._esito_e_stato_riepilogo(senza), ("", "assente"))
            ignoto = self._cartella(base, "ignoto", {"stato": "boh"})
            self.assertEqual(
                lezioni._badge_esito(lezioni._esito_e_stato_riepilogo(ignoto)[0]), ""
            )

    def test_badge_per_stato(self) -> None:
        self.assertEqual(
            lezioni._badge_esito("video_pronto:0"),
            '<span class="badge si">tutto verificato</span>',
        )
        self.assertEqual(
            lezioni._badge_esito("video_pronto:2"),
            '<span class="badge no">2 da guardare</span>',
        )
        self.assertIn("run interrotta", lezioni._badge_esito("interrotta:0"))
        self.assertIn("prova a secco", lezioni._badge_esito("dry_run:0"))

    def test_indice_mostra_l_esito_solo_se_il_json_c_e(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._cartella(base, "pronta", {"stato": "video_pronto", "da_guardare": []})
            self._cartella(
                base, "da-vedere", {"stato": "video_pronto", "da_guardare": [{}, {}]}
            )
            self._cartella(base, "vecchia", None)
            pagina = lezioni.indice_html(base)
        self.assertIn("tutto verificato", pagina)
        self.assertIn("2 da guardare", pagina)
        self.assertEqual(pagina.count("Esito della lezione"), 2)
        self.assertIn("File presenti nella lezione", pagina)

    def test_info_della_lezione_porta_l_esito(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._cartella(base, "storia", {"stato": "video_pronto", "da_guardare": []})
            voci = lezioni.elenca(base)
        self.assertEqual(len(voci), 1)
        self.assertEqual(voci[0].esito, "video_pronto:0")
        self.assertEqual(lezioni.LezioneInfo("x", None, False, False).esito, "")


if __name__ == "__main__":
    unittest.main()
