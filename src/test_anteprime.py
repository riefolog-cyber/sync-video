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


if __name__ == "__main__":
    unittest.main()
