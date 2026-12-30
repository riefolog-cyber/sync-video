#!/usr/bin/env python3
"""Batch 155: anteprime delle slide dentro riepilogo.html (data URI).

Verifica:
- `pipeline_verifica._anteprime_slide` produce JPEG ridotti in data URI, rispetta il tetto
  di byte, salta le slide illeggibili;
- la pagina mette la colonna "Anteprima" con `<img class="anteprima">` solo
  quando ci sono anteprime valide, e la copia condivisibile non le porta mai;
- valori non ammessi (schemi eseguibili, SVG, voci enormi) si scartano;
- `--solo-riepilogo` (`rigenera`) ritrova le anteprime dalla cache e la cache
  non le cancella come orfane.
"""

from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import pipeline_cache
import pipeline_verifica
import riepilogo
from riepilogo import riepilogo_html, scrivi_riepilogo

ANTEPRIMA_FINTA = "data:image/jpeg;base64,AAAA"


def _report() -> dict[str, object]:
    return {
        "schema_report": 1,
        "segments": [
            {"slide": 1, "start": 0.0, "end": 30.0},
            {"slide": 2, "start": 30.0, "end": 60.0},
        ],
        "anchors": {"transitions": 0, "anchored": 0, "unanchored_slides": []},
    }


class TestAnteprimeDaSlide(unittest.TestCase):
    def _slide(self, base: Path, nome: str, size: tuple[int, int] = (640, 360)) -> Path:
        percorso = base / nome
        Image.new("RGB", size, (40, 80, 120)).save(percorso)
        return percorso

    def test_produce_jpeg_ridotti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prima = self._slide(base, "a.png")
            seconda = self._slide(base, "b.png")
            mini = pipeline_verifica._anteprime_slide([str(prima), str(seconda)], [1, 2])
        self.assertEqual(sorted(mini), [1, 2])
        for dato in mini.values():
            self.assertTrue(dato.startswith("data:image/jpeg;base64,"))
            immagine = Image.open(io.BytesIO(base64.b64decode(dato.split(",", 1)[1])))
            self.assertLessEqual(max(immagine.size), pipeline_verifica.ANTEPRIMA_LARGHEZZA)

    def test_tetto_di_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prima = self._slide(base, "a.png")
            seconda = self._slide(base, "b.png")
            piene = pipeline_verifica._anteprime_slide([str(prima), str(seconda)], [1, 2])
            tetto = len(piene[1]) + 10
            nessuna = pipeline_verifica._anteprime_slide([str(prima), str(seconda)], [1, 2], max_byte=10)
            una = pipeline_verifica._anteprime_slide([str(prima), str(seconda)], [1, 2], max_byte=tetto)
        self.assertEqual(nessuna, {})
        self.assertEqual(sorted(una), [1])

    def test_slide_illeggibile_saltata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            buona = self._slide(base, "buona.png")
            rotta = base / "rotta.png"
            rotta.write_bytes(b"non e' un png")
            mini = pipeline_verifica._anteprime_slide([str(rotta), str(buona)], [1, 2])
        self.assertEqual(sorted(mini), [2])

    def test_limite_numero_slide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slides = [str(self._slide(base, f"s{i}.png")) for i in range(3)]
            mini = pipeline_verifica._anteprime_slide(slides, [1, 2, 3], max_slide=2)
        self.assertEqual(sorted(mini), [1, 2])


class TestAnteprimeNellaPagina(unittest.TestCase):
    def test_colonna_con_miniatura(self) -> None:
        pagina = riepilogo_html(_report(), "video.mp4", anteprime={1: ANTEPRIMA_FINTA})
        self.assertIn('<th scope="col">Anteprima</th>', pagina)
        self.assertIn('<img class="anteprima" src="data:image/jpeg;base64,AAAA"', pagina)
        # La slide 2 non ha anteprima: la riga resta a cinque colonne (cella vuota).
        self.assertIn('<th scope="row">2</th><td></td>', pagina)

    def test_senza_anteprime_colonne_di_sempre(self) -> None:
        pagina = riepilogo_html(_report(), "video.mp4")
        self.assertNotIn("Anteprima</th>", pagina)
        self.assertNotIn('class="anteprima"', pagina)

    def test_condiviso_non_porta_mai_le_anteprime(self) -> None:
        pagina = riepilogo_html(
            _report(), "video.mp4", condiviso=True, anteprime={1: ANTEPRIMA_FINTA}
        )
        self.assertNotIn("data:image", pagina)
        self.assertNotIn('class="anteprima"', pagina)

    def test_valori_non_ammessi_scartati(self) -> None:
        cattivi: dict[object, str] = {
            "1": "javascript:alert(1)",
            "2": "data:image/svg+xml;base64,AAAA",
            "3": "data:image/jpeg;base64," + "A" * 200_001,
            "x": ANTEPRIMA_FINTA,
            0: ANTEPRIMA_FINTA,
        }
        pagina = riepilogo_html(_report(), "video.mp4", anteprime=cattivi)  # type: ignore[arg-type]
        self.assertNotIn("data:image", pagina)
        self.assertNotIn("javascript:", pagina)

    def test_chiavi_stringa_accettate(self) -> None:
        pagina = riepilogo_html(
            _report(), "video.mp4", anteprime={"1": ANTEPRIMA_FINTA}  # type: ignore[dict-item]
        )
        self.assertIn('<img class="anteprima"', pagina)


class TestAnteprimeInCache(unittest.TestCase):
    def test_scrivi_riepilogo_con_anteprime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"x")
            scritto = scrivi_riepilogo(
                _report(), video, data="22/12/2026", anteprime={1: ANTEPRIMA_FINTA}
            )
            assert scritto is not None
            self.assertIn("data:image/jpeg;base64,AAAA", scritto.read_text(encoding="utf-8"))

    def test_rigenera_ritrova_le_anteprime_dalla_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            video = cache / "video.mp4"
            video.write_bytes(b"x")
            pipeline_cache.save_cache(
                "anteprime_slide", {"anteprime": {1: ANTEPRIMA_FINTA}}, cache
            )
            self.assertEqual(riepilogo.rigenera(cache, video), 0)
            pagina = (cache / "riepilogo.html").read_text(encoding="utf-8")
            self.assertIn('<img class="anteprima"', pagina)
            # La copia condivisa non le vuole, nemmeno rigenerandola.
            self.assertEqual(riepilogo.rigenera(cache, video, condiviso=True), 0)
            condivisa = (cache / "riepilogo_condiviso.html").read_text(encoding="utf-8")
            self.assertNotIn("data:image", condivisa)

    def test_anteprime_non_sono_cache_orfana(self) -> None:
        self.assertIn("anteprime_slide", pipeline_cache.KEEP_CACHE_STEMS)
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pipeline_cache.save_cache(
                "anteprime_slide", {"anteprime": {1: ANTEPRIMA_FINTA}}, cache
            )
            rimosse = pipeline_cache.clean_orphan_cache(set(), cache)
            self.assertEqual(rimosse, 0)
            self.assertTrue((cache / "anteprime_slide.json").exists())


if __name__ == "__main__":
    unittest.main()
