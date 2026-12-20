#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cruscotto Anti-Spennamento Mini PC eBay
=======================================
Motore giornaliero che:
  1. cerca su eBay IT / DE (Tavily API) le inserzioni dei 5 modelli di Mini PC aziendali
     con CPU Intel Core i5 (8a/9a/10a gen, iGPU UHD 630) e almeno 16 GB di RAM;
  2. estrae i dati strutturati con DeepSeek (JSON mode);
  3. applica un doppio filtro programmatico (hardware + trappole eBay);
  4. aggiorna lo storico prezzi (docs/storico.json) e le offerte (docs/offerte.json);
  5. invia una email riepilogativa con Resend solo quando serve (anti-spam).

Flag CLI:
  --dry-run      esegue tutto e salva preview_email.html senza inviare email
  --test-email   invia una email di prova Resend
  --no-email     aggiorna solo i JSON (nessuna email)
  --force-email  invia l'email anche senza novità/ribassi

Uso:
  python aggiorna_minipc.py
  python aggiorna_minipc.py --dry-run
  python aggiorna_minipc.py --test-email
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - python-dotenv è in requirements.txt

    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:  # type: ignore[misc]
        return False


try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Percorsi e costanti di dominio
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent
DOCS_DIR = ROOT / "docs"
OFFERTE_PATH = DOCS_DIR / "offerte.json"
STORICO_PATH = DOCS_DIR / "storico.json"
PREVIEW_PATH = ROOT / "preview_email.html"

TAVILY_URL = "https://api.tavily.com/search"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
RESEND_URL = "https://api.resend.com/emails"

MODELLI_CANONICI: List[str] = [
    "Lenovo ThinkCentre M720q Tiny",
    "HP EliteDesk 800 G5 Mini",
    "Dell OptiPlex 5070 Micro",
    "HP ProDesk 600 G4 Mini",
    "Lenovo ThinkCentre M90q Tiny",
]

SOGLIE_AFFARONE: Dict[str, float] = {
    "HP ProDesk 600 G4 Mini": 140.0,
    "Dell OptiPlex 5070 Micro": 160.0,
    "HP EliteDesk 800 G5 Mini": 170.0,
    "Lenovo ThinkCentre M720q Tiny": 175.0,
    "Lenovo ThinkCentre M90q Tiny": 230.0,
}

QUERIES: List[str] = [
    'site:ebay.it/itm "M720q" i5 16GB',
    'site:ebay.de/itm "M720q" i5 16GB',
    'site:ebay.it/itm "800 G5" Mini i5 16GB',
    'site:ebay.de/itm "800 G5" Mini i5 16GB',
    'site:ebay.it/itm "OptiPlex 5070" Micro i5 16GB',
    'site:ebay.de/itm "OptiPlex 5070" Micro i5 16GB',
    'site:ebay.it/itm "600 G4" Mini i5 16GB',
    'site:ebay.de/itm "600 G4" Mini i5 16GB',
    'site:ebay.it/itm "M90q" i5 16GB',
    'site:ebay.de/itm "M90q" i5 16GB',
]

PAROLE_CHIAVE_ESTRATTO: List[str] = [
    "EUR", "€", "spedizione", "Versand", "i5", "16GB", "16 GB", "SSD", "NVMe",
    "alimentatore", "Netzteil", "ricondizionato", "generalüberholt", "difett",
    "defekt", "asta", "Gebote", "scaduta", "beendet", "BIOS",
]

TOKEN_VIETATI_SUBSTRING: List[str] = [
    "defekt", "difettos", "guast", "non funzionante", "parti di ricambio",
    "barebone", "senza cpu", "ohne cpu", "senza ram", "ohne ram",
    "bios lock", "bios password", "solo scheda", "solo alimentatore",
]

TOKEN_VIETATI_PAROLA: List[str] = ["sff", "tower", "mt"]

CPU_TOKEN_VIETATI: List[str] = [
    "i3", "i7", "celeron", "pentium", "ryzen", "amd", "i5-6", "i5-7", "i5 6", "i5 7",
]

# I due Lenovo ammessi esistono SOLO in formato Tiny: il testo deve provarlo
# (parola "Tiny" oppure il codice modello esatto) e non deve citare varianti SFF/Tower.
LENOVO_TINY_CODICI: Dict[str, str] = {
    "Lenovo ThinkCentre M720q Tiny": "m720q",
    "Lenovo ThinkCentre M90q Tiny": "m90q",
}

LENOVO_VARIANTI_NON_TINY: List[str] = [
    "m720s", "m720t", "m720x", "m710q", "m710s", "m710t", "m715q", "m700", "m900",
    "m910q", "m910s", "m910t", "m910x", "m920q", "m920s", "m920t", "m920x",
    "m90s", "m90t", "m70q", "m75q", "m625q", "m600",
]

PAESI_EXTRA_UE: set = {"UK", "GB", "US", "USA", "CN", "CH"}

PAESI_UE: set = {
    "IT", "DE", "FR", "ES", "NL", "BE", "AT", "PL", "PT", "IE", "LU", "DK", "SE",
    "FI", "CZ", "SK", "HU", "RO", "BG", "GR", "HR", "SI", "EE", "LV", "LT", "CY",
    "MT", "EU",
}

PREZZO_OGGETTO_MIN = 60.0
PREZZO_OGGETTO_MAX = 350.0
PREZZO_TOTALE_MAX = 350.0

BATCH_SIZE = 4
MAX_TENTATIVI_BATCH = 2
LIMITE_ESTRATTO = 4500

USER_AGENT = "CruscottoMiniPC/1.0 (+https://github.com/)"


# ---------------------------------------------------------------------------
# Logging e utility generiche
# ---------------------------------------------------------------------------


def log(messaggio: str) -> None:
    """Stampa un messaggio con timestamp leggibile (flush immediato per i log GitHub)."""
    adesso = datetime.now().strftime("%H:%M:%S")
    print(f"[{adesso}] {messaggio}", flush=True)


def adesso_italia() -> datetime:
    """Ritorna l'ora corrente in Europe/Rome (fallback: UTC+1)."""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("Europe/Rome"))
        except Exception:  # pragma: no cover
            pass
    return datetime.now(timezone.utc).astimezone()


def _to_float(valore: Any) -> Optional[float]:
    """Converte in float in modo tollerante ('150,50 €' -> 150.5). None se impossibile."""
    if valore is None or isinstance(valore, bool):
        return None
    if isinstance(valore, (int, float)):
        return float(valore)
    testo = str(valore).strip()
    if not testo:
        return None
    testo = testo.replace("€", "").replace("EUR", "").replace("eur", "").strip()
    testo = testo.replace(" ", "")
    if "," in testo and "." in testo:
        testo = testo.replace(".", "").replace(",", ".")
    elif "," in testo:
        testo = testo.replace(",", ".")
    testo = re.sub(r"[^0-9.\-]", "", testo)
    if testo in ("", "-", ".", "-."):
        return None
    try:
        return float(testo)
    except ValueError:
        return None


def _to_int(valore: Any) -> Optional[int]:
    """Converte in intero in modo tollerante ('16 GB' -> 16). None se impossibile."""
    if valore is None or isinstance(valore, bool):
        return None
    if isinstance(valore, int):
        return valore
    if isinstance(valore, float):
        return int(round(valore))
    testo = str(valore).strip().lower()
    if not testo:
        return None
    if "tb" in testo:
        numero = _to_float(re.sub(r"[^0-9.,]", "", testo))
        return int(round(numero * 1024)) if numero is not None else None
    numero = _to_float(testo)
    if numero is None:
        return None
    return int(round(numero))


def _to_bool_soft(valore: Any, default: Optional[bool] = None) -> Optional[bool]:
    """Converte in bool gestendo stringhe ('true'/'false'/'si'/'no')."""
    if valore is None:
        return default
    if isinstance(valore, bool):
        return valore
    testo = str(valore).strip().lower()
    if testo in ("true", "1", "si", "sì", "yes", "ja", "vero"):
        return True
    if testo in ("false", "0", "no", "nein", "falso"):
        return False
    return default
def _normalizza_url(url: str) -> str:
    """Normalizza un URL: toglie query/frammento e slash finale, host in minuscolo."""
    u = (url or "").strip()
    if not u:
        return ""
    u = u.split("#")[0].split("?")[0].rstrip("/")
    corrispondenza = re.match(r"^(https?://[^/]+)(.*)$", u, re.IGNORECASE)
    if corrispondenza:
        u = corrispondenza.group(1).lower() + corrispondenza.group(2)
    return u


def chiave_inserzione(url: str) -> str:
    """ID numerico dell'inserzione eBay (/itm/123456) oppure URL normalizzato."""
    corrispondenza = re.search(r"/itm/(\d+)", url or "")
    if corrispondenza:
        return corrispondenza.group(1)
    return _normalizza_url(url)


def scrivi_json_atomico(percorso: Path, dati: Any) -> None:
    """Scrive un JSON in modo atomico (file temporaneo + replace)."""
    percorso.parent.mkdir(parents=True, exist_ok=True)
    temporaneo = percorso.with_suffix(percorso.suffix + ".tmp")
    contenuto = json.dumps(dati, ensure_ascii=False, indent=2) + "\n"
    temporaneo.write_text(contenuto, encoding="utf-8")
    os.replace(temporaneo, percorso)


# ---------------------------------------------------------------------------
# CLI e preflight
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="aggiorna_minipc.py",
        description="Cruscotto Anti-Spennamento Mini PC eBay - aggiornamento giornaliero",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fa tutto e salva preview_email.html senza inviare email",
    )
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="invia una email di prova con Resend e termina",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="aggiorna solo i JSON, nessuna email",
    )
    parser.add_argument(
        "--force-email",
        action="store_true",
        help="invia l'email anche se non ci sono novità o ribassi",
    )
    return parser.parse_args(argv)


def _valore_placeholder(valore: str) -> bool:
    """True se il valore sembra ancora il segnaposto di .env.example."""
    testo = (valore or "").strip().lower()
    if not testo:
        return True
    if re.search(r"x{8,}", testo):
        return True
    if "example.com" in testo:
        return True
    if testo.startswith("tuo-") or testo.startswith("tua-"):
        return True
    return False


def preflight(args: argparse.Namespace) -> List[str]:
    """Ritorna la lista delle variabili d'ambiente obbligatorie mancanti o non compilate."""
    if args.test_email:
        obbligatorie = ["RESEND_API_KEY", "EMAIL_DESTINATARIO"]
    else:
        obbligatorie = ["DEEPSEEK_API_KEY", "TAVILY_API_KEY"]
        if not args.no_email:
            obbligatorie += ["RESEND_API_KEY", "EMAIL_DESTINATARIO"]
    return [nome for nome in obbligatorie if _valore_placeholder(os.getenv(nome) or "")]


# ---------------------------------------------------------------------------
# FASE B - Ricerca web su eBay IT / DE con Tavily
# ---------------------------------------------------------------------------


def estratto_pulito(titolo: str, testo: str, limite: int = LIMITE_ESTRATTO) -> str:
    """Estratto max `limite` caratteri: titolo + finestre attorno alle parole chiave."""
    titolo_pulito = re.sub(r"\s+", " ", (titolo or "")).strip()
    corpo_pulito = re.sub(r"\s+", " ", (testo or "")).strip()
    prefisso = f"TITOLO: {titolo_pulito}\n"
    spazio = max(200, limite - len(prefisso))

    if len(corpo_pulito) <= spazio:
        return (prefisso + corpo_pulito)[:limite]

    basso = corpo_pulito.lower()
    finestre: List[Tuple[int, int]] = []
    for parola in PAROLE_CHIAVE_ESTRATTO:
        parola_bassa = parola.lower()
        inizio = 0
        while len(finestre) < 600:
            posizione = basso.find(parola_bassa, inizio)
            if posizione < 0:
                break
            finestre.append(
                (
                    max(0, posizione - 150),
                    min(len(corpo_pulito), posizione + len(parola) + 170),
                )
            )
            inizio = posizione + len(parola_bassa)

    finestre.sort()
    unite: List[Tuple[int, int]] = []
    for da, a in finestre:
        if unite and da <= unite[-1][1] + 20:
            unite[-1] = (unite[-1][0], max(unite[-1][1], a))
        else:
            unite.append((da, a))

    pezzi: List[str] = []
    usato = 0
    for da, a in unite:
        frammento = corpo_pulito[da:a].strip()
        if not frammento:
            continue
        resto = spazio - usato
        if len(frammento) + 5 > resto:
            if resto > 80:
                pezzi.append(frammento[:resto])
            break
        pezzi.append(frammento)
        usato += len(frammento) + 5

    corpo = "\n...\n".join(pezzi) if pezzi else corpo_pulito[:spazio]
    return (prefisso + corpo)[:limite]


def tavily_cerca(query: str) -> List[Dict[str, Any]]:
    """Esegue una ricerca Tavily; su HTTP 400/422 riprova senza `time_range`."""
    api_key = (os.getenv("TAVILY_API_KEY") or "").strip()
    payload: Dict[str, Any] = {
        "api_key": api_key,
        "query": query,
        "search_depth": "basic",
        "max_results": 6,
        "include_raw_content": True,
        "time_range": "month",
    }
    for _tentativo in range(3):
        try:
            risposta = requests.post(
                TAVILY_URL,
                json=payload,
                headers={"User-Agent": USER_AGENT},
                timeout=60,
            )
        except requests.RequestException as errore:
            log(f"  ⚠️ errore di rete Tavily: {errore}")
            return []

        if risposta.status_code in (400, 422) and "time_range" in payload:
            log("  ↪️ Tavily rifiuta time_range: riprovo senza filtro temporale")
            payload.pop("time_range", None)
            continue
        if risposta.status_code in (429, 500, 502, 503, 504):
            log(f"  ⚠️ Tavily HTTP {risposta.status_code}: nuovo tentativo tra 3s")
            time.sleep(3)
            continue
        if risposta.status_code >= 400:
            log(f"  ⚠️ Tavily HTTP {risposta.status_code}: {risposta.text[:200]}")
            return []
        try:
            dati = risposta.json()
        except ValueError:
            log("  ⚠️ risposta Tavily non JSON")
            return []
        risultati = dati.get("results") if isinstance(dati, dict) else None
        risultati = risultati if isinstance(risultati, list) else []
        if not risultati and "time_range" in payload:
            # Tavily può rispondere 200 con 0 risultati se il filtro temporale è troppo stretto
            log("  ↪️ 0 risultati con time_range=month: riprovo senza filtro temporale")
            payload.pop("time_range", None)
            continue
        return risultati
    return []


def raccogli_documenti() -> List[Dict[str, Any]]:
    """Esegue le 10 query, deduplica per ID inserzione e prepara gli estratti puliti."""
    documenti: List[Dict[str, Any]] = []
    visti: set = set()

    for query in QUERIES:
        risultati = tavily_cerca(query)
        log(f"  🔎 {query} → {len(risultati)} risultati")
        for risultato in risultati:
            if not isinstance(risultato, dict):
                continue
            url = str(risultato.get("url") or "").strip()
            if not url or "/itm/" not in url.lower():
                # Solo inserzioni reali eBay, niente pagine di ricerca o categorie
                continue
            chiave = chiave_inserzione(url)
            if not chiave or chiave in visti:
                continue
            visti.add(chiave)
            titolo = str(risultato.get("title") or "").strip()
            contenuto = risultato.get("raw_content") or risultato.get("content") or ""
            documenti.append(
                {
                    "chiave": chiave,
                    "url": url,
                    "titolo": titolo,
                    "estratto": estratto_pulito(titolo, str(contenuto)),
                }
            )
    return documenti


# ---------------------------------------------------------------------------
# FASE C - Estrazione rigorosa anti-fregatura con DeepSeek
# ---------------------------------------------------------------------------

MODELLI_PROMPT = "\n".join(f'    - "{m}"' for m in MODELLI_CANONICI)

_SCHEMA_OFFERTA = """{
  "offerte": [
    {
      "modello_canonico": "uno esatto tra i 5 modelli ammessi",
      "titolo_inserzione": "string",
      "cpu": "string (modello esatto con generazione, es. Intel Core i5-8500T)",
      "ram_gb": 16,
      "storage": "string o null (es. 256 GB NVMe, Senza SSD)",
      "prezzo_oggetto": 0,
      "prezzo_spedizione": 0,
      "tipo_vendita": "compralo_subito | asta",
      "condizione": "Ricondizionato | Usato | Aperto mai usato | Nuovo",
      "alimentatore_incluso": true,
      "caddy_sata_presente": null,
      "paese_spedizione": "IT | DE | ...",
      "extra_ue": false,
      "inserzione_attiva": true,
      "funzionante": true,
      "venditore_professionale": true,
      "allarme_vincoli": "string breve o null (es. 'Senza alimentatore', 'Senza SSD', 'Solo asta', 'Tastiera/OS tedesco')",
      "citazione_verifica": "citazione letterale max 180 caratteri dal testo che prova CPU i5, RAM >= 16GB e prezzo",
      "url_fonte": "string"
    }
  ]
}"""

PROMPT_SISTEMA = """Sei un analista SEVERISSIMO di inserzioni eBay. Estrai dati SOLO da inserzioni eBay ATTIVE, reali, funzionanti e conformi ai requisiti. Meglio ZERO offerte che una offerta sbagliata: in caso di dubbio, SCARTA.

## 1. MODELLI AMMESSI (5 esatti, normalizzati ESATTAMENTE così, carattere per carattere)
§MODELLI§
Scarta QUALSIASI altro modello o variante (es. Lenovo M710q, M700, M910q, M715q, ThinkCentre Neo, HP EliteDesk 800 G4/G6, ProDesk 600 G3, ProDesk 400, Dell OptiPlex 5060, 3060, 3070, 7060, Precision, versioni SFF / Tower / MT / Mini Tower / Desktop). Non inventare mai il modello: se il testo non nomina chiaramente uno dei 5 modelli, scarta l'inserzione.
FORMA FATTORE LENOVO (OBBLIGATORIA - TINY): i due modelli Lenovo ammessi esistono solo nella versione TINY. Il testo dell'inserzione deve riportare la parola "Tiny" oppure il codice modello esatto ("M720q" per il M720q Tiny, "M90q" per il M90q Tiny). Scarta M720s, M720t, M90s, M90t, M710q, M715q, M910q, M910x, M920q, M920x, M700, M900, M70q, M75q e qualsiasi versione SFF / Tower / MT / Desktop. Se un Lenovo non riporta né "Tiny" né il codice esatto, SCARTA l'inserzione (modello_canonico = null).

## 2. REQUISITI HARDWARE TASSATIVI
- CPU: Intel Core i5 di 8a, 9a o 10a generazione (`i5-8xxxT`, `i5-9xxxT`, `i5-10xxxT`, tutti con iGPU Intel UHD 630). Scarta i3, i7, Celeron, Pentium, AMD Ryzen e qualsiasi i5 di 6a o 7a generazione (i5-6500T, i5-6600T, i5-7500T, i5-7600T...).
- GENERAZIONE ESPLICITA OBBLIGATORIA: nel campo `cpu` riporta il MODELLO ESATTO con la generazione (es. "Intel Core i5-8500T", "Intel Core i5-9500T", "Intel Core i5-10500T") oppure la dicitura esplicita di generazione ("8th gen", "9ª generazione", "10th generation"). Se l'inserzione dice solo "Intel Core i5" senza modello né generazione, SCARTA l'inserzione: non è verificabile che sia almeno l'8a generazione.
- RAM: almeno 16 GB (16 GB, 24 GB, 32 GB, 48 GB...). Scarta 8 GB, 4 GB, "senza RAM", "ohne RAM", barebone.
- Se CPU o RAM non sono deducibili con certezza dal testo dell'inserzione, SCARTA.

## 3. REGOLE ANTI-TRAPPOLA eBay
- Scarta inserzioni TERMINATE / SCADUTE / VENDUTE / ESAURITE: token tipici "beendet", "verkauft", "Artikel nicht mehr verfügbar", "non più disponibile", "inserzione scaduta", "ended", "sold out", "ausverkauft". In quel caso `inserzione_attiva` = false (e l'offerta verrà scartata).
- Scarta GUASTI / NON FUNZIONANTI / PER PARTI DI RICAMBIO / DIFETTOSI / "senza CPU" / "ohne CPU" / BIOS bloccato / "BIOS password" / "solo alimentatore" / "solo case" / "solo scheda madre" / "barebone" / "nur Netzteil" / "nur Gehäuse" / "nur Mainboard": in quei casi `funzionante` = false (e l'offerta verrà scartata).
- `paese_spedizione`: ricava il paese di spedizione (codice ISO a 2 lettere, es. "IT", "DE", "FR", "NL", "PL", "UK", "US", "CN", "CH"). Se il venditore scrive "aus Deutschland" / "spedizione dall'Italia" / "ships from UK", usa quel paese. Imposta `extra_ue`: true se il paese è Regno Unito, USA, Cina, Svizzera o comunque FUORI dall'Unione Europea; false se il paese è UE.
- `alimentatore_incluso`: true se l'inserzione include alimentatore/power supply/Netzteil/AC adapter; false se scrive "senza alimentatore", "ohne Netzteil", "no power supply", "PSU not included"; null se non è specificato.
- `caddy_sata_presente`: true se è incluso il caddy/vassoio 2.5" SATA o il cavo SATA; false se dichiara "senza caddy"/"kein Caddy"; null se non specificato.
- `tipo_vendita`: "compralo_subito" per Compralo Subito / Sofort-Kaufen / Bester Preis / proposta d'acquisto (accetta la proposta); "asta" per aste / Auktion / Gebote.
- `prezzo_oggetto`: prezzo in EURO dell'oggetto (solo numero). `prezzo_spedizione`: costo di spedizione in EURO (0 se spedizione gratuita; se non indicato usa 0).
- `condizione`: normalizza in "Ricondizionato" | "Usato" | "Aperto mai usato" | "Nuovo" (mappa: Refurbished/generalüberholt/ricondizionato → Ricondizionato; Gebraucht/used → Usato; "aperto mai usato" → Aperto mai usato).
- `venditore_professionale`: true se rivenditore/negozio/refurbisher professionale, false se privato evidente, null se incerto.
- `allarme_vincoli`: stringa breve con i vincoli rilevanti (es. "Senza alimentatore", "Senza SSD", "Solo asta", "Tastiera/OS tedesco"), altrimenti null.
- `citazione_verifica`: citazione LETTERALE (max 180 caratteri) dal testo fornito che provi CPU i5, RAM >= 16 GB e prezzo. Per i due Lenovo deve provare anche la forma fattore TINY (parola "Tiny" o codice M720q / M90q). Se non riesci a citare questi dati, SCARTA l'inserzione.
- `url_fonte`: ESATTAMENTE l'URL del documento fornito (copiato dall'elenco documenti). Non inventare URL e non modificare l'URL.
- `storage`: stringa (es. "256 GB NVMe", "512 GB NVMe + 1 TB SATA") oppure "Senza SSD" / null se assente.

## 4. REGOLE PREZZO
- Accetta solo offerte con `prezzo_oggetto` tra 60 e 350 EUR (prezzo totale oggetto + spedizione massimo 350 EUR).
- Le aste sono ammesse ma vanno marcate `tipo_vendita` = "asta".

## 5. OUTPUT
Rispondi SOLO con un oggetto JSON valido, senza testo aggiuntivo, senza markdown, con questa struttura esatta:
§SCHEMA§
Usa esattamente i nomi dei campi indicati. Per ogni documento fornisci al massimo una offerta. Se nessun documento contiene offerte valide, restituisci {"offerte": []}.""".replace(
    "§MODELLI§", MODELLI_PROMPT
).replace("§SCHEMA§", _SCHEMA_OFFERTA)

def _carica_json_tollerante(testo: str) -> Optional[Dict[str, Any]]:
    """Interpreta il JSON di risposta rimuovendo eventuali code markdown."""
    if not testo:
        return None
    pulito = testo.strip()
    if pulito.startswith("```"):
        pulito = re.sub(r"^```[a-zA-Z]*\s*", "", pulito)
        pulito = re.sub(r"\s*```$", "", pulito)
    try:
        dati = json.loads(pulito)
    except ValueError:
        inizio = pulito.find("{")
        fine = pulito.rfind("}")
        if inizio < 0 or fine <= inizio:
            return None
        try:
            dati = json.loads(pulito[inizio : fine + 1])
        except ValueError:
            return None
    return dati if isinstance(dati, dict) else None


def _componi_prompt_utente(batch: List[Dict[str, Any]]) -> str:
    parti = [
        f"Analizza i seguenti {len(batch)} documenti. Ogni documento è l'estratto di una "
        "possibile inserzione eBay (Italia o Germania). Applica TUTTE le regole del "
        "prompt di sistema e restituisci solo l'oggetto JSON richiesto.",
        "",
    ]
    for indice, documento in enumerate(batch, start=1):
        parti.append(f"--- DOCUMENTO {indice} ---")
        parti.append(f"URL: {documento.get('url', '')}")
        parti.append(str(documento.get("estratto") or ""))
        parti.append("")
    return "\n".join(parti)


def estrai_offerte_deepseek(documenti: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Estrae le offerte in batch da BATCH_SIZE documenti con DeepSeek (JSON mode)."""
    from openai import OpenAI

    api_key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    modello = (os.getenv("DEEPSEEK_MODEL") or "deepseek-flash").strip() or "deepseek-flash"
    client = OpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL)

    offerte: List[Dict[str, Any]] = []
    totale_batch = (len(documenti) + BATCH_SIZE - 1) // BATCH_SIZE

    for numero_batch, inizio in enumerate(range(0, len(documenti), BATCH_SIZE), start=1):
        batch = documenti[inizio : inizio + BATCH_SIZE]
        url_batch = [str(d.get("url") or "") for d in batch]
        prompt_utente = _componi_prompt_utente(batch)
        log(f"  🤖 DeepSeek batch {numero_batch}/{totale_batch} ({len(batch)} documenti)")

        dati: Optional[Dict[str, Any]] = None
        for tentativo in range(1, MAX_TENTATIVI_BATCH + 1):
            try:
                risposta = client.chat.completions.create(
                    model=modello,
                    messages=[
                        {"role": "system", "content": PROMPT_SISTEMA},
                        {"role": "user", "content": prompt_utente},
                    ],
                    temperature=0.0,
                    response_format={"type": "json_object"},
                    timeout=180,
                )
                contenuto = (risposta.choices[0].message.content or "") if risposta.choices else ""
                dati = _carica_json_tollerante(contenuto)
                if dati is not None:
                    break
                log(f"  ⚠️ risposta non interpretabile (tentativo {tentativo})")
            except Exception as errore:  # nessun crash: si logga e si prosegue
                log(f"  ⚠️ errore DeepSeek (tentativo {tentativo}): {errore}")
                time.sleep(2)

        if dati is None:
            log("  ⚠️ batch saltato: nessuna risposta valida")
            continue

        elenco = dati.get("offerte")
        if not isinstance(elenco, list):
            log("  ⚠️ batch senza campo 'offerte' valido")
            continue

        for voce in elenco:
            if not isinstance(voce, dict):
                continue
            voce["_url_batch"] = url_batch
            offerte.append(voce)

    return offerte


# ---------------------------------------------------------------------------
# FASE D - Doppio filtro programmatico (anti-allucinazione + anti-trappola)
# ---------------------------------------------------------------------------


def _contiene_token_vietato(testo: str) -> Optional[str]:
    """Ritorna il primo token vietato trovato nel testo (None se pulito)."""
    t = (testo or "").lower()
    for token in TOKEN_VIETATI_SUBSTRING:
        if token in t:
            return token
    for token in TOKEN_VIETATI_PAROLA:
        if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", t):
            return token
    return None


def _cpu_conforme(cpu: Any) -> Tuple[bool, str]:
    """
    Verifica che la CPU sia un Intel Core i5 di 8a/9a/10a generazione, con
    generazione ESPLICITA: modello i5-8xxx / i5-9xxx / i5-10xxx (anche con spazio)
    oppure dicitura "8th gen" / "9ª generazione" / "10th generation".
    Un generico "Intel Core i5" senza generazione viene scartato (non verificabile).
    """
    testo = str(cpu or "").strip().lower()
    if not testo:
        return False, "cpu mancante"
    if "i5" not in testo:
        return False, f"cpu senza i5: {testo[:48]}"
    for token in CPU_TOKEN_VIETATI:
        if token in testo:
            return False, f"token cpu vietato '{token}'"

    # 1) Modello esplicito: i5-8500T, i5 9500T, i5-10500T, i5-8500 ...
    generazione = re.search(r"i5[\s\-_]?(\d{4,5})", testo)
    if generazione:
        cifre = generazione.group(1)
        if cifre.startswith("10") or cifre[0] in ("8", "9"):
            return True, ""
        return False, f"generazione i5 non ammessa: {cifre}"

    # 2) Generazione dichiarata a parole (8th gen / 9ª generazione / gen 10 / 10th)
    ok_a_parole = re.search(
        r"(?<![0-9])(?:8|9|10)\s*(?:th|st|nd|rd|ª|°)?\s*(?:gen(?:erazione|eration)?)\b"
        r"|gen(?:erazione|eration)?\s*(?:8|9|10)\b"
        r"|(?<![0-9])(?:8|9|10)\s*(?:th|ª|°)\b",
        testo,
    )
    if ok_a_parole:
        return True, ""
    vecchia_a_parole = re.search(
        r"(?<![0-9])(?:[1-7])\s*(?:th|st|nd|rd|ª|°)?\s*(?:gen(?:erazione|eration)?)\b"
        r"|gen(?:erazione|eration)?\s*(?:[1-7])\b"
        r"|(?<![0-9])(?:[1-7])\s*(?:th|ª|°)\b",
        testo,
    )
    if vecchia_a_parole:
        return False, "generazione i5 inferiore all'ottava"
    return False, "generazione CPU non dichiarata (serve i5 di 8a/9a/10a gen)"


def _normalizza_condizione(valore: Any) -> str:
    """Riconduce la condizione a una delle 4 etichette canoniche."""
    testo = str(valore or "").strip().lower()
    if any(t in testo for t in ("ricondizionat", "refurbished", "generalüberholt", "generaluberholt")):
        return "Ricondizionato"
    if "aperto" in testo or "open box" in testo:
        return "Aperto mai usato"
    if "nuovo" in testo or testo.startswith("new") or "brand new" in testo:
        return "Nuovo"
    return "Usato"


def _testo_allarme(valore: Any) -> Optional[str]:
    """Normalizza allarme_vincoli in stringa breve oppure None."""
    if valore is None:
        return None
    testo = str(valore).strip()
    if not testo or testo.lower() in ("null", "none", "nessuno", "n/a", "-"):
        return None
    return testo[:160]


def _form_factor_lenovo_ok(modello: str, testo: str) -> Tuple[bool, str]:
    """
    Per i Lenovo ammessi (M720q Tiny / M90q Tiny) verifica che l'inserzione sia
    davvero il formato TINY: nel testo deve comparire la parola "Tiny" oppure il
    codice modello esatto, e non devono comparire varianti SFF/Tower/altri codici.
    Per i modelli non Lenovo ritorna sempre (True, "").
    """
    codice = LENOVO_TINY_CODICI.get(modello)
    if not codice:
        return True, ""
    basso = (testo or "").lower()
    for variante in LENOVO_VARIANTI_NON_TINY:
        if re.search(rf"(?<![a-z0-9]){re.escape(variante)}(?![a-z0-9])", basso):
            return False, f"variante Lenovo non Tiny: {variante}"
    ha_tiny = bool(re.search(r"(?<![a-z0-9])tiny(?![a-z0-9])", basso))
    ha_codice = bool(re.search(rf"(?<![a-z0-9]){re.escape(codice)}(?![a-z0-9])", basso))
    if ha_tiny or ha_codice:
        return True, ""
    return False, "Lenovo senza conferma Tiny / codice modello"


def filtra_offerte(
    offerte: List[Dict[str, Any]],
    url_ammessi: Optional[Iterable[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """
    Doppio filtro programmatico.

    Ritorna (offerte_valide, scarti) dove ogni scarto è un dict con
    {"motivo", "dettaglio", "titolo", "url"}. I motivi sono raggruppati
    per categoria per rendere leggibile il riepilogo.
    """
    ammessi_globali: Optional[set] = None
    if url_ammessi is not None:
        ammessi_globali = {_normalizza_url(str(u)) for u in url_ammessi if u}

    valide: List[Dict[str, Any]] = []
    scarti: List[Dict[str, str]] = []

    def scarta(voce: Dict[str, Any], motivo: str, dettaglio: str = "") -> None:
        scarti.append(
            {
                "motivo": motivo,
                "dettaglio": dettaglio,
                "titolo": str(voce.get("titolo_inserzione") or "")[:140],
                "url": str(voce.get("url_fonte") or ""),
            }
        )

    for voce in offerte:
        if not isinstance(voce, dict):
            continue
        url = str(voce.get("url_fonte") or "").strip()

        # 1. Anti-allucinazione: l'URL deve esistere davvero nei documenti forniti
        ammessi = ammessi_globali
        url_batch = voce.get("_url_batch")
        if isinstance(url_batch, list) and url_batch:
            ammessi_batch = {_normalizza_url(str(u)) for u in url_batch}
            ammessi = ammessi_batch if ammessi is None else (ammessi & ammessi_batch)
        if ammessi is not None and _normalizza_url(url) not in ammessi:
            scarta(voce, "url_non_verificato", url[:120])
            continue

        # 2. Modello esatto tra i 5 canonici
        modello = str(voce.get("modello_canonico") or "").strip()
        if modello not in MODELLI_CANONICI:
            scarta(voce, "modello_non_ammesso", modello[:80])
            continue

        # 3. Blocco hardware non conforme
        cpu_ok, motivo_cpu = _cpu_conforme(voce.get("cpu"))
        if not cpu_ok:
            scarta(voce, "cpu_non_conforme", motivo_cpu)
            continue
        ram = _to_int(voce.get("ram_gb"))
        if ram is None or ram < 16:
            scarta(voce, "ram_insufficiente", f"ram_gb={voce.get('ram_gb')!r}")
            continue

        # 4. Blocco guasti / scadute / extra-UE
        if _to_bool_soft(voce.get("inserzione_attiva"), True) is not True:
            scarta(voce, "inserzione_non_attiva", str(voce.get("inserzione_attiva")))
            continue
        if _to_bool_soft(voce.get("funzionante"), True) is not True:
            scarta(voce, "inserzione_guasta", str(voce.get("funzionante")))
            continue
        testo_controllo = (
            f"{voce.get('titolo_inserzione') or ''} {voce.get('citazione_verifica') or ''}"
        )
        token = _contiene_token_vietato(testo_controllo)
        if token:
            scarta(voce, "token_vietato", token)
            continue
        lenovo_ok, motivo_lenovo = _form_factor_lenovo_ok(modello, testo_controllo)
        if not lenovo_ok:
            scarta(voce, "lenovo_non_tiny", motivo_lenovo)
            continue
        paese = str(voce.get("paese_spedizione") or "").strip().upper()
        if _to_bool_soft(voce.get("extra_ue"), False) is True or paese in PAESI_EXTRA_UE:
            scarta(voce, "extra_ue", paese or "extra_ue=true")
            continue
        if paese and paese not in PAESI_UE:
            scarta(voce, "extra_ue", f"paese={paese}")
            continue

        # 5. Prezzi puliti
        prezzo_oggetto = _to_float(voce.get("prezzo_oggetto"))
        if (
            prezzo_oggetto is None
            or prezzo_oggetto < PREZZO_OGGETTO_MIN
            or prezzo_oggetto > PREZZO_OGGETTO_MAX
        ):
            scarta(voce, "prezzo_oggetto_fuori_range", str(voce.get("prezzo_oggetto")))
            continue
        spedizione = _to_float(voce.get("prezzo_spedizione"))
        if spedizione is None or spedizione < 0:
            spedizione = 0.0
        prezzo_oggetto = round(prezzo_oggetto, 2)
        spedizione = round(spedizione, 2)
        prezzo_totale = round(prezzo_oggetto + spedizione, 2)
        if prezzo_totale > PREZZO_TOTALE_MAX:
            scarta(voce, "prezzo_totale_oltre_350", f"totale={prezzo_totale}")
            continue

        # 6. Soglie "Affarone" per modello (sul prezzo totale oggetto + spedizione)
        soglia = float(SOGLIE_AFFARONE.get(modello, 175.0))
        chiave = chiave_inserzione(url)
        if not chiave:
            scarta(voce, "url_non_valido", url[:120])
            continue

        pulita: Dict[str, Any] = {
            k: v for k, v in voce.items() if not str(k).startswith("_")
        }
        pulita.update(
            {
                "modello_canonico": modello,
                "titolo_inserzione": str(voce.get("titolo_inserzione") or "").strip(),
                "cpu": str(voce.get("cpu") or "").strip(),
                "ram_gb": ram,
                "storage": voce.get("storage") if voce.get("storage") != "" else None,
                "prezzo_oggetto": prezzo_oggetto,
                "prezzo_spedizione": spedizione,
                "prezzo_totale": prezzo_totale,
                "tipo_vendita": (
                    "asta"
                    if str(voce.get("tipo_vendita") or "").strip().lower() == "asta"
                    else "compralo_subito"
                ),
                "condizione": _normalizza_condizione(voce.get("condizione")),
                "alimentatore_incluso": _to_bool_soft(voce.get("alimentatore_incluso"), None),
                "caddy_sata_presente": _to_bool_soft(voce.get("caddy_sata_presente"), None),
                "paese_spedizione": paese,
                "extra_ue": False,
                "inserzione_attiva": True,
                "funzionante": True,
                "venditore_professionale": _to_bool_soft(
                    voce.get("venditore_professionale"), None
                ),
                "allarme_vincoli": _testo_allarme(voce.get("allarme_vincoli")),
                "citazione_verifica": str(voce.get("citazione_verifica") or "").strip()[:180],
                "url_fonte": url,
                "chiave_univoca": chiave,
                "soglia_affarone": soglia,
                "affarone": bool(prezzo_totale <= soglia),
            }
        )
        valide.append(pulita)

    # 7. Deduplicazione per chiave inserzione: a parità di chiave vince il prezzo totale minore
    indici: Dict[str, int] = {}
    deduplicate: List[Dict[str, Any]] = []
    for offerta in valide:
        chiave = offerta["chiave_univoca"]
        if chiave not in indici:
            indici[chiave] = len(deduplicate)
            deduplicate.append(offerta)
        elif offerta["prezzo_totale"] < deduplicate[indici[chiave]]["prezzo_totale"]:
            deduplicate[indici[chiave]] = offerta
            scarta(offerta, "duplicato", f"chiave={chiave} (sostituito dal prezzo minore)")
        else:
            scarta(offerta, "duplicato", f"chiave={chiave} (prezzo non migliore)")

    return deduplicate, scarti


def riepilogo_scarti(scarti: List[Dict[str, str]]) -> Dict[str, int]:
    """Conta gli scarti per motivo, ordinati dal più frequente."""
    conteggio: Dict[str, int] = {}
    for scarto in scarti:
        motivo = scarto.get("motivo") or "sconosciuto"
        conteggio[motivo] = conteggio.get(motivo, 0) + 1
    return dict(sorted(conteggio.items(), key=lambda coppia: -coppia[1]))


# ---------------------------------------------------------------------------
# FASE E - Storico prezzi (bug-free su run multipli nello stesso giorno)
# ---------------------------------------------------------------------------


def carica_storico() -> Dict[str, Any]:
    """Carica docs/storico.json; su file mancante o corrotto ritorna {}."""
    if not STORICO_PATH.exists():
        return {}
    try:
        dati = json.loads(STORICO_PATH.read_text(encoding="utf-8"))
    except (ValueError, OSError) as errore:
        log(f"⚠️ storico.json non leggibile ({errore}): riparto da uno storico vuoto")
        return {}
    return dati if isinstance(dati, dict) else {}


def _snapshots_puliti(voce: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Estrae gli snapshot validi (con data e prezzo numerico) di una voce di storico."""
    elenco = voce.get("snapshots") if isinstance(voce, dict) else None
    if not isinstance(elenco, list):
        return []
    puliti: List[Dict[str, Any]] = []
    for elemento in elenco:
        if not isinstance(elemento, dict):
            continue
        data = str(elemento.get("data") or "").strip()
        prezzo = _to_float(elemento.get("prezzo_totale"))
        if not data or prezzo is None:
            continue
        puliti.append({"data": data, "prezzo_totale": round(prezzo, 2)})
    puliti.sort(key=lambda s: s["data"])
    return puliti


def aggiorna_stato_storico(
    offerte: List[Dict[str, Any]],
    storico: Dict[str, Any],
    oggi_iso: str,
) -> None:
    """
    Aggiorna in-place ogni offerta con:
      stato_storico ("nuova" | "prezzo_sceso" | "prezzo_salito" | "invariata"),
      delta_prezzo, minimo_storico, prima_rilevazione
    e aggiorna lo storico per chiave = ID inserzione eBay.

    Gli snapshot con data == oggi_iso vengono SEMPRE esclusi dal calcolo dei
    "precedenti": così un secondo run nello stesso giorno (es. --dry-run) non
    trasforma una "nuova" in "invariata".
    """
    for offerta in offerte:
        chiave = str(
            offerta.get("chiave_univoca")
            or chiave_inserzione(str(offerta.get("url_fonte") or ""))
        )
        if not chiave:
            continue
        offerta.setdefault("chiave_univoca", chiave)
        voce = storico.get(chiave) if isinstance(storico.get(chiave), dict) else {}
        snapshots = _snapshots_puliti(voce)
        precedenti = [s for s in snapshots if s.get("data") != oggi_iso]
        prezzo_oggi = _to_float(offerta.get("prezzo_totale"))
        if prezzo_oggi is None:
            prezzo_oggi = (_to_float(offerta.get("prezzo_oggetto")) or 0.0) + (
                _to_float(offerta.get("prezzo_spedizione")) or 0.0
            )
        prezzo_oggi = round(prezzo_oggi, 2)
        offerta["prezzo_totale"] = prezzo_oggi

        if precedenti:
            ultimo = precedenti[-1]["prezzo_totale"]
            delta = round(prezzo_oggi - ultimo, 2)
            if delta < -0.005:
                stato = "prezzo_sceso"
            elif delta > 0.005:
                stato = "prezzo_salito"
            else:
                stato = "invariata"
                delta = 0.0
        else:
            stato = "nuova"
            delta = None

        prezzi = [s["prezzo_totale"] for s in precedenti] + [prezzo_oggi]
        minimo = round(min(prezzi), 2) if prezzi else prezzo_oggi
        prima = precedenti[0]["data"] if precedenti else oggi_iso

        offerta["stato_storico"] = stato
        offerta["delta_prezzo"] = delta
        offerta["minimo_storico"] = minimo
        offerta["prima_rilevazione"] = prima

        nuovo_snapshot = {
            "data": oggi_iso,
            "prezzo_totale": prezzo_oggi,
            "prezzo_oggetto": offerta.get("prezzo_oggetto"),
            "prezzo_spedizione": offerta.get("prezzo_spedizione"),
        }
        serie = precedenti + [nuovo_snapshot]
        serie = serie[-90:]
        storico[chiave] = {
            "modello_canonico": offerta.get("modello_canonico"),
            "titolo_inserzione": offerta.get("titolo_inserzione"),
            "url_fonte": offerta.get("url_fonte"),
            "minimo_storico": minimo,
            "ultima_rilevazione": oggi_iso,
            "snapshots": serie,
        }


# ---------------------------------------------------------------------------
# Statistiche e payload docs/offerte.json
# ---------------------------------------------------------------------------


def calcola_statistiche(offerte: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Conta offerte per modello, per paese, novità, ribassi e affaroni."""
    per_modello: Dict[str, int] = {modello: 0 for modello in MODELLI_CANONICI}
    per_paese: Dict[str, int] = {"IT": 0, "DE": 0, "ALTRO": 0}
    nuove = 0
    ribassi = 0
    affaroni = 0

    for offerta in offerte:
        modello = offerta.get("modello_canonico")
        if modello in per_modello:
            per_modello[modello] += 1
        paese = str(offerta.get("paese_spedizione") or "").upper()
        if paese == "IT":
            per_paese["IT"] += 1
        elif paese == "DE":
            per_paese["DE"] += 1
        else:
            per_paese["ALTRO"] += 1
        if offerta.get("stato_storico") == "nuova":
            nuove += 1
        if offerta.get("stato_storico") == "prezzo_sceso":
            ribassi += 1
        if offerta.get("affarone"):
            affaroni += 1

    return {
        "totale": len(offerte),
        "nuove": nuove,
        "ribassi": ribassi,
        "affaroni": affaroni,
        "per_modello": per_modello,
        "per_paese": per_paese,
    }


def costruisci_payload(
    offerte: List[Dict[str, Any]],
    statistiche: Dict[str, Any],
    adesso: datetime,
) -> Dict[str, Any]:
    """Costruisce il contenuto completo di docs/offerte.json."""
    giorno = adesso.strftime("%Y-%m-%d")
    meta = {
        "generato_il": adesso.isoformat(timespec="seconds"),
        "generato_il_it": adesso.strftime("%d/%m/%Y %H:%M"),
        "giorno": giorno,
        "totale": statistiche["totale"],
        "nuove": statistiche["nuove"],
        "ribassi": statistiche["ribassi"],
        "affaroni": statistiche["affaroni"],
        "per_modello": statistiche["per_modello"],
        "per_paese": statistiche["per_paese"],
        "soglie_affarone": {k: int(v) if float(v).is_integer() else v for k, v in SOGLIE_AFFARONE.items()},
        "modelli_canonici": list(MODELLI_CANONICI),
        "note": "Prezzi in EUR. Affarone calcolato sul prezzo totale (oggetto + spedizione).",
    }
    offerte_ordinate = sorted(
        offerte,
        key=lambda o: (
            o.get("prezzo_totale") if isinstance(o.get("prezzo_totale"), (int, float)) else 9999,
            str(o.get("titolo_inserzione") or ""),
        ),
    )
    return {"meta": meta, "offerte": offerte_ordinate}


# ---------------------------------------------------------------------------
# FASE F - Email Resend (intelligente anti-spam)
# ---------------------------------------------------------------------------


def _badge(testo: str, colore: str, sfondo: str) -> str:
    return (
        '<span style="display:inline-block;padding:2px 8px;margin:1px 2px;border-radius:999px;'
        f"font-size:11px;font-weight:700;letter-spacing:.4px;color:{colore};background:{sfondo};\">"
        f"{html.escape(testo)}</span>"
    )


def offerte_prioritarie(offerte: List[Dict[str, Any]], limite: int = 6) -> List[Dict[str, Any]]:
    """Top N offerte più convenienti dando priorità a 'compralo_subito' rispetto ad 'asta'."""
    ordinate = sorted(
        offerte,
        key=lambda o: (
            0 if o.get("tipo_vendita") == "compralo_subito" else 1,
            o.get("prezzo_totale") if isinstance(o.get("prezzo_totale"), (int, float)) else 9999,
        ),
    )
    return ordinate[:limite]


def storage_assente(offerta: Dict[str, Any]) -> bool:
    """True se l'inserzione non indica alcun SSD/storage utilizzabile."""
    storage = offerta.get("storage")
    if storage is None:
        return True
    testo = str(storage).strip().lower()
    if not testo:
        return True
    if any(token in testo for token in ("senza", "ohne", "kein", "no ssd", "nessun", "assente", "n/a", "none")):
        return True
    return False


def _card_offerta_email(offerta: Dict[str, Any]) -> str:
    titolo = html.escape(str(offerta.get("titolo_inserzione") or "Inserzione eBay"))
    url = html.escape(str(offerta.get("url_fonte") or "#"))
    modello = str(offerta.get("modello_canonico") or "")
    paese = str(offerta.get("paese_spedizione") or "N/D")
    e_asta = offerta.get("tipo_vendita") != "compralo_subito"
    prezzo_oggetto = float(offerta.get("prezzo_oggetto") or 0)
    spedizione = float(offerta.get("prezzo_spedizione") or 0)
    totale = float(offerta.get("prezzo_totale") or (prezzo_oggetto + spedizione))

    badge = [
        _badge(modello, "#1e1b4b", "#c7d2fe"),
        _badge(paese, "#064e3b", "#a7f3d0"),
        _badge("ASTA" if e_asta else "COMPRALO SUBITO", "#78350f", "#fde68a" if e_asta else "#bfdbfe"),
    ]
    if offerta.get("affarone"):
        badge.append(_badge("AFFARONE", "#7c2d12", "#fb923c"))
    stato = offerta.get("stato_storico")
    if stato == "nuova":
        badge.append(_badge("NUOVA", "#065f46", "#6ee7b7"))
    elif stato == "prezzo_sceso":
        delta = offerta.get("delta_prezzo")
        etichetta = "RIBASSO"
        if isinstance(delta, (int, float)):
            etichetta = f"RIBASSO {abs(float(delta)):.0f}€"
        badge.append(_badge(etichetta, "#7f1d1d", "#fca5a5"))

    avvisi: List[str] = []
    if offerta.get("alimentatore_incluso") is False:
        avvisi.append("Senza alimentatore")
    if storage_assente(offerta):
        avvisi.append("Senza SSD")
    if offerta.get("allarme_vincoli"):
        avvisi.append(str(offerta.get("allarme_vincoli") or ""))
    avvisi = [a for a in avvisi if a.strip()]
    riga_avvisi = ""
    if avvisi:
        testo_avvisi = html.escape(" · ".join(dict.fromkeys(avvisi)))
        riga_avvisi = (
            '<div style="margin-top:8px;padding:8px 10px;border-radius:8px;background:#78350f;'
            f'color:#fde68a;font-size:13px;">⚠️ {testo_avvisi}</div>'
        )

    return f"""
<tr><td style="padding:10px 0;">
  <div style="border:1px solid #1e293b;border-radius:14px;padding:16px;background:#0b1220;">
    <div style="margin-bottom:8px;">{''.join(badge)}</div>
    <div style="font-size:15px;font-weight:700;color:#e2e8f0;line-height:1.35;">{titolo}</div>
    <div style="margin-top:6px;font-size:13px;color:#94a3b8;">
      {html.escape(str(offerta.get("cpu") or "CPU ?"))} · {int(offerta.get("ram_gb") or 0)} GB RAM · {html.escape(str(offerta.get("storage") or "Storage non indicato"))}
    </div>
    <div style="margin-top:10px;font-size:22px;font-weight:800;color:#f8fafc;">
      {totale:.2f} €
      <span style="font-size:12px;font-weight:500;color:#94a3b8;">
        (oggetto {prezzo_oggetto:.2f} € + spedizione {spedizione:.2f} €)
      </span>
    </div>
    {riga_avvisi}
    <div style="margin-top:12px;">
      <a href="{url}" style="display:inline-block;padding:8px 14px;border-radius:10px;background:#2563eb;color:#ffffff;font-size:13px;font-weight:700;text-decoration:none;">Apri su eBay →</a>
    </div>
  </div>
</td></tr>"""


def oggetto_email(statistiche: Dict[str, Any], data_it: str) -> str:
    return (
        f"Radar Mini PC eBay ({data_it}): {statistiche['totale']} offerte "
        f"({statistiche['nuove']} novità, {statistiche['ribassi']} ribassi, "
        f"{statistiche['affaroni']} affaroni)"
    )


def costruisci_email(
    offerte: List[Dict[str, Any]],
    statistiche: Dict[str, Any],
    data_it: str,
    dashboard_url: str,
) -> Tuple[str, str]:
    """Ritorna (oggetto, html) della email riepilogativa."""
    oggetto = oggetto_email(statistiche, data_it)
    per_modello = statistiche.get("per_modello", {})
    per_paese = statistiche.get("per_paese", {})
    link_dashboard = html.escape(dashboard_url or "#")

    righe_modelli = "".join(
        f'<tr><td style="padding:3px 8px;color:#cbd5e1;font-size:13px;">{html.escape(modello)}</td>'
        f'<td style="padding:3px 8px;color:#f8fafc;font-size:13px;font-weight:700;text-align:right;">{int(conteggio)}</td></tr>'
        for modello, conteggio in per_modello.items()
    )

    top = offerte_prioritarie(offerte, 6)
    schede = "".join(_card_offerta_email(offerta) for offerta in top)
    if not schede:
        schede = (
            '<tr><td style="padding:18px;color:#94a3b8;font-size:14px;">'
            "Nessuna offerta valida trovata oggi.</td></tr>"
        )

    html_email = f"""<!DOCTYPE html>
<html lang="it">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(oggetto)}</title></head>
<body style="margin:0;padding:0;background:#020617;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#020617;padding:20px 10px;">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:640px;background:#0f172a;border-radius:18px;padding:22px;">
<tr><td>
  <div style="font-size:12px;letter-spacing:1.6px;text-transform:uppercase;color:#38bdf8;font-weight:700;">Cruscotto Anti-Spennamento</div>
  <h1 style="margin:6px 0 4px;font-size:24px;color:#f8fafc;">Radar Mini PC eBay</h1>
  <div style="font-size:13px;color:#94a3b8;">{html.escape(data_it)} · i5 8ª/9ª/10ª gen · 16 GB+ · UHD 630 · solo UE</div>

  <div style="margin:18px 0;padding:16px;border-radius:14px;background:#111c33;border:1px solid #1e293b;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      <tr>
        <td align="center" style="padding:6px;"><div style="font-size:26px;font-weight:800;color:#f8fafc;">{int(statistiche['totale'])}</div><div style="font-size:11px;color:#94a3b8;">OFFERTE</div></td>
        <td align="center" style="padding:6px;"><div style="font-size:26px;font-weight:800;color:#6ee7b7;">{int(statistiche['nuove'])}</div><div style="font-size:11px;color:#94a3b8;">NUOVE</div></td>
        <td align="center" style="padding:6px;"><div style="font-size:26px;font-weight:800;color:#fca5a5;">{int(statistiche['ribassi'])}</div><div style="font-size:11px;color:#94a3b8;">RIBASSI</div></td>
        <td align="center" style="padding:6px;"><div style="font-size:26px;font-weight:800;color:#fb923c;">{int(statistiche['affaroni'])}</div><div style="font-size:11px;color:#94a3b8;">AFFARONI</div></td>
      </tr>
    </table>
    <div style="margin-top:10px;text-align:center;font-size:12px;color:#94a3b8;">
      🇮🇹 IT: <b style="color:#f8fafc;">{int(per_paese.get('IT', 0))}</b> · 🇩🇪 DE: <b style="color:#f8fafc;">{int(per_paese.get('DE', 0))}</b> · altri UE: <b style="color:#f8fafc;">{int(per_paese.get('ALTRO', 0))}</b>
    </div>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:10px;">{righe_modelli}</table>
  </div>

  <div style="text-align:center;margin:18px 0;">
    <a href="{link_dashboard}" style="display:inline-block;padding:13px 22px;border-radius:12px;background:#2563eb;color:#ffffff;font-size:15px;font-weight:800;text-decoration:none;">Apri Dashboard Mini PC</a>
  </div>

  <h2 style="margin:18px 0 2px;font-size:16px;color:#e2e8f0;">Top 6 offerte più convenienti</h2>
  <div style="font-size:12px;color:#94a3b8;margin-bottom:4px;">Priorità a Compralo Subito rispetto ad asta · prezzi totali oggetto + spedizione</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{schede}</table>

  <div style="margin-top:18px;font-size:11px;color:#64748b;line-height:1.5;">
    Email generata automaticamente dal Cruscotto Anti-Spennamento Mini PC eBay.
    Nessun rifiuto: verifica sempre foto reali, CPU esatta (i5-8xxxT / 9xxxT / 10xxxT), alimentatore incluso e feedback venditore prima di comprare.
  </div>
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""
    return oggetto, html_email


def invia_email_resend(oggetto: str, contenuto_html: str) -> bool:
    """Invia una email via Resend. Ritorna True solo se l'invio va a buon fine."""
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    destinatario = (os.getenv("EMAIL_DESTINATARIO") or "").strip()
    mittente = (
        os.getenv("EMAIL_MITTENTE") or "Cruscotto Mini PC <onboarding@resend.dev>"
    ).strip()
    if not api_key or not destinatario:
        log("⚠️ email non inviata: RESEND_API_KEY o EMAIL_DESTINATARIO mancanti")
        return False
    payload = {
        "from": mittente,
        "to": [destinatario],
        "subject": oggetto,
        "html": contenuto_html,
    }
    try:
        risposta = requests.post(
            RESEND_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
            json=payload,
            timeout=60,
        )
    except requests.RequestException as errore:
        log(f"⚠️ errore di rete Resend: {errore}")
        return False
    if risposta.status_code >= 400:
        log(f"⚠️ Resend HTTP {risposta.status_code}: {risposta.text[:300]}")
        return False
    log(f"📧 email inviata a {destinatario.split('@')[0][:3]}***@{destinatario.split('@')[-1]}")
    return True


def html_email_di_prova() -> Tuple[str, str]:
    adesso = adesso_italia()
    oggetto = f"Test Cruscotto Mini PC eBay - {adesso.strftime('%d/%m/%Y %H:%M')}"
    corpo = f"""<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8"><title>Test</title></head>
<body style="margin:0;padding:24px;background:#020617;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;">
  <div style="max-width:560px;margin:0 auto;background:#0f172a;border:1px solid #1e293b;border-radius:18px;padding:24px;">
    <div style="font-size:12px;letter-spacing:1.6px;text-transform:uppercase;color:#38bdf8;font-weight:700;">Cruscotto Anti-Spennamento</div>
    <h1 style="margin:8px 0;font-size:22px;color:#f8fafc;">✅ Email di prova Resend</h1>
    <p style="font-size:14px;color:#cbd5e1;line-height:1.6;">
      Se stai leggendo questa email, la configurazione di Resend è corretta.
      Il 5 modelli monitorati sono: Lenovo ThinkCentre M720q Tiny, HP EliteDesk 800 G5 Mini,
      Dell OptiPlex 5070 Micro, HP ProDesk 600 G4 Mini, Lenovo ThinkCentre M90q Tiny.
    </p>
    <p style="font-size:12px;color:#64748b;">Inviata il {html.escape(adesso.strftime('%d/%m/%Y alle %H:%M'))} (ora italiana).</p>
  </div>
</body></html>"""
    return oggetto, corpo


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------


def _messaggio_preflight(mancanti: List[str]) -> str:
    righe = [
        "❌ Preflight fallito: mancano variabili d'ambiente obbligatorie:",
        "   " + ", ".join(mancanti),
        "",
        "   Come risolvere:",
        "   1) copia .env.example in .env e compila i valori reali;",
        "   2) in locale: python aggiorna_minipc.py --dry-run;",
        "   3) su GitHub Actions: imposta i 5 Secrets nel repository.",
    ]
    return "\n".join(righe)


def main(argv: Optional[List[str]] = None) -> int:
    load_dotenv()
    args = parse_args(argv)

    # --- Email di prova -----------------------------------------------------
    if args.test_email:
        mancanti = preflight(args)
        if mancanti:
            log(_messaggio_preflight(mancanti))
            return 1
        oggetto, corpo = html_email_di_prova()
        log("🧪 Invio email di prova con Resend...")
        if invia_email_resend(oggetto, corpo):
            log("✅ Email di prova inviata correttamente")
            return 0
        log("❌ Invio email di prova fallito")
        return 1

    # --- Preflight ----------------------------------------------------------
    mancanti = preflight(args)
    if mancanti:
        log(_messaggio_preflight(mancanti))
        return 1

    adesso = adesso_italia()
    oggi_iso = adesso.strftime("%Y-%m-%d")
    data_it = adesso.strftime("%d/%m/%Y")
    log(f"🚀 Avvio Cruscotto Anti-Spennamento Mini PC eBay - {adesso.strftime('%d/%m/%Y %H:%M')} (Europe/Rome)")

    # --- FASE B: ricerca Tavily ---------------------------------------------
    log("📡 Fase 1/4: ricerca Tavily su eBay IT/DE")
    documenti = raccogli_documenti()
    log(f"   documenti unici (inserzioni /itm/) trovati: {len(documenti)}")
    if not documenti:
        log("⚠️ Nessun documento trovato: NON sovrascrivo docs/offerte.json")
        return 0

    # --- FASE C: estrazione DeepSeek ----------------------------------------
    log("🤖 Fase 2/4: estrazione DeepSeek")
    grezze = estrai_offerte_deepseek(documenti)
    log(f"   offerte estratte dal modello (grezze): {len(grezze)}")

    # --- FASE D: doppio filtro programmatico ---------------------------------
    log("🧱 Fase 3/4: doppio filtro programmatico")
    valide, scarti = filtra_offerte(grezze, url_ammessi=[d["url"] for d in documenti])
    riepilogo = riepilogo_scarti(scarti)
    log(f"   offerte valide: {len(valide)} | scarti: {len(scarti)}")
    for motivo, quantita in riepilogo.items():
        esempi = [s for s in scarti if s.get("motivo") == motivo][:2]
        dettagli = " | ".join(
            f"{str(e.get('titolo') or '')[:55]} <{str(e.get('dettaglio') or '')[:35]}>" for e in esempi
        )
        log(f"     - {motivo}: {quantita}  {dettagli}")

    if not valide:
        log("⚠️ 0 offerte valide: NON sovrascrivo docs/offerte.json (anti-svuotamento)")
        return 0

    # --- FASE E: storico prezzi ---------------------------------------------
    log("🕰️ Fase 4/4: storico prezzi")
    storico = carica_storico()
    aggiorna_stato_storico(valide, storico, oggi_iso)
    statistiche = calcola_statistiche(valide)
    payload = costruisci_payload(valide, statistiche, adesso)

    scrivi_json_atomico(OFFERTE_PATH, payload)
    scrivi_json_atomico(STORICO_PATH, storico)
    log(f"💾 salvati docs/offerte.json ({statistiche['totale']} offerte) e docs/storico.json ({len(storico)} inserzioni tracciate)")

    log(
        "📊 Riepilogo: totale={totale} nuove={nuove} ribassi={ribassi} affaroni={affaroni} | "
        "IT={it} DE={de} ALTRO={altro}".format(
            totale=statistiche["totale"],
            nuove=statistiche["nuove"],
            ribassi=statistiche["ribassi"],
            affaroni=statistiche["affaroni"],
            it=statistiche["per_paese"].get("IT", 0),
            de=statistiche["per_paese"].get("DE", 0),
            altro=statistiche["per_paese"].get("ALTRO", 0),
        )
    )
    for modello, conteggio in statistiche["per_modello"].items():
        log(f"     · {modello}: {conteggio}")

    # --- FASE F: email ------------------------------------------------------
    dashboard_url = (os.getenv("DASHBOARD_URL") or "").strip()
    oggetto, corpo = costruisci_email(valide, statistiche, data_it, dashboard_url)

    if args.dry_run:
        PREVIEW_PATH.write_text(corpo, encoding="utf-8")
        log(f"🧪 --dry-run: anteprima email salvata in {PREVIEW_PATH} (nessun invio)")
        return 0

    if args.no_email:
        log("🔇 --no-email: email non inviata")
        return 0

    e_domenica = adesso.weekday() == 6
    deve_inviare = (
        args.force_email
        or statistiche["nuove"] > 0
        or statistiche["ribassi"] > 0
        or e_domenica
    )
    if not deve_inviare:
        log("🔇 Nessuna novità/ribasso e oggi non è domenica: email NON inviata (usa --force-email per forzare)")
        return 0

    log(f"📧 Invio email: {oggetto}")
    if invia_email_resend(oggetto, corpo):
        log("✅ Email inviata")
    else:
        log("⚠️ Invio email fallito: i JSON sono comunque aggiornati")
    return 0


if __name__ == "__main__":
    sys.exit(main())

