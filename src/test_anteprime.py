#!/usr/bin/env python3
"""Test del foglio anteprime: griglia scritta e difesa dalle immagini enormi."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import anteprime


class TestFoglioAnteprime(unittest.TestCase):
    def _slide(self, base: Path, nome: str, dim: tuple[int, int], colore: tuple[int, int, int]) -> str:
        from PIL import Image

        percorso = base / nome
        Image.new("RGB", dim, colore).save(percorso)
        return str(percorso)

    def test_griglia_scritta_con_una_riga(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slides = [
                self._slide(base, "a.png", (40, 30), (255, 0, 0)),
                self._slide(base, "b.png", (40, 30), (0, 255, 0)),
            ]
            out = base / "foglio.png"
            scritto = anteprime.foglio_anteprime(slides, out, colonne=2, larghezza_cella=64)
            self.assertEqual(scritto, out)
            with Image.open(out) as img:
                # Due celle da 64px in una riga; altezza = slide ridotta + didascalia.
                self.assertEqual(img.width, 128)
                self.assertEqual(img.height, 48 + anteprime.ALTEZZA_DIDASCALIA)

    def test_minuto_ignora_valori_non_finiti(self) -> None:
        self.assertEqual(anteprime._minuto(float("inf")), "0:00")
        self.assertEqual(anteprime._minuto(float("nan")), "0:00")
        self.assertEqual(anteprime._minuto(-5), "0:00")
        self.assertEqual(anteprime._minuto(90), "1:30")

    def test_slide_oltre_il_tetto_pixel_saltata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slides = [self._slide(base, "a.png", (40, 30), (10, 20, 30))]
            out = base / "foglio.png"
            # 40x30 = 1200 pixel: col tetto a 100 la slide si scarta PRIMA di
            # decodificarla, e senza niente di leggibile non si scrive il foglio.
            self.assertIsNone(anteprime.foglio_anteprime(slides, out, max_pixel=100))
            self.assertFalse(out.exists())
            self.assertEqual(anteprime.foglio_anteprime(slides, out, max_pixel=1200), out)

    def test_solo_le_slide_entro_il_tetto_finiscono_nel_foglio(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            grande = self._slide(base, "grande.png", (40, 30), (255, 0, 0))  # 1200 px
            piccola = self._slide(base, "piccola.png", (10, 10), (0, 255, 0))  # 100 px
            out = base / "foglio.png"
            scritto = anteprime.foglio_anteprime(
                [grande, piccola], out, colonne=2, larghezza_cella=64, max_pixel=500
            )
            self.assertEqual(scritto, out)
            with Image.open(out) as img:
                # Resta una sola cella: la griglia tiene le due colonne
                # richieste, ma l'altezza e' quella della sola slide valida.
                self.assertEqual(img.width, 128)
                self.assertEqual(img.height, 64 + anteprime.ALTEZZA_DIDASCALIA)


class TestAnteprimeRiusate(unittest.TestCase):
    """Le anteprime della pagina si riusano dalla cache se la slide e' uguale.

    La firma e' (byte, mtime_ns) del file: se coincide si restituisce il data
    URI gia' calcolato senza riaprire l'immagine; se e' cambiata si ricalcola.
    Senza questa distinzione o si ricodificava sempre (spreco) o si riusava
    un'anteprima di un'altra slide (immagine sbagliata nella pagina).
    """

    def _slide(self, base: Path, nome: str, dim: tuple[int, int] = (40, 30)) -> Path:
        from PIL import Image

        percorso = base / nome
        Image.new("RGB", dim, (10, 20, 30)).save(percorso)
        return percorso

    def test_firma_coincidente_riusa_senza_ricodificare(self) -> None:
        import pipeline_verifica

        with tempfile.TemporaryDirectory() as tmp:
            slide = self._slide(Path(tmp), "a.png")
            firme = pipeline_verifica._firme_slide([str(slide)], [1])
            self.assertEqual(list(firme), ["1"])
            self.assertEqual(len(firme["1"]), 2)
            finta = "data:image/jpeg;base64,FINTA"
            firma = firme["1"]
            mini = pipeline_verifica._anteprime_slide(
                [str(slide)], [1], riusabili={"1": (firma[0], firma[1], finta)}
            )
        # Il data URI finto torna tale e quale: nessuna decodifica dell'immagine.
        self.assertEqual(mini, {1: finta})

    def test_firma_diversa_ricalcola(self) -> None:
        import pipeline_verifica

        with tempfile.TemporaryDirectory() as tmp:
            slide = self._slide(Path(tmp), "a.png")
            mini = pipeline_verifica._anteprime_slide(
                [str(slide)],
                [1],
                riusabili={"1": (1, 1, "data:image/jpeg;base64,VECCHIA")},
            )
        self.assertTrue(mini[1].startswith("data:image/jpeg;base64,"))
        self.assertNotEqual(mini[1], "data:image/jpeg;base64,VECCHIA")

    def test_riuso_rispetta_il_tetto_di_byte(self) -> None:
        import pipeline_verifica

        with tempfile.TemporaryDirectory() as tmp:
            slide = self._slide(Path(tmp), "a.png")
            firme = pipeline_verifica._firme_slide([str(slide)], [1])
            firma = firme["1"]
            mini = pipeline_verifica._anteprime_slide(
                [str(slide)],
                [1],
                max_byte=10,
                riusabili={"1": (firma[0], firma[1], "data:image/jpeg;base64,FINTA")},
            )
        # Anche riusata, l'anteprima rispetta lo stesso tetto delle nuove.
        self.assertEqual(mini, {})

    def test_slide_oltre_il_tetto_pixel_saltata(self) -> None:
        import pipeline_verifica

        with (
            mock.patch.object(pipeline_verifica, "ANTEPRIME_MAX_PIXEL", 100),
            tempfile.TemporaryDirectory() as tmp,
        ):
            slide = self._slide(Path(tmp), "a.png")  # 40x30 = 1200 pixel
            mini = pipeline_verifica._anteprime_slide([str(slide)], [1])
        self.assertEqual(mini, {})


class TestCacheAnteprime(unittest.TestCase):
    """La cache ``anteprime_slide`` si valida campo per campo prima del riuso."""

    DATO = "data:image/jpeg;base64,AAAA"

    def _riusabili(self, dati: object) -> dict[str, tuple[int, int, str]]:
        from anteprime_cache import riusabili_da_cache

        return riusabili_da_cache(dati)

    def test_cache_valida_diventa_riusabile(self) -> None:
        dati = {"anteprime": {"1": self.DATO}, "fonti": {"1": [10, 20]}}
        self.assertEqual(self._riusabili(dati), {"1": (10, 20, self.DATO)})

    def test_cache_vecchia_senza_firme_ignorata(self) -> None:
        self.assertEqual(self._riusabili({"anteprime": {"1": self.DATO}}), {})
        self.assertEqual(self._riusabili({"fonti": {"1": [10, 20]}}), {})
        self.assertEqual(self._riusabili([]), {})

    def test_firma_o_dato_non_validi_esclusi(self) -> None:
        dati = {
            "anteprime": {
                "1": "javascript:alert(1)",
                "2": self.DATO,
                "3": self.DATO,
                "4": self.DATO,
                "5": self.DATO,
            },
            "fonti": {
                "1": [10, 20],
                "2": [True, 20],
                "3": [10],
                "4": "10,20",
                "5": [10, 20],
            },
        }
        self.assertEqual(self._riusabili(dati), {"5": (10, 20, self.DATO)})

    def test_anteprime_valide_rifiuta_chiavi_unicode_e_newline(self) -> None:
        from anteprime_cache import anteprime_valide

        dati = {
            "1": self.DATO,
            " 2 ": self.DATO,
            "²": self.DATO,
            "3": self.DATO + "\n",
            "-1": self.DATO,
            "True": self.DATO,
        }
        self.assertEqual(anteprime_valide(dati), {1: self.DATO, 2: self.DATO})


class TestRiferimentiFrame(unittest.TestCase):
    def test_slide_non_mostrate_ereditano_la_precedente(self) -> None:
        import pipeline_verifica

        # Prima slide mostrata la 3: gli indici 1, 2 e 4 (saltato) usano la 3;
        # la 5 e' mostrata e chiude la lista.
        riferimenti = pipeline_verifica._slide_files_per_verifica(
            [3, 5], ["/tmp/terza.png", "/tmp/quinta.png"]
        )
        self.assertEqual(
            riferimenti,
            ["/tmp/terza.png"] * 4 + ["/tmp/quinta.png"],
        )


if __name__ == "__main__":
    unittest.main()
