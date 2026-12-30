#!/usr/bin/env python3
"""Design system unico delle due pagine: ``riepilogo.html`` e ``lezioni/index.html``.

Perche' esiste: gli stessi token di colore erano scritti a mano in due stringhe
CSS (``riepilogo._CSS_RIEPILOGO`` e ``lezioni._CSS_INDICE``). Un ritocco a una
palette poteva restare in una pagina sola: i test di coerenza fra le due pagine
se ne accorgevano solo dopo, e il lavoro era doppio. Qui la palette e' UN
dizionario per tema e il blocco CSS dei token si genera da quello.

Il resto del CSS (layout, componenti) resta nelle due pagine, che sono diverse:
due pagine con lo stesso tema, non la stessa pagina.

Il tema si chiama "Quarzo": grafite e lavanda scuro, corallo e turchese come
accenti, spigoli netti e tagli a 45 gradi al posto delle forme morbide.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

TEMA = "Quarzo"

# Un tema = un dizionario "nome del token -> valore". Le chiavi sono i nomi
# senza "--" e l'ordine e' quello in cui i token finiscono nel CSS: si cambia
# solo se cambia il design.
SCURO: dict[str, str] = {
    "bg": "#0f111a",
    "bg2": "#161927",
    "pannello": "#1b1f2e",
    "pannello-alto": "#242a3d",
    "bordo": "#3a4260",
    "bordo2": "#6e79a8",
    "testo": "#f5f4fb",
    "tenue": "#bfc3da",
    "accento": "#ff9e7a",
    "accento2": "#7fe0ff",
    "ok": "#7fe6a8",
    "attesa": "#ffd166",
    "ko": "#ff8d9e",
    "prova": "#cdb4ff",
    "ancora": "#ff9e7a",
    "su-ancora": "#0f111a",
    "stimata": "#343b55",
    "raggio": "14px",
    "ombra": "0 16px 34px rgba(4, 6, 14, .45)",
    "vetro": "rgba(15, 17, 26, .96)",
}

# Nel tema chiaro i colori semantici sono piu' scuri: le tinte vive su carta
# bianca non si leggono e il testo delle pillole sparirebbe. --raggio non c'e':
# resta quello del tema scuro (14px).
CHIARO: dict[str, str] = {
    "bg": "#f7f5fb",
    "bg2": "#ece9f5",
    "pannello": "#ffffff",
    "pannello-alto": "#f3f0fa",
    "bordo": "#d3cde4",
    "bordo2": "#8e87ad",
    "testo": "#161327",
    "tenue": "#524c6e",
    "accento": "#a63b12",
    "accento2": "#0e6a82",
    "ok": "#166b46",
    "attesa": "#7a5200",
    "ko": "#a11f3a",
    "prova": "#5335a8",
    "ancora": "#a63b12",
    "su-ancora": "#ffffff",
    "stimata": "#d7d2e6",
    "ombra": "0 12px 26px rgba(22, 19, 39, .12)",
    "vetro": "rgba(247, 245, 251, .97)",
}

# Terzo tema: contrasto elevato scelto a mano, oltre a forced-colors.
CONTRASTO: dict[str, str] = {
    "bg": "#000000",
    "bg2": "#000000",
    "pannello": "#0a0a0a",
    "pannello-alto": "#1a1a1a",
    "bordo": "#ffffff",
    "bordo2": "#ffffff",
    "testo": "#ffffff",
    "tenue": "#ededed",
    "accento": "#ffe066",
    "accento2": "#7fe3ff",
    "ok": "#7dffb3",
    "attesa": "#ffe066",
    "ko": "#ff9aa8",
    "prova": "#dcc6ff",
    "ancora": "#ffe066",
    "su-ancora": "#000000",
    "stimata": "#5c5c5c",
    "raggio": "2px",
    "ombra": "none",
    "vetro": "rgba(0, 0, 0, .98)",
}

# Token che l'indice delle lezioni usa davvero (non tutti: l'indice non ha
# ko/prova/ancora/stimata). Elenco esplicito: e' il contratto fra le due pagine.
TOKEN_CONDIVISI: tuple[str, ...] = (
    "bg",
    "bg2",
    "pannello",
    "pannello-alto",
    "bordo",
    "bordo2",
    "testo",
    "tenue",
    "accento",
    "accento2",
    "ok",
    "attesa",
)

# Tinte di sfondo dei badge dell'indice: non esistono nel riepilogo, che
# colora le pillole con i soli colori di stato. Nel tema scuro sono traslucide
# (si adattano al pannello), nel chiaro sono tinte piene.
SFONDI_INDICE_SCURO: dict[str, str] = {
    "ok-sfondo": "rgba(127, 230, 168, .14)",
    "attesa-sfondo": "rgba(255, 209, 102, .14)",
}
SFONDI_INDICE_CHIARO: dict[str, str] = {
    "ok-sfondo": "#e0f4e8",
    "attesa-sfondo": "#f7eed6",
}

_COMMENTO_RIEPILOGO = (
    f'/* "{TEMA}": un solo set di token per chiaro e scuro. Grafite e lavanda,\n'
    "   corallo e turchese d'accento, spigoli netti e tagli a 45 gradi;\n"
    "   losanga come marchio. Niente blur fisso ne' ombre pesanti: lo\n"
    "   scorrimento resta fluido anche su computer modesti. */\n"
)
_COMMENTO_INDICE = (
    f'/* Tema "{TEMA}", gli stessi token del riepilogo: grafite e lavanda,\n'
    "   corallo e turchese d'accento, losanga come marchio; luce dal tema di\n"
    "   sistema, niente risorse esterne. Le schede si dispongono da sole su una\n"
    "   griglia che scende di colonna quando lo schermo si stringe. */\n"
)


def _righe(
    token: Mapping[str, str],
    chiavi: Sequence[str] | None = None,
    *,
    rientro: str = "  ",
) -> str:
    """Righe ``--nome: valore;`` per le chiavi richieste (default: tutte).

    Una voce per riga: piu' facile da leggere in un diff e da ritoccare a mano.
    Le chiavi assenti dal dizionario si saltano (un tema puo' ereditare un
    token dal tema scuro, come --raggio nel chiaro).
    """
    nomi = list(token) if chiavi is None else list(chiavi)
    return "".join(
        f"{rientro}--{nome}: {token[nome]};\n" for nome in nomi if nome in token
    )


def blocco_riepilogo() -> str:
    """Token del riepilogo: scuro, chiaro di sistema, i tre temi a mano."""
    return (
        _COMMENTO_RIEPILOGO
        + ":root {\n  color-scheme: dark light;\n"
        + _righe(SCURO)
        + "}\n"
        + "/* Nel tema chiaro i colori semantici sono piu' scuri: le tinte vive su carta\n"
        + "   bianca non si leggono e il testo delle pillole sparirebbe. */\n"
        + "@media (prefers-color-scheme: light) {\n  :root {\n"
        + _righe(CHIARO, rientro="    ")
        + "  }\n}\n"
        + "/* Tema scelto a mano, senza una riga di script: radio nascosti e :has().\n"
        + "   Dove :has() non c'e' i pulsanti non fanno niente e resta il tema di\n"
        + "   sistema, che e' il default. */\n"
        + "html:has(#tema-chiaro:checked) {\n"
        + _righe(CHIARO)
        + "}\n"
        + "html:has(#tema-scuro:checked) {\n"
        + _righe(SCURO)
        + "}\n"
        + "/* Terzo tema: contrasto elevato scelto a mano, oltre a forced-colors. */\n"
        + "html:has(#tema-contrasto:checked) {\n"
        + _righe(CONTRASTO)
        + "}\n"
    )


def blocco_indice() -> str:
    """Token dell'indice delle lezioni: gli stessi del riepilogo + sfondi badge."""
    ordine = (*TOKEN_CONDIVISI, *SFONDI_INDICE_SCURO)
    scuro = {**SCURO, **SFONDI_INDICE_SCURO}
    chiaro = {**CHIARO, **SFONDI_INDICE_CHIARO}
    return (
        _COMMENTO_INDICE
        + ":root {\n  color-scheme: dark light;\n"
        + _righe(scuro, ordine)
        + "}\n"
        + "@media (prefers-color-scheme: light) {\n  :root {\n"
        + _righe(chiaro, ordine, rientro="    ")
        + "  }\n}\n"
    )
