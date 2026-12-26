#!/usr/bin/env python3
"""Design system unico delle due pagine: ``riepilogo.html`` e ``lezioni/index.html``.

Perche' esiste: gli stessi token di colore erano scritti a mano in due stringhe
CSS (``riepilogo._CSS_RIEPILOGO`` e ``lezioni._CSS_INDICE``). Un ritocco a una
palette poteva restare in una pagina sola: i test di coerenza fra le due pagine
se ne accorgevano solo dopo, e il lavoro era doppio. Qui la palette e' UN
dizionario per tema e il blocco CSS dei token si genera da quello.

Il resto del CSS (layout, componenti) resta nelle due pagine, che sono diverse:
due pagine con lo stesso tema, non la stessa pagina.

Il tema si chiama "Bosco".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

TEMA = "Bosco"

# Un tema = un dizionario "nome del token -> valore". Le chiavi sono i nomi
# senza "--" e l'ordine e' quello in cui i token finiscono nel CSS: si cambia
# solo se cambia il design.
SCURO: dict[str, str] = {
    "bg": "#0f1a14",
    "bg2": "#15241b",
    "pannello": "#1a2c21",
    "pannello-alto": "#22382b",
    "bordo": "#35523f",
    "bordo2": "#5a7d63",
    "testo": "#f2f7f1",
    "tenue": "#b3c7b6",
    "accento": "#f2c14e",
    "accento2": "#7fd1ae",
    "ok": "#86d993",
    "attesa": "#f2c14e",
    "ko": "#f08a8a",
    "prova": "#c9b8ff",
    "ancora": "#f2c14e",
    "su-ancora": "#0f1a14",
    "stimata": "#2c4435",
    "raggio": "18px",
    "ombra": "0 14px 30px rgba(0, 0, 0, .35)",
    "vetro": "rgba(15, 26, 20, .96)",
}

# Nel tema chiaro i colori semantici sono piu' scuri: le tinte vive su carta
# bianca non si leggono e il testo delle pillole spariva. --raggio non c'e':
# resta quello del tema scuro (18px).
CHIARO: dict[str, str] = {
    "bg": "#f4f7ef",
    "bg2": "#e7eee0",
    "pannello": "#ffffff",
    "pannello-alto": "#f1f6ea",
    "bordo": "#c9d8c3",
    "bordo2": "#93ad8c",
    "testo": "#14231a",
    "tenue": "#4a5f50",
    "accento": "#a0491f",
    "accento2": "#1f6b4f",
    "ok": "#1c6b3f",
    "attesa": "#7a5200",
    "ko": "#a01f2f",
    "prova": "#4f3ab0",
    "ancora": "#a0491f",
    "su-ancora": "#ffffff",
    "stimata": "#cbd9c7",
    "ombra": "0 12px 26px rgba(20, 35, 26, .12)",
    "vetro": "rgba(244, 247, 239, .97)",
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
    "accento": "#ffd23f",
    "accento2": "#7fe3ff",
    "ok": "#7dffb3",
    "attesa": "#ffd23f",
    "ko": "#ff9aa8",
    "prova": "#dcc6ff",
    "ancora": "#ffd23f",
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

# Tinte di sfondo delle pillole dell'indice: non esistono nel riepilogo, che
# colora le pillole con i soli colori di stato. Nel tema scuro sono traslucide
# (si adattano al pannello), nel chiaro sono tinte piene.
SFONDI_INDICE_SCURO: dict[str, str] = {
    "ok-sfondo": "rgba(134, 217, 147, .14)",
    "attesa-sfondo": "rgba(242, 193, 78, .14)",
}
SFONDI_INDICE_CHIARO: dict[str, str] = {
    "ok-sfondo": "#e2f1e7",
    "attesa-sfondo": "#f8eed7",
}

_COMMENTO_RIEPILOGO = (
    f'/* "{TEMA}": un solo set di token per chiaro e scuro. Forme morbide, luce\n'
    "   d'angolo verde e ambra, foglia come marchio; stessi nomi di classe del\n"
    "   resto del codice. Niente blur fisso ne' ombre pesanti: lo scorrimento\n"
    "   resta fluido anche su computer modesti. */\n"
)
_COMMENTO_INDICE = (
    f'/* Tema "{TEMA}", gli stessi token del riepilogo: forme morbide, luce d\'angolo\n'
    "   verde e ambra, foglia come marchio; luce dal tema di sistema, niente risorse\n"
    "   esterne. Le schede si dispongono da sole su una griglia che scende di\n"
    "   colonna quando lo schermo si stringe. */\n"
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
        + "   bianca non si leggono e il testo delle pillole spariva. */\n"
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
    """Token dell'indice delle lezioni: gli stessi del riepilogo + sfondi pillole."""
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
