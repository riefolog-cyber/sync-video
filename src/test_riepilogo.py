#!/usr/bin/env python3
"""Il riepilogo della lezione (`riepilogo.html`): un solo artefatto.

Il referto JSON resta tecnico; qui si verifica che la pagina leggibile dica le
cose giuste: quante pagine, quante ancore, la sezione piu' corta, da dove
vengono slide e voce, e cosa guardare a mano. Non deve MAI interrompere la run,
nemmeno con un report malformato.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar, cast
from unittest.mock import patch

import riepilogo
from pipeline_report import print_timing
from riepilogo import riepilogo_html, rigenera, scrivi_riepilogo


def _report(**extra: object) -> dict[str, object]:
    report: dict[str, object] = {
        "versione": "1.2.3",
        "segments": [
            {"slide": 1, "start": 0.0, "end": 120.0, "duration": 120.0},
            {"slide": 2, "start": 120.0, "end": 150.0, "duration": 30.0},
        ],
        "anchors": {
            "transitions": 1,
            "anchored": 1,
            "unanchored_slides": [],
            "mentions_off": [],
        },
        "notes": {"tempi": {"ocr": 8, "trascrizione": 207, "sincronizzazione": 3}},
    }
    report.update(extra)
    return report


class TestStatoDelFoglio(unittest.TestCase):
    """La riga di stato in cima: prima lo stato andava dedotto dalla tabella.

    Un dry-run senza le righe "Esito"/"Video" sembrava una run riuscita; ora
    c'e' una riga sola che lo dice, e ogni caso ha il suo verdetto.
    """

    def test_i_quattro_stati(self) -> None:
        interrotta = riepilogo_html(
            _report(motivo_interruzione="trascrizione_troncata"), "video_finale.mp4"
        )
        self.assertIn("❌ run interrotta", interrotta)
        self.assertIn("🧪 dry-run", riepilogo_html(_report(), "video_finale.mp4", dry_run=True))
        assente = riepilogo_html(_report(), "video_finale.mp4", video_presente=False)
        self.assertIn("⚠️ video assente", assente)
        self.assertIn("✅ video generato", riepilogo_html(_report(), "video_finale.mp4"))


class TestPaginaHtml(unittest.TestCase):
    """La pagina HTML: autoconsistente, sicura, con la timeline dei segmenti."""

    def test_e_autoconsistente(self) -> None:
        """Nessuna risorsa esterna: si apre offline, anche da una chiavetta."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertTrue(pagina.startswith("<!DOCTYPE html>"))
        self.assertIn('<html lang="it">', pagina)
        self.assertIn("<title>Riepilogo", pagina)
        for vietato in ("<script", "http://", "https://", "src=", "<link"):
            self.assertNotIn(vietato, pagina)

    def test_tema_chiaro_e_scuro(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn("prefers-color-scheme", pagina)
        self.assertIn("color-scheme", pagina)

    def test_i_nomi_del_report_sono_escapati(self) -> None:
        """Un nome file non deve poter iniettare markup (il report e' input)."""
        report = _report(
            sorgenti={"pdf": "<script>alert(1)</script>.pdf", "audio": "voce.m4a"},
            versione="1.0 & <b>",
        )
        pagina = riepilogo_html(report, '<img src=x onerror=alert(1)>.mp4')
        self.assertNotIn("<script>", pagina)
        self.assertNotIn("<img src=x", pagina)
        self.assertIn("&lt;script&gt;", pagina)
        self.assertIn("&amp;", pagina)

    def test_una_barra_per_segmento(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertEqual(pagina.count('class="segmento'), 2)
        self.assertIn("La lezione in una riga di tempo", pagina)

    def test_lo_stato_ha_la_sua_classe(self) -> None:
        self.assertIn('class="stato ok"', riepilogo_html(_report(), "video_finale.mp4"))
        self.assertIn(
            'class="stato manca"',
            riepilogo_html(_report(), "video_finale.mp4", video_presente=False),
        )
        interrotta = _report(motivo_interruzione="trascrizione_troncata")
        self.assertIn('class="stato ko"', riepilogo_html(interrotta, "video_finale.mp4"))

    def test_hero_e_navigazione(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('class="hero"', pagina)
        self.assertIn('class="sintesi"', pagina)
        self.assertIn('href="#tempo"', pagina)
        self.assertIn('href="#mano"', pagina)

    def test_anello_delle_ancore(self) -> None:
        """L'anello dice a colpo d'occhio quanti confini sono misurati a voce."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn("--pct:100", pagina)
        self.assertIn("1/1", pagina)

    def test_verifica_del_video_con_la_sua_barra(self) -> None:
        report = _report(
            frame_check={"checked": 4, "coherent": 3, "mismatches": [{"slide": 2}]}
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("3 su 4 frame coerenti", pagina)
        self.assertIn('class="barra-frame"', pagina)
        self.assertIn("1 segmento non corrisponde alla slide dichiarata", pagina)

    def test_asse_dei_minuti(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('class="tacca"', pagina)
        self.assertIn("0:00", pagina)
        self.assertIn('viewBox="0 0 1000 80"', pagina)

    def test_i_marker_degli_annunci(self) -> None:
        """Dove l'annuncio e' stato pronunciato e di quanto sbaglia il video."""
        report = _report(
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [{"slide": 2, "mention": 60.0, "declared": 75.0}],
            }
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn('class="marker"', pagina)
        self.assertIn('class="scarto"', pagina)

    def test_il_verdetto_di_segmento_diventa_un_bordo(self) -> None:
        report = _report(
            segments=[
                {"slide": 1, "start": 0.0, "end": 10.0, "verdict": "disallineata"},
                {"slide": 2, "start": 10.0, "end": 20.0, "verdict": "incerto"},
            ]
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("verdetto-disallineata", pagina)
        self.assertIn("verdetto-incerto", pagina)

    def test_il_segmento_sospetto_porta_ai_dubbi(self) -> None:
        """Click sul segmento sospetto = salto a "Cosa guardare a mano", senza JS.

        Il controllo e' DENTRO l'SVG: anche la navigazione ha un
        `<a href="#mano">`, quindi cercarlo in tutta la pagina non direbbe
        niente.
        """

        def svg(pagina: str) -> str:
            return pagina.split("<svg", 1)[1].split("</svg>", 1)[0]

        sospetto = _report(
            segments=[{"slide": 1, "start": 0.0, "end": 10.0, "verdict": "disallineata"}]
        )
        self.assertIn('<a href="#mano"', svg(riepilogo_html(sospetto, "video_finale.mp4")))
        # Un segmento senza verdetto resta un rettangolo, non un link.
        self.assertNotIn('<a href="#mano"', svg(riepilogo_html(_report(), "video_finale.mp4")))

    def test_frame_senza_ancore_non_ha_il_bordo(self) -> None:
        """Se non c'e' l'anello, il blocco video non deve iniziare con un bordo."""
        report = _report(
            anchors={"transitions": 0, "anchored": 0, "unanchored_slides": []},
            frame_check={"checked": 2, "coherent": 2, "mismatches": []},
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("frame nudo", pagina)
        self.assertIn("2 su 2 frame coerenti", pagina)

    def test_nessun_marcatore_pericoloso(self) -> None:
        """Il report e' input: niente markup attivo, neanche nei nuovi campi.

        `javascript:` come TESTO e' innocuo (e resta leggibile): pericoloso e'
        solo in un attributo `href`/`src`, che qui non viene mai costruito da
        dati del report.
        """
        report = _report(
            sorgenti={"pdf": "javascript:alert(1)", "audio": "voce.m4a"},
            versione='<iframe src="x"></iframe>',
        )
        pagina = riepilogo_html(report, '<svg onload="alert(1)">.mp4')
        for pericoloso in (
            "<iframe",
            "<object",
            "<embed",
            "<script",
            '<svg onload',
            'href="javascript:',
            'src="javascript:',
        ):
            self.assertNotIn(pericoloso, pagina)
        self.assertIn("&lt;iframe", pagina)
        self.assertIn("&lt;svg", pagina)
        self.assertIn("javascript:alert(1)</code>", pagina)

    def test_e_una_dashboard_a_due_colonne(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('class="griglia"', pagina)
        self.assertEqual(pagina.count('class="colonna"'), 2)

    def test_striscia_con_stato_e_sezioni(self) -> None:
        """Una sola barra sticky: stato e pillole di navigazione insieme."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('class="striscia"', pagina)
        striscia = pagina.split('class="striscia"', 1)[1].split("</div>", 1)[0]
        self.assertIn('class="stato ok"', striscia)
        self.assertIn('href="#mano"', striscia)

    def test_senza_segmenti_lo_stato_vuoto_si_spiega(self) -> None:
        """Un report senza slide non lascia un buco nella colonna sinistra."""
        pagina = riepilogo_html(
            _report(segments=[], anchors={"transitions": 0, "anchored": 0}),
            "video_finale.mp4",
        )
        self.assertIn("Nessuna slide nella timeline", pagina)
        self.assertNotIn('class="tempo-svg"', pagina)

    def test_la_stampa_non_perde_barre_e_stato(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn("print-color-adjust: exact", pagina)
        self.assertIn(".striscia { display: none; }", pagina)

    def test_il_verdetto_dice_cosa_fare(self) -> None:
        """La prima riga risponde a "il video e' buono?": quattro casi."""
        self.assertIn(
            "Tutto verificato: nessun confine da controllare a mano.",
            riepilogo_html(_report(), "video_finale.mp4"),
        )
        self.assertIn(
            "Prova a secco",
            riepilogo_html(_report(), "video_finale.mp4", dry_run=True),
        )
        self.assertIn(
            "non è nella cartella",
            riepilogo_html(_report(), "video_finale.mp4", video_presente=False),
        )
        self.assertIn(
            "interrotta: il motivo",
            riepilogo_html(
                _report(motivo_interruzione="trascrizione_troncata"), "video_finale.mp4"
            ),
        )

    def test_il_verdetto_conta_i_dubbi_e_i_misurati(self) -> None:
        report = _report(
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [{"slide": 2, "mention": 60.0, "declared": 75.0}],
            }
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("Un confine da controllare a mano.", pagina)
        self.assertIn("1 su 1 misurati a voce.", pagina)

    def test_il_verdetto_non_chiama_confine_la_coda(self) -> None:
        """La coda senza parole e' una cosa da guardare, non un confine."""
        report = _report(
            anchors={"transitions": 1, "anchored": 0, "unanchored_slides": []},
            coda_senza_parole=120.0,
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("Una cosa da controllare a mano.", pagina)
        self.assertNotIn("Un confine da controllare a mano.", pagina)

    def test_il_verdetto_senza_pagine(self) -> None:
        pagina = riepilogo_html({"segments": [], "anchors": {}}, "video_finale.mp4")
        self.assertIn("Nessuna slide nella timeline.", pagina)

    def test_la_copertina_porta_data_e_versione(self) -> None:
        """In un archivio cartaceo data e versione servono in testa, non nel corpo."""
        pagina = riepilogo_html(_report(versione="v9"), "video.mp4", "13/12/2026")
        copertina = pagina.split('class="copertina"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Lezione del 13/12/2026", copertina)
        self.assertIn("versione <code>v9</code>", copertina)

    def test_la_copertina_di_stampa(self) -> None:
        """Una pagina di apertura in stampa, poi il contenuto."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('class="copertina"', pagina)
        self.assertIn(".copertina { display: block; break-after: page;", pagina)

    def test_la_stampa_ha_un_intestazione_ripetuta(self) -> None:
        """`position: fixed` in `@media print`: il titolo si ripete su ogni pagina."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('class="stampa"', pagina)
        self.assertIn(".stampa { display: block; position: fixed;", pagina)
        self.assertIn(".striscia { display: none; }", pagina)

    def test_l_accento_dell_hero_segue_lo_stato(self) -> None:
        self.assertIn('data-stato="ok"', riepilogo_html(_report(), "video_finale.mp4"))
        self.assertIn(
            'data-stato="prova"',
            riepilogo_html(_report(), "video_finale.mp4", dry_run=True),
        )
        interrotta = _report(motivo_interruzione="trascrizione_troncata")
        self.assertIn('data-stato="ko"', riepilogo_html(interrotta, "video_finale.mp4"))

    def test_un_abort_ha_la_sua_pagina(self) -> None:
        """Interrotta: niente dashboard vuota, ma "cosa fare" e i tempi dove si e' fermata."""
        report = _report(
            motivo_interruzione="trascrizione_troncata",
            tempi={"ocr": 8, "trascrizione": 200, "sincronizzazione": 0},
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("Cosa fare", pagina)
        self.assertIn("Rigenera il podcast completo", pagina)
        self.assertNotIn('class="kpi"', pagina)
        self.assertIn("Tempi della run", pagina)

    def test_la_pagina_normale_non_ha_cosa_fare(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertNotIn("Cosa fare", pagina)
        self.assertIn('class="kpi"', pagina)

    def test_il_tema_si_sceglie_senza_script(self) -> None:
        """Auto / Chiaro / Scuro con radio + :has(); nessuno script."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        for ancora in ('id="tema-auto"', 'id="tema-chiaro"', 'id="tema-scuro"', 'id="tema-contrasto"'):
            self.assertIn(ancora, pagina)
        self.assertIn("html:has(#tema-chiaro:checked)", pagina)
        self.assertIn("html:has(#tema-scuro:checked)", pagina)
        self.assertIn("html:has(#tema-contrasto:checked)", pagina)
        self.assertNotIn("<script", pagina)
        self.assertIn(".tema { display: none; }", pagina)  # in stampa non serve

    def test_elenco_delle_slide_in_tabella(self) -> None:
        """La riga di tempo ha anche l'elenco leggibile: numeri, inizio, tipo."""
        report = _report(
            segments=[
                {"slide": 1, "start": 0.0, "end": 120.0, "duration": 120.0},
                {"slide": 2, "start": 120.0, "end": 150.0, "duration": 30.0},
            ],
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [2],
                "mentions_off": [],
            },
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn('<details class="elenco">', pagina)
        self.assertIn("Elenco delle slide (2)", pagina)
        self.assertIn(
            '<th scope="row">1</th><td><a href="video_finale.mp4#t=0" '
            'title="Apri il video al minuto 0:00 (slide 1)">0:00</a></td><td>2m00s</td>',
            pagina,
        )
        self.assertIn("annunciata a voce", pagina)
        self.assertIn("stimata dal contenuto", pagina)

    def test_le_barre_non_escono_dal_viewbox(self) -> None:
        """Con molte slide brevissime la larghezza minima non deve sforare 1000."""
        segmenti = [
            {"slide": n, "start": n * 0.001, "end": (n + 1) * 0.001, "duration": 0.001}
            for n in range(1, 601)
        ]
        pagina = riepilogo_html(_report(segments=segmenti), "video_finale.mp4")
        svg = pagina.split("<svg", 1)[1].split("</svg>", 1)[0]
        barre = re.findall(
            r'class="segmento[^"]*" x="([0-9.]+)" y="0" width="([0-9.]+)"', svg
        )
        self.assertTrue(barre)
        for x, larghezza in barre:
            self.assertLessEqual(float(x) + float(larghezza), 1000.0 + 1e-6)

    def test_percentuali_sporche_restano_tra_zero_e_cento(self) -> None:
        """Un report con più ancore delle transizioni non disegna oltre il 100%."""
        report = _report(
            anchors={"transitions": 2, "anchored": 9, "unanchored_slides": []},
            frame_check={"checked": 2, "coherent": 9, "mismatches": []},
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("--pct:100", pagina)
        self.assertIn("width:100%", pagina)
        self.assertNotIn("--pct:450", pagina)
        self.assertNotIn("width:450%", pagina)

    def test_gli_abort_e_i_frame_indicano_la_cartella_giusta(self) -> None:
        """I frame della verifica stanno in .cache/verify_frames/, non in .analysis_frames/."""
        for motivo in ("verifica_frame_incompleta", "verifica_frame_fallita"):
            pagina = riepilogo_html(_report(motivo_interruzione=motivo), "video_finale.mp4")
            self.assertIn(".cache/verify_frames/", pagina)
            self.assertNotIn(".analysis_frames", pagina)
        report = _report(
            frame_check={"checked": 4, "coherent": 3, "mismatches": [{"slide": 2}]}
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn("in .cache/verify_frames/", pagina)
        self.assertNotIn(".analysis_frames", pagina)

    def test_un_segmento_solo_usa_il_singolare(self) -> None:
        due = _report(
            frame_check={
                "checked": 4,
                "coherent": 2,
                "mismatches": [{"slide": 2}, {"slide": 3}],
            }
        )
        self.assertIn(
            "2 segmenti non corrispondono alla slide dichiarata",
            riepilogo_html(due, "video_finale.mp4"),
        )

    def test_il_video_e_un_link_solo_se_e_un_file_semplice(self) -> None:
        """Si apre il video accanto alla pagina, ma un nome con `:` non diventa un href."""
        pagina = riepilogo_html(_report(), "lezione 1.mp4")
        self.assertIn(
            '<a class="video-link" href="lezione%201.mp4">lezione 1.mp4</a>', pagina
        )
        cattivo = riepilogo_html(_report(), "javascript:alert(1).mp4")
        self.assertNotIn('href="javascript:', cattivo)
        self.assertIn("<code>javascript:alert(1).mp4</code>", cattivo)
        with_path = riepilogo_html(_report(), "cartella\\video.mp4")
        self.assertNotIn('href="cartella', with_path)
        punti = riepilogo_html(_report(), "..")
        self.assertNotIn('href=".."', punti)

    def test_la_stampa_usa_i_colori_del_tema_chiaro(self) -> None:
        """Con il tema di sistema scuro la carta resta bianca: testi leggibili."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        inizio = pagina.index("@media print {")
        blocco = pagina[inizio : pagina.index("@media (prefers-reduced-motion", inizio)]
        self.assertIn("--pannello: #fff", blocco)
        self.assertIn("--tenue: #475569", blocco)
        self.assertIn("--ok: #166b46", blocco)

    def test_l_orologio_non_diventa_negativo(self) -> None:
        self.assertEqual(riepilogo._orologio(-5.0), "0:00")

    def test_svg_con_link_non_e_un_img(self) -> None:
        """`role="img"` rende i figli presentazionali: i link ai dubbi sparirebbero."""
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn('role="group" aria-label="Sequenza delle slide', pagina)
        self.assertNotIn('role="img" aria-label="Sequenza delle slide', pagina)

    def test_scrivi_riepilogo_scrive_la_pagina(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "video_finale.mp4"
            output.write_bytes(b"finto")
            path = scrivi_riepilogo(_report(), output)
            self.assertIsNotNone(path)
            assert path is not None  # per mypy
            self.assertEqual(path.name, "riepilogo.html")
            self.assertTrue(path.exists())
            self.assertFalse((Path(td) / "riepilogo.md").exists())
            self.assertIn("Riepilogo della lezione", path.read_text(encoding="utf-8"))


class TestRiepilogo(unittest.TestCase):
    """Cosa deve dire la pagina, comportamento per comportamento.

    Il markdown e' stato tolto (batch 117): le stesse promesse ora si
    verificano sull'HTML, che e' l'unico artefatto prodotto.
    """

    def test_dice_pagine_ancore_e_pagina_piu_corta(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn("<b>2</b> pagine", pagina)
        self.assertIn("1 su 1", pagina)  # scheda "Ancore usate"
        self.assertIn("2 · 30s", pagina)  # pagina piu' breve
        self.assertIn("video_finale.mp4", pagina)

    def test_senza_dubbi_lo_dice(self) -> None:
        pagina = riepilogo_html(_report())
        self.assertIn("Niente: tutti i confini sono quelli annunciati a voce.", pagina)

    def test_i_dubbi_sono_elencati_con_i_due_tempi(self) -> None:
        report = _report(
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [{"slide": 2, "mention": 60.0, "declared": 75.0}],
            }
        )
        pagina = riepilogo_html(report)
        self.assertIn("slide 2: annunciata a 1m00s ma mostrata da 1m15s", pagina)
        self.assertIn("in ritardo", pagina)

    def test_una_sola_pagina_non_parla_di_confini(self) -> None:
        # Con una pagina sola non ci sono confini: dire "stimati dal contenuto"
        # sarebbe una diagnosi inventata.
        report = _report(
            segments=[{"slide": 1, "start": 0.0, "end": 60.0, "duration": 60.0}],
            anchors={"transitions": 0, "anchored": 0, "unanchored_slides": []},
        )
        pagina = riepilogo_html(report)
        self.assertIn("Una sola pagina", pagina)
        self.assertNotIn("stimati dal contenuto", pagina)

    def test_dice_se_la_trascrizione_e_stata_ripresa(self) -> None:
        pagina = riepilogo_html(_report(notes={"ripresa_da": 720.0}))
        self.assertIn("Trascrizione ripresa", pagina)
        self.assertIn("12m00s", pagina)

    def test_le_note_stanno_in_cima_nel_report_vero(self) -> None:
        # `_build_sync_report` fa `report.update(notes)`: le note sono in cima,
        # non sotto "notes". Se il riepilogo le cerca solo annidate, ripresa e
        # tempi non compaiono mai in un report vero.
        report = _report(ripresa_da=600.0, tempi={"ocr": 8, "trascrizione": 207})
        pagina = riepilogo_html(report)
        self.assertIn("10m00s", pagina)
        self.assertIn("trascrizione", pagina)
        self.assertIn("3m27s", pagina)  # 207s formattati

    def test_dry_run_dice_che_il_video_non_c_e(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4", dry_run=True)
        self.assertIn("🧪 dry-run", pagina)
        self.assertIn("nessun video generato", pagina)

    def test_dice_quando_il_video_non_c_e_piu(self) -> None:
        pagina = riepilogo_html(_report(), "video_finale.mp4", video_presente=False)
        self.assertIn("video assente dalla cartella", pagina)
        self.assertNotIn(
            "video assente dalla cartella",
            riepilogo_html(_report(), "video_finale.mp4"),
        )

    def test_rigenerando_dice_se_il_video_manca(self) -> None:
        # La stessa informazione passando dal disco: la rigenerazione guarda il
        # file, non si fida del nome. (La pipeline no: scrive il riepilogo
        # PRIMA di renderizzare, quindi li' il video non c'e' ancora.)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "cache"
            cache.mkdir()
            (cache / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            video = base / "video_finale.mp4"
            self.assertEqual(rigenera(cache, video), 0)
            pagina = (base / "riepilogo.html").read_text(encoding="utf-8")
            self.assertIn("video assente dalla cartella", pagina)
    def test_dice_da_dove_vengono_slide_e_voce(self) -> None:
        pagina = riepilogo_html(
            _report(sorgenti={"pdf": "lezione 3.pdf", "audio": "voce.m4a"})
        )
        self.assertIn("slide da <code>lezione 3.pdf</code>", pagina)
        self.assertIn("voce da <code>voce.m4a</code>", pagina)

    def test_un_report_malformato_non_esplode(self) -> None:
        # La promessa e' "mai fatale": dopo il video, un traceback qui
        # rovinerebbe una run gia' riuscita.
        rotto = {
            "segments": [{"slide": "x", "start": "a", "end": "b", "duration": "c"}],
            "anchors": ["non", "un", "dict"],
            "notes": "nemmeno",
        }
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            video.write_bytes(b"x")
            path = scrivi_riepilogo(rotto, video)
            self.assertIsNotNone(path)
            assert path is not None
            self.assertIn("Pagine", path.read_text(encoding="utf-8"))

    def test_scrive_il_file_accanto_al_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            video.write_bytes(b"x")
            path = scrivi_riepilogo(_report(), video)
            self.assertIsNotNone(path)
            assert path is not None  # per il type-checker
            self.assertEqual(path.name, "riepilogo.html")
            self.assertTrue(path.exists())
            self.assertIn("Lezione del", path.read_text(encoding="utf-8"))

    def test_il_markdown_non_viene_piu_scritto(self) -> None:
        """Un solo artefatto: il `.md` non deve ricomparire per abitudine."""
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video_finale.mp4"
            video.write_bytes(b"x")
            scrivi_riepilogo(_report(), video)
            self.assertFalse((Path(tmp) / "riepilogo.md").exists())


class TestConfrontoConLaRunPrecedente(unittest.TestCase):
    """La pagina dice se la run e' stata piu' veloce o piu' lenta della prima."""

    def _cache(self, base: Path, riga: dict[str, object] | None) -> Path:
        if riga is not None:
            (base / "timing_history.jsonl").write_text(json.dumps(riga) + "\n", encoding="utf-8")
        return base

    def test_mostra_il_confronto(self) -> None:
        report = _report(tempi={"ocr": 8, "trascrizione": 207, "sincronizzazione": 3})
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._cache(
                Path(tmp), {"ocr": 8, "transcribe": 215, "sync": 3, "total": 300}
            )
            pagina = riepilogo_html(report, "v.mp4", cache_dir=cache)
        self.assertIn("Rispetto alla run precedente", pagina)
        self.assertIn("trascrizione -8 s", pagina)

    def test_la_run_stessa_non_si_confronta(self) -> None:
        """`--solo-riepilogo`: in cima allo storico c'e' gia' questa run."""
        report = _report(tempi={"ocr": 8, "trascrizione": 207, "sincronizzazione": 3})
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._cache(Path(tmp), {"ocr": 8, "transcribe": 207, "sync": 3})
            pagina = riepilogo_html(report, "v.mp4", cache_dir=cache)
        self.assertNotIn("Rispetto alla run precedente", pagina)

    def test_senza_storico_niente_nota(self) -> None:
        report = _report(tempi={"ocr": 8, "trascrizione": 207, "sincronizzazione": 3})
        with tempfile.TemporaryDirectory() as tmp:
            pagina = riepilogo_html(report, "v.mp4", cache_dir=Path(tmp))
        self.assertNotIn("Rispetto alla run precedente", pagina)

    def test_una_riga_corrotta_non_lo_ferma(self) -> None:
        report = _report(tempi={"ocr": 8, "trascrizione": 207, "sincronizzazione": 3})
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "timing_history.jsonl").write_text("non json\n", encoding="utf-8")
            pagina = riepilogo_html(report, "v.mp4", cache_dir=cache)
        self.assertNotIn("Rispetto alla run precedente", pagina)


class TestCssSenzaZavorre(unittest.TestCase):
    """La CSS non deve accumulare classi che nessuno stato applica.

    Dopo tre restyling il foglio puo' portarsi dietro selettori del vecchio
    disegno (`.timeline`, `.asse` col flex, il bordo dell'hero). Questo test
    renderizza gli ESTREMI della pagina (ricca, vuota, solo frame, interrotta,
    dry-run) e pretende che ogni classe definita compaia in almeno uno.
    """

    RICCO: ClassVar[dict[str, object]] = {
        "segments": [
            {"slide": 1, "start": 0.0, "end": 60.0, "verdict": "disallineata"},
            {"slide": 2, "start": 60.0, "end": 120.0, "verdict": "incerto"},
        ],
        "anchors": {
            "transitions": 1,
            "anchored": 0,
            "unanchored_slides": [2],
            "mentions_off": [{"slide": 2, "mention": 61.0, "declared": 75.0}],
        },
        "tempi": {"ocr": 8, "trascrizione": 207, "sincronizzazione": 3},
        "correzioni_nomi": ["a -> b"],
        "frame_check": {"checked": 2, "coherent": 1, "mismatches": [{"slide": 2}]},
        "versione": "v1",
        "sorgenti": {"pdf": "p.pdf", "audio": "a.m4a"},
        "pagine_mai_discusse": [{"slide": 2, "somiglianza": 0.12, "titolo": "Titolo due"}],
        "starved_slides": {
            "slides": [2],
            "natural_seconds": {"2": 1.5},
            "floor_seconds": 8.0,
        },
    }
    VUOTO: ClassVar[dict[str, object]] = {
        "segments": [],
        "anchors": {"transitions": 0, "anchored": 0, "unanchored_slides": []},
    }
    SOLO_FRAME: ClassVar[dict[str, object]] = {
        "segments": [{"slide": 1, "start": 0.0, "end": 10.0}],
        "anchors": {"transitions": 0, "anchored": 0, "unanchored_slides": []},
        "frame_check": {"checked": 1, "coherent": 1, "mismatches": []},
    }
    INTERROTTO: ClassVar[dict[str, object]] = {
        "segments": [],
        "motivo_interruzione": "trascrizione_troncata",
    }

    def test_nessuna_classe_css_morta(self) -> None:
        pagine = [
            # La prima pagina ha anche le anteprime delle slide: e' il caso che
            # usa la classe `anteprima` (colonna miniature nella tabella).
            riepilogo_html(
                self.RICCO,
                "video.mp4",
                anteprime={1: "data:image/jpeg;base64,AAAA"},
            ),
            riepilogo_html(self.VUOTO, "video.mp4", dry_run=True, video_presente=False),
            riepilogo_html(self.VUOTO, "video.mp4", video_presente=False),
            riepilogo_html(self.SOLO_FRAME, "video.mp4"),
            riepilogo_html(self.INTERROTTO, "video.mp4"),
        ]
        usate: set[str] = set()
        for pagina in pagine:
            corpo = pagina.split("</style>", 1)[1]
            for gruppo in re.findall(r'class="([^"]+)"', corpo):
                usate.update(gruppo.split())
        definite = set(re.findall(r"\.([a-z][a-z0-9-]+)", riepilogo._CSS_RIEPILOGO))
        self.assertEqual(
            sorted(definite - usate),
            [],
            "classi CSS che nessuno stato applica: si tolgono (o si aggiunge il "
            "caso che le usa a questo test)",
        )


class TestSchermoStretto(unittest.TestCase):
    """Su 240px la pagina non deve scorrere di lato.

    Visto nel browser: i quattro pulsanti del tema (269px) allargavano la
    pagina di 48px. Ora vanno a capo dentro la barra.
    """

    def test_i_pulsanti_del_tema_vanno_a_capo(self) -> None:
        pagina = riepilogo.riepilogo_html(_report(), "video_finale.mp4")
        self.assertIn(".tema { flex-wrap: wrap; border-radius: 16px; }", pagina)


class TestSuggerimentiEPagine(unittest.TestCase):
    """Ogni dubbio dice cosa fare; le pagine poco parlate o mai discusse si vedono."""

    def _pagina(self, **extra: object) -> str:
        return riepilogo_html(_report(**extra), "video_finale.mp4")

    def test_confine_sospetto_suggerisce_review(self) -> None:
        pagina = self._pagina(
            anchors={
                "transitions": 1,
                "anchored": 1,
                "unanchored_slides": [],
                "mentions_off": [{"slide": 2, "mention": 60.0, "declared": 75.0}],
            }
        )
        self.assertIn("python src/main.py --review", pagina)
        self.assertIn('class="suggerimento"', pagina)

    def test_pagina_mai_discussa_con_titolo_e_skip_slides(self) -> None:
        pagina = self._pagina(
            pagine_mai_discusse=[
                {"slide": 7, "somiglianza": 0.14, "titolo": "Socrate"}
            ]
        )
        self.assertIn(
            "La pagina 7 («Socrate») non viene mai discussa dal parlato", pagina
        )
        self.assertIn("somiglianza 0.14", pagina)
        self.assertIn(
            "<code>python src/main.py --skip-slides 7</code> la toglie dal video",
            pagina,
        )

    def test_pagina_mai_discussa_senza_titolo(self) -> None:
        pagina = self._pagina(
            pagine_mai_discusse=[{"slide": 3, "somiglianza": 0.1, "titolo": ""}]
        )
        self.assertIn("La pagina 3 non viene mai discussa dal parlato", pagina)
        self.assertNotIn("La pagina 3 (", pagina)

    def test_pagina_con_poco_parlato(self) -> None:
        pagina = self._pagina(
            starved_slides={
                "slides": [2],
                "natural_seconds": {"2": 1.5},
                "floor_seconds": 8.0,
            }
        )
        self.assertIn("Il podcast parla poco della pagina 2", pagina)
        self.assertIn("1s di parlato prima del minimo di 8s", pagina)
        self.assertIn("PROMPT_PRESENTAZIONE (PREDEFINITO).md", pagina)

    def test_le_pagine_non_sono_confini_nel_verdetto(self) -> None:
        pagina = self._pagina(
            pagine_mai_discusse=[
                {"slide": 7, "somiglianza": 0.14, "titolo": "Socrate"}
            ]
        )
        self.assertIn("Una cosa da controllare a mano.", pagina)
        self.assertNotIn("Un confine da controllare a mano.", pagina)

    def test_un_solo_titolo_di_primo_livello(self) -> None:
        # La copertina di stampa ripeteva il titolo della testata in un secondo
        # <h1>: la pagina ha un titolo di primo livello solo.
        pagina = self._pagina()
        self.assertEqual(pagina.count("<h1"), 1)

    def test_la_tabella_delle_slide_ha_un_nome_accessibile(self) -> None:
        # Senza nome i lettori di schermo annunciano solo "tabella": non si
        # capisce a cosa serve mentre si scorre.
        pagina = self._pagina()
        self.assertIn('<table aria-label="Elenco delle slide">', pagina)

    def test_titolo_della_pagina_e_escapato(self) -> None:
        pagina = self._pagina(
            pagine_mai_discusse=[
                {"slide": 4, "somiglianza": 0.1, "titolo": "<script>x</script>"}
            ]
        )
        self.assertNotIn("<script>", pagina)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", pagina)

    def test_dati_sporchi_delle_pagine_non_esplodono(self) -> None:
        pagina = self._pagina(
            pagine_mai_discusse=["x", {"slide": "a"}, {"slide": 0}, None],
            starved_slides={
                "slides": [2],
                "natural_seconds": "rotto",
                "floor_seconds": "x",
            },
        )
        self.assertIn("parla poco della pagina 2", pagina)
        self.assertNotIn("--skip-slides 0", pagina)
        sbagliati = self._pagina(pagine_mai_discusse=5, starved_slides=[1, 2])
        self.assertIn("Pagine", sbagliati)


class TestRigenera(unittest.TestCase):
    """`--solo-riepilogo`: la pagina dal report, senza pipeline."""

    def test_riscrive_dal_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(
                json.dumps(_report()), encoding="utf-8"
            )
            video = base / "video_finale.mp4"
            video.write_bytes(b"x")
            self.assertEqual(rigenera(base, video), 0)
            self.assertTrue((base / "riepilogo.html").exists())

    def test_senza_report_esce_con_uno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertEqual(rigenera(base, base / "video_finale.mp4"), 1)

class TestSoloRiepilogoDaRigaDiComando(unittest.TestCase):
    """`--solo-riepilogo` passa dal vero main, non solo da `rigenera`. """

    def _esegui(self, base: Path) -> int:
        import main as m

        vecchia = m.CACHE_DIR
        m.CACHE_DIR = base
        try:
            with self.assertRaises(SystemExit) as ctx:
                m.main(["--solo-riepilogo", "--output", str(base / "video_finale.mp4")])
        finally:
            m.CACHE_DIR = vecchia
        codice = ctx.exception.code
        assert codice is not None
        return int(codice)

    def test_scrive_il_file_ed_esce_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            (base / "video_finale.mp4").write_bytes(b"x")
            self.assertEqual(self._esegui(base), 0)
            self.assertTrue((base / "riepilogo.html").exists())

    def test_senza_report_esce_uno(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._esegui(Path(tmp)), 1)

    def test_con_apri_report_apre_la_pagina(self) -> None:
        """Il caso d'uso "rigenera e mostrami": rigenera scrive, main apre."""
        import main

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sync_report.json").write_text(json.dumps(_report()), encoding="utf-8")
            (base / "video_finale.mp4").write_bytes(b"x")
            vecchia = main.CACHE_DIR
            main.CACHE_DIR = base
            try:
                with (
                    patch("main.webbrowser.open") as apri,
                    self.assertRaises(SystemExit),
                ):
                    main.main(
                        [
                            "--solo-riepilogo",
                            "--apri-report",
                            "--output",
                            str(base / "video_finale.mp4"),
                        ]
                    )
            finally:
                main.CACHE_DIR = vecchia
        apri.assert_called_once()


class TestEncoderNelRiepilogo(unittest.TestCase):
    """La riga Hardware deve dire la verità sull'encoder usato per il video."""

    def _hardware(self, encoder: str | None) -> str:
        with self.assertLogs("slide2video", level="INFO") as logs:
            print_timing(
                1.0, 2.0, 3.0, 0.0, 0.0, 5.0, 11.0,
                history_fn=lambda *_a, **_k: None,
                video_encoder=encoder,
            )
        # assertLogs restituisce righe GIÀ formattate (str), non LogRecord.
        return "\n".join(str(r) for r in logs.output)

    def test_encoder_gpu_dichiarato(self) -> None:
        self.assertIn("video h264_nvenc (GPU)", self._hardware("h264_nvenc"))

    def test_encoder_cpu_dichiarato(self) -> None:
        self.assertIn("video libx264 (CPU)", self._hardware("libx264"))

    def test_auto_non_e_gpu(self) -> None:
        # Con --no-auto-setup restava "auto": il vecchio confronto
        # `!= "libx264"` stampava "video auto (GPU)" senza alcuna prova.
        out = self._hardware("auto")
        self.assertIn("video auto (non verificato)", out)
        self.assertNotIn("(GPU)", out)

    def test_encoder_sconosciuto_non_e_gpu(self) -> None:
        out = self._hardware("boh")
        self.assertIn("(non verificato)", out)
        self.assertNotIn("(GPU)", out)


class TestCacheIncompletaNelRiepilogo(unittest.TestCase):
    """La riga Cache del riepilogo tempi segnala i download incompleti.

    Stanno dentro le cartelle modello tenute dalla pulizia: senza la nota il
    totale non spiega perche' --clean-cache liberi spazio senza toccare i modelli.
    """

    def test_mostra_i_download_incompleti(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "huggingface" / "blobs").mkdir(parents=True)
            (cache / "huggingface" / "blobs" / "pesi.bin").write_bytes(b"x" * 4096)
            (cache / "huggingface" / "blobs" / "pesi.bin.incomplete").write_bytes(b"x" * 2048)
            with self.assertLogs("slide2video", level="INFO") as logs:
                print_timing(
                    1.0, 2.0, 3.0, 0.0, 0.0, 5.0, 11.0,
                    history_fn=lambda *_a, **_k: None,
                    cache_dir=cache,
                )
            testo = "\n".join(str(r) for r in logs.output)
            self.assertIn("Cache:", testo)
            self.assertIn("download incompleti 2.0 KB", testo)

    def test_senza_incompleti_nessuna_nota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            (cache / "embedding_model").mkdir()
            (cache / "embedding_model" / "modello.onnx").write_bytes(b"x" * 1024)
            with self.assertLogs("slide2video", level="INFO") as logs:
                print_timing(
                    1.0, 2.0, 3.0, 0.0, 0.0, 5.0, 11.0,
                    history_fn=lambda *_a, **_k: None,
                    cache_dir=cache,
                )
            testo = "\n".join(str(r) for r in logs.output)
            self.assertIn("Cache:", testo)
            self.assertNotIn("download incompleti", testo)

    def test_una_sola_scansione_della_cache(self) -> None:
        """Peso e incompleti arrivano da una passata sola, non due."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "cache_maintenance._peso_parziali_sotto",
                side_effect=AssertionError("seconda scansione"),
            ),
        ):
            cache = Path(tmp)
            (cache / "embedding_model").mkdir()
            (cache / "embedding_model" / "pesi.onnx").write_bytes(b"x" * 1024)
            with self.assertLogs("slide2video", level="INFO") as logs:
                print_timing(
                    1.0, 2.0, 3.0, 0.0, 0.0, 5.0, 11.0,
                    history_fn=lambda *_a, **_k: None,
                    cache_dir=cache,
                )
            self.assertIn("Cache:", "\n".join(str(r) for r in logs.output))

    def test_cache_assente_nessuna_riga(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertLogs("slide2video", level="INFO") as logs:
                print_timing(
                    1.0, 2.0, 3.0, 0.0, 0.0, 5.0, 11.0,
                    history_fn=lambda *_a, **_k: None,
                    cache_dir=Path(tmp) / "manca",
                )
            self.assertNotIn("Cache:", "\n".join(str(r) for r in logs.output))


class TestAutoEncoderSenzaAutoSetup(unittest.TestCase):
    """`--no-auto-setup` non deve lasciare `encoder="auto"` a video.py."""

    def test_auto_viene_risolto_dall_hardware(self) -> None:
        import main

        args = SimpleNamespace(video_encoder="auto")
        with (
            patch("pipeline_prefetch.detect_gpus", return_value=["NVIDIA GeForce RTX 3060"]),
            patch("pipeline_prefetch.ffmpeg_encoders", return_value=frozenset({"h264_nvenc"})),
            patch.dict("os.environ", {"VIDEO_ENCODER": ""}),
            self.assertLogs("slide2video", level="INFO"),
        ):
            risolto = main._risolvi_encoder_video(args)
        self.assertEqual(risolto, "h264_nvenc")
        self.assertEqual(args.video_encoder, "h264_nvenc")

    def test_senza_gpu_resta_libx264(self) -> None:
        import main

        args = SimpleNamespace(video_encoder="auto")
        with (
            patch("pipeline_prefetch.detect_gpus", return_value=[]),
            patch("pipeline_prefetch.ffmpeg_encoders", return_value=frozenset({"h264_nvenc"})),
            patch.dict("os.environ", {"VIDEO_ENCODER": ""}),
            self.assertLogs("slide2video", level="INFO"),
        ):
            risolto = main._risolvi_encoder_video(args)
        self.assertEqual(risolto, "libx264")

    def test_scelta_esplicita_non_viene_toccata(self) -> None:
        import main

        args = SimpleNamespace(video_encoder="h264_qsv")
        self.assertEqual(main._risolvi_encoder_video(args), "h264_qsv")
        self.assertEqual(args.video_encoder, "h264_qsv")


class TestDecisioniDellaRun(unittest.TestCase):
    """La sezione «Decisioni della run»: scelte leggibili dal solo report.

    Deve comparire solo se c'e' qualcosa da dire, non inventare voci e restare
    coerente fra pagina HTML e riepilogo.json.
    """

    @staticmethod
    def _decisioni(report: dict[str, object]) -> list[str]:
        dati = riepilogo.riepilogo_json(report)
        return cast("list[str]", dati.get("decisioni") or [])

    def test_tutte_transizioni_ancorate(self) -> None:
        report = _report(anchors={
            "transitions": 2, "anchored": 2, "unanchored_slides": []
        })
        decisioni = self._decisioni(report)
        self.assertTrue(decisioni)
        self.assertIn("Tutte le 2 transizioni sono fissate", decisioni[0])
        self.assertIn("nessun confine è stimato", decisioni[0])

    def test_ancore_parziali_dicono_quante_sono_stimate(self) -> None:
        report = _report(anchors={
            "transitions": 3, "anchored": 1, "unanchored_slides": [2, 3]
        })
        decisioni = self._decisioni(report)
        self.assertIn("1 transizioni su 3 sono fissate dagli annunci", decisioni[0])
        self.assertIn("le altre 2 sono stimate", decisioni[0])

    def test_nessuna_ancora(self) -> None:
        report = _report(anchors={
            "transitions": 2, "anchored": 0, "unanchored_slides": [2, 3]
        })
        decisioni = self._decisioni(report)
        self.assertIn("Nessun annuncio", decisioni[0])
        self.assertIn("motore embedding locale", decisioni[0])

    def test_segnale_debole_e_flusso_assunto(self) -> None:
        report = _report(
            engine="embedding_weak_signal",
            flow={"chosen": "sequenziale", "assumed": True},
            anchors={"transitions": 2, "anchored": 0, "unanchored_slides": [2, 3]},
        )
        decisioni = self._decisioni(report)
        self.assertTrue(any("segnale debole" in d for d in decisioni))
        self.assertTrue(
            any("Flusso di sincronizzazione assunto (sequenziale)" in d for d in decisioni)
        )

    def test_flusso_non_assunto_non_compara(self) -> None:
        report = _report(
            flow={"chosen": "ordinato", "assumed": False},
            anchors={"transitions": 1, "anchored": 1, "unanchored_slides": []},
        )
        decisioni = self._decisioni(report)
        self.assertFalse(any("Flusso" in d for d in decisioni))

    def test_beam_accurato_da_cache_con_zone_recuperate(self) -> None:
        report = _report(
            beam={
                "chosen": "accurate",
                "accurate_from_cache": True,
                "recovered_slides": [3, 5],
                "zones_after_accurate": "non rifatte: la decodifica accurata copre l'audio intero",
            },
            trascrizione={"origine": "rifatta"},
        )
        decisioni = self._decisioni(report)
        self.assertTrue(
            any("decodifica accurata (beam alto), ripresa dalla cache" in d for d in decisioni)
        )
        self.assertTrue(any("Zone cieche recuperate" in d and "3, 5" in d for d in decisioni))
        self.assertTrue(any("Zone cieche non rifatte" in d for d in decisioni))
        self.assertFalse(any("Trascrizione rifatta" in d for d in decisioni))

    def test_beam_greedy_dopo_confronto(self) -> None:
        report = _report(beam={"chosen": "greedy"})
        decisioni = self._decisioni(report)
        self.assertTrue(any("decodifica veloce (greedy)" in d for d in decisioni))

    def test_trascrizione_da_cache_e_override(self) -> None:
        con_zone = _report(trascrizione={"origine": "cache_zone"})
        da_cache = _report(trascrizione={"origine": "cache"})
        rifatta = _report(trascrizione={"origine": "rifatta"})
        self.assertTrue(any("zone ricucite" in d for d in self._decisioni(con_zone)))
        self.assertTrue(any("ripresa dalla cache: nessuna decodifica" in d for d in self._decisioni(da_cache)))
        self.assertTrue(any("rifatta in questa run" in d for d in self._decisioni(rifatta)))
        override = _report(
            fix_slide={"file": "override.json", "slides": [2, 4], "total": 2},
            timeline_override={"file": "override.json", "moved": [{"slide": 2}], "over_anchors": []},
        )
        decisioni = self._decisioni(override)
        self.assertTrue(any("--fix-slide applicate: slide 2, 4" in d for d in decisioni))
        self.assertTrue(any("Timeline override applicato: 1 confini spostati a mano" in d for d in decisioni))

    def test_pagina_ha_sezione_e_nav(self) -> None:
        report = _report(
            trascrizione={"origine": "cache"},
            anchors={"transitions": 1, "anchored": 1, "unanchored_slides": []},
        )
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertIn('id="decisioni"', pagina)
        self.assertIn("Decisioni della run", pagina)
        self.assertIn('<a href="#decisioni">Decisioni</a>', pagina)
        self.assertIn("Trascrizione ripresa dalla cache: nessuna decodifica.", pagina)

    def test_report_vecchio_senza_note_non_ha_sezione(self) -> None:
        report = _report(anchors={})
        report.pop("notes", None)
        pagina = riepilogo_html(report, "video_finale.mp4")
        self.assertNotIn('id="decisioni"', pagina)
        self.assertEqual(self._decisioni(report), [])


if __name__ == "__main__":
    unittest.main()
