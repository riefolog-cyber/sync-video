#!/usr/bin/env python3
"""Fallback per iPhone/Safari vecchi nella pagina riepilogo.

Safari su iOS prima del 16.2 non conosce color-mix(), prima del 15.4 non
conosce :has() e :focus-visible, e prima del 14.1 non conosce inset.
Senza questi fallback il tema, la barra, il pulsante video e gli stati
perdevano sfondo o restavano bloccati.
"""

from __future__ import annotations

import unittest

import riepilogo


class TestFallbackSafari(unittest.TestCase):
    def test_fallback_senza_color_mix(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("@supports not (color: color-mix(in srgb, red, blue))", css)
        blocco = css[css.index("@supports not (color: color-mix") :]
        taglio = "@supports not selector(:has"
        if taglio in blocco:
            blocco = blocco[: blocco.index(taglio)]
        for regola in (
            ".hero { background: var(--pannello); }",
            ".meta a.video-link { box-shadow: none; }",
            ".stato.ok { background: var(--pannello-alto); border-color: var(--ok); }",
            ".motivo { background: var(--pannello-alto); }",
            ".tempo-svg { border-color: var(--bordo); background: var(--bg2); }",
        ):
            self.assertIn(regola, blocco)

    def test_tema_nascosto_senza_has(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("@supports not selector(:has(*)) {\n  .tema { display: none; }\n}", css)

    def test_focus_visibile_senza_focus_visible(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertIn("@supports not selector(:focus-visible)", css)
        self.assertIn(".salta:focus { top: 14px; }", css)

    def test_niente_inset_e_prefissi_ios(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        self.assertNotIn("inset:", css)
        self.assertIn("position: -webkit-sticky; position: sticky;", css)
        self.assertIn("-webkit-text-size-adjust: 100%", css)
        self.assertIn("-webkit-tap-highlight-color: transparent", css)

    def test_iphone_stretto(self) -> None:
        css = riepilogo._CSS_RIEPILOGO
        mobile = css[css.index("@media (max-width: 560px)") : css.index(".anello {")]
        self.assertIn(".blocco { padding: 18px 16px; }", mobile)
        self.assertIn(".elenco { overflow-x: auto; -webkit-overflow-scrolling: touch; }", mobile)
        self.assertIn("max-width: 100%; vertical-align: middle;", css)


if __name__ == "__main__":
    unittest.main()
