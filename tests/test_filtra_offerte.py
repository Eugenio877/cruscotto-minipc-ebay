#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mini test unitario del doppio filtro programmatico (filtra_offerte) e dello storico prezzi."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aggiorna_minipc as motore  # noqa: E402

URL_BASE = "https://www.ebay.it/itm/123456789012"


def offerta(**sovrascritture):
    """Offerta valida di riferimento: Lenovo M720q i5-8500T 16 GB, 150 + 10 EUR."""
    base = {
        "modello_canonico": "Lenovo ThinkCentre M720q Tiny",
        "titolo_inserzione": "Lenovo ThinkCentre M720q Tiny i5-8500T 16GB 256GB NVMe",
        "cpu": "Intel Core i5-8500T",
        "ram_gb": 16,
        "storage": "256 GB NVMe",
        "prezzo_oggetto": 150,
        "prezzo_spedizione": 10,
        "tipo_vendita": "compralo_subito",
        "condizione": "Ricondizionato",
        "alimentatore_incluso": True,
        "caddy_sata_presente": None,
        "paese_spedizione": "IT",
        "extra_ue": False,
        "inserzione_attiva": True,
        "funzionante": True,
        "venditore_professionale": True,
        "allarme_vincoli": None,
        "citazione_verifica": "Lenovo ThinkCentre M720q Tiny i5-8500T 16GB 256GB NVMe 150 EUR",
        "url_fonte": URL_BASE,
    }
    base.update(sovrascritture)
    return base


def motivi(scarti):
    return [s["motivo"] for s in scarti]


class TestFiltraOfferte(unittest.TestCase):
    def test_offerta_valida_accettata(self):
        valide, scarti = motore.filtra_offerte([offerta()], url_ammessi=[URL_BASE])
        self.assertEqual(scarti, [])
        self.assertEqual(len(valide), 1)
        accettata = valide[0]
        self.assertEqual(accettata["prezzo_totale"], 160.0)
        self.assertEqual(accettata["chiave_univoca"], "123456789012")
        self.assertTrue(accettata["affarone"])  # 160 <= 175 (soglia M720q)

    def test_scarta_i3(self):
        valide, scarti = motore.filtra_offerte(
            [offerta(cpu="Intel Core i3-8100T", titolo_inserzione="Lenovo M720q Tiny i3-8100T 16GB")],
            url_ammessi=[URL_BASE],
        )
        self.assertEqual(valide, [])
        self.assertIn("cpu_non_conforme", motivi(scarti))

    def test_scarta_i5_settima_generazione(self):
        valide, scarti = motore.filtra_offerte(
            [offerta(cpu="Intel Core i5-7500T")], url_ammessi=[URL_BASE]
        )
        self.assertEqual(valide, [])
        self.assertIn("cpu_non_conforme", motivi(scarti))

    def test_cpu_senza_generazione_scartata(self):
        casi = [
            "Intel Core i5",
            "Intel Core i5 (generazione non indicata esplicitamente)",
            "Intel Core i5 16GB 256GB",
        ]
        for cpu in casi:
            valide, scarti = motore.filtra_offerte([offerta(cpu=cpu)], url_ammessi=[URL_BASE])
            self.assertEqual(valide, [], cpu)
            self.assertIn("cpu_non_conforme", motivi(scarti))

    def test_cpu_generazione_esplicita_accettata(self):
        casi = [
            "Intel Core i5-8500T",
            "Intel Core i5 9500T",
            "Intel Core i5-10500T",
            "Intel Core i5 8th Gen",
            "Intel Core i5, 9\u00aa generazione",
            "Intel Core i5 10th generation",
            "Intel Core i5 gen 8",
        ]
        for cpu in casi:
            valide, scarti = motore.filtra_offerte([offerta(cpu=cpu)], url_ammessi=[URL_BASE])
            self.assertEqual(len(valide), 1, f"{cpu} -> {motivi(scarti)}")
            self.assertEqual(scarti, [], cpu)

    def test_scarta_ram_8gb(self):
        valide, scarti = motore.filtra_offerte(
            [offerta(ram_gb=8)], url_ammessi=[URL_BASE]
        )
        self.assertEqual(valide, [])
        self.assertIn("ram_insufficiente", motivi(scarti))

    def test_scarta_barebone_e_defekt(self):
        casi = [
            offerta(titolo_inserzione="Lenovo M720q Tiny barebone solo case"),
            offerta(titolo_inserzione="Lenovo M720q Tiny defekt Ersatzteil"),
        ]
        for caso in casi:
            valide, scarti = motore.filtra_offerte([caso], url_ammessi=[URL_BASE])
            self.assertEqual(valide, [], caso["titolo_inserzione"])
            self.assertIn("token_vietato", motivi(scarti))

    def test_scarta_extra_ue(self):
        valide, scarti = motore.filtra_offerte(
            [offerta(paese_spedizione="UK", extra_ue=True)], url_ammessi=[URL_BASE]
        )
        self.assertEqual(valide, [])
        self.assertIn("extra_ue", motivi(scarti))

    def test_scarta_oltre_350_euro(self):
        casi = [
            offerta(prezzo_oggetto=400, prezzo_spedizione=0),
            offerta(prezzo_oggetto=340, prezzo_spedizione=30),
        ]
        for caso in casi:
            valide, scarti = motore.filtra_offerte([caso], url_ammessi=[URL_BASE])
            self.assertEqual(valide, [])
            self.assertTrue(
                any(
                    m in ("prezzo_oggetto_fuori_range", "prezzo_totale_oltre_350")
                    for m in motivi(scarti)
                )
            )

    def test_scarta_url_non_verificato(self):
        valide, scarti = motore.filtra_offerte(
            [offerta(url_fonte="https://www.ebay.it/itm/999999999999")],
            url_ammessi=[URL_BASE],
        )
        self.assertEqual(valide, [])
        self.assertIn("url_non_verificato", motivi(scarti))

    def test_scarta_modello_non_ammesso(self):
        valide, scarti = motore.filtra_offerte(
            [offerta(modello_canonico="Lenovo ThinkCentre M710q Tiny")], url_ammessi=[URL_BASE]
        )
        self.assertEqual(valide, [])
        self.assertIn("modello_non_ammesso", motivi(scarti))

    def test_lenovo_deve_essere_tiny(self):
        # M720q con "Tiny" nel titolo -> accettato (gia' coperto dal test base)
        valide, _ = motore.filtra_offerte([offerta()], url_ammessi=[URL_BASE])
        self.assertEqual(len(valide), 1)

        # Lenovo senza "Tiny" e senza codice modello -> scartato
        senza_tiny = offerta(
            titolo_inserzione="Lenovo ThinkCentre i5-8500T 16GB 256GB mini desktop",
            citazione_verifica="Lenovo ThinkCentre i5-8500T 16GB 256GB 150 EUR",
        )
        valide, scarti = motore.filtra_offerte([senza_tiny], url_ammessi=[URL_BASE])
        self.assertEqual(valide, [])
        self.assertIn("lenovo_non_tiny", motivi(scarti))

        # Variante M720s (stessa famiglia ma non Tiny) -> scartata
        variante_sff = offerta(
            titolo_inserzione="Lenovo ThinkCentre M720s i5-8500T 16GB 256GB",
            citazione_verifica="Lenovo ThinkCentre M720s i5-8500T 16GB 150 EUR",
        )
        valide, scarti = motore.filtra_offerte([variante_sff], url_ammessi=[URL_BASE])
        self.assertEqual(valide, [])
        self.assertIn("lenovo_non_tiny", motivi(scarti))

        # Titolo con "Tiny" ma anche una variante non Tiny -> scartato
        misto = offerta(
            titolo_inserzione="Lenovo ThinkCentre M720q Tiny (simile a M720s) i5-8500T 16GB",
        )
        valide, scarti = motore.filtra_offerte([misto], url_ammessi=[URL_BASE])
        self.assertEqual(valide, [])
        self.assertIn("lenovo_non_tiny", motivi(scarti))

    def test_lenovo_m90q_tiny_accettato(self):
        m90q = offerta(
            modello_canonico="Lenovo ThinkCentre M90q Tiny",
            titolo_inserzione="Lenovo ThinkCentre M90q Tiny i5-10500T 16GB 512GB NVMe",
            cpu="Intel Core i5-10500T",
            prezzo_oggetto=220,
            prezzo_spedizione=0,
            citazione_verifica="Lenovo ThinkCentre M90q Tiny i5-10500T 16GB 512GB 220 EUR",
        )
        valide, scarti = motore.filtra_offerte([m90q], url_ammessi=[URL_BASE])
        self.assertEqual(scarti, [])
        self.assertEqual(len(valide), 1)
        self.assertTrue(valide[0]["affarone"])  # 220 <= 230 (soglia M90q)

    def test_non_lenovo_non_richiede_tiny(self):
        dell = offerta(
            modello_canonico="Dell OptiPlex 5070 Micro",
            titolo_inserzione="Dell OptiPlex 5070 Micro i5-9500T 16GB 256GB",
            cpu="Intel Core i5-9500T",
            prezzo_oggetto=155,
            prezzo_spedizione=0,
            citazione_verifica="Dell OptiPlex 5070 Micro i5-9500T 16GB 155 EUR",
        )
        valide, scarti = motore.filtra_offerte([dell], url_ammessi=[URL_BASE])
        self.assertEqual(scarti, [])
        self.assertEqual(len(valide), 1)
        self.assertTrue(valide[0]["affarone"])  # 155 <= 160 (soglia OptiPlex 5070)

    def test_dedup_per_id_inserzione(self):
        doppione = offerta(
            prezzo_oggetto=170,
            url_fonte="https://www.ebay.it/itm/123456789012?hash=abc",
        )
        valide, scarti = motore.filtra_offerte([offerta(), doppione], url_ammessi=[URL_BASE])
        self.assertEqual(len(valide), 1)
        self.assertEqual(valide[0]["prezzo_totale"], 160.0)
        self.assertIn("duplicato", motivi(scarti))


class TestStoricoPrezzi(unittest.TestCase):
    def test_nuova_resta_nuova_nello_stesso_giorno(self):
        storico = {}
        offerte = [offerta()]
        motore.aggiorna_stato_storico(offerte, storico, "2026-12-20")
        self.assertEqual(offerte[0]["stato_storico"], "nuova")
        # secondo run nello stesso giorno (es. --dry-run)
        offerte2 = [offerta()]
        motore.aggiorna_stato_storico(offerte2, storico, "2026-12-20")
        self.assertEqual(offerte2[0]["stato_storico"], "nuova")
        self.assertEqual(len(storico["123456789012"]["snapshots"]), 1)

    def test_ribasso_giorno_successivo(self):
        storico = {}
        motore.aggiorna_stato_storico([offerta()], storico, "2026-12-20")
        offerte2 = [offerta(prezzo_oggetto=140)]
        motore.aggiorna_stato_storico(offerte2, storico, "2026-12-21")
        self.assertEqual(offerte2[0]["stato_storico"], "prezzo_sceso")
        self.assertEqual(offerte2[0]["delta_prezzo"], -10.0)
        self.assertEqual(offerte2[0]["minimo_storico"], 150.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
