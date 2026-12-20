# Cruscotto Anti-Spennamento Mini PC eBay

Sistema automatico giornaliero che cerca su **eBay Italia e Germania** (solo UE, zero dogana) i 5 modelli di Mini PC aziendali adatti a Jellyfin / home lab: **Intel Core i5 8ª/9ª/10ª gen, almeno 16 GB di RAM, iGPU Intel UHD 630**.

Modelli monitorati (unici ammessi, normalizzati):

1. Lenovo ThinkCentre M720q Tiny
2. HP EliteDesk 800 G5 Mini
3. Dell OptiPlex 5070 Micro
4. HP ProDesk 600 G4 Mini
5. Lenovo ThinkCentre M90q Tiny

Obiettivi: **zero rottami/barebone/ricambi, zero CPU diverse da i5 8ª/9ª/10ª gen, zero RAM < 16 GB, zero inserzioni scadute o extra-UE, zero chiamate API quando si apre la dashboard, zero crash**.

---

## Come funziona

```
.github/workflows/aggiorna_minipc.yml   (ogni giorno alle 08:00 ora italiana)
        │
        ▼
aggiorna_minipc.py
  1. Tavily  → 10 query site:ebay.it/itm e site:ebay.de/itm
  2. DeepSeek → estrazione JSON rigorosa delle inserzioni
  3. Doppio filtro Python (anti-allucinazione URL + anti-trappola hardware/eBay)
  4. Storico prezzi per ID inserzione → docs/storico.json
  5. Salvataggio → docs/offerte.json
  6. Email Resend solo se ci sono novità/ribassi (o la domenica)
        │
        ▼
docs/index.html  (dashboard statica su GitHub Pages, un solo fetch di offerte.json)
```

### Soglie "Affarone" (prezzo totale = oggetto + spedizione)

| Modello | Soglia |
|---|---|
| HP ProDesk 600 G4 Mini | ≤ 140 € |
| Dell OptiPlex 5070 Micro | ≤ 160 € |
| HP EliteDesk 800 G5 Mini | ≤ 170 € |
| Lenovo ThinkCentre M720q Tiny | ≤ 175 € |
| Lenovo ThinkCentre M90q Tiny | ≤ 230 € |

### Filtri programmatici (`filtra_offerte`)

- `url_fonte` deve esistere davvero nei documenti restituiti da Tavily (anti-allucinazione).
- `modello_canonico` deve essere uno dei 5 esatti.
- CPU: deve contenere `i5` e non contenere `i3`, `i7`, `celeron`, `pentium`, `ryzen`, `amd`, `i5-6`, `i5-7`, `i5 6`, `i5 7`; la generazione deve essere **esplicita e almeno l'8ª** (`i5-8xxx`, `i5-9xxx`, `i5-10xxx` oppure «8th gen» / «9ª generazione» / «10th generation»). Un generico «Intel Core i5» senza generazione viene scartato (`cpu_non_conforme`).
- RAM ≥ 16 GB.
- Inserzione attiva e funzionante; nessun token guasto/ricambio/barebone nel titolo o nella citazione di verifica.
- **Lenovo solo in formato Tiny**: per `Lenovo ThinkCentre M720q Tiny` e `Lenovo ThinkCentre M90q Tiny` titolo o citazione devono contenere la parola `Tiny` oppure il codice esatto (`M720q` / `M90q`); vengono scartate le varianti non Tiny (`M720s`, `M720t`, `M90s`, `M90t`, `M710q`, `M715q`, `M910q`, `M920q`, `M920x`, …) con motivo `lenovo_non_tiny`.
- Nessun paese extra-UE (UK, GB, US, USA, CN, CH o paese non UE).
- Prezzo oggetto 60–350 €, prezzo totale ≤ 350 €.
- Deduplica per ID inserzione eBay (`/itm/(\d+)`).

---

## Struttura file

| File | Descrizione |
|---|---|
| `aggiorna_minipc.py` | Motore Python (Tavily + DeepSeek + filtri + storico + email Resend) |
| `docs/index.html` | Dashboard statica a 3 schede (zero build, zero API, preferenze in `localStorage`) |
| `docs/offerte.json` | Offerte valide del giorno + metadati |
| `docs/storico.json` | Storico prezzi per ID inserzione |
| `requirements.txt` | `openai`, `requests`, `python-dotenv` |
| `.env.example` | Template variabili d'ambiente |
| `.github/workflows/aggiorna_minipc.yml` | Workflow GitHub Actions (08:00 Europe/Rome + manuale) |
| `preview_email.html` | Anteprima email generata da `--dry-run` (ignorata da git) |

---

## Configurazione locale

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env   # poi compila i valori reali
```

Variabili obbligatorie nel `.env`:

| Variabile | Uso |
|---|---|
| `DEEPSEEK_API_KEY` | Estrazione strutturata delle inserzioni |
| `TAVILY_API_KEY` | Ricerca web su eBay IT/DE |
| `RESEND_API_KEY` | Invio email |
| `EMAIL_DESTINATARIO` | Destinatario del report |
| `DASHBOARD_URL` | URL pubblico della dashboard (pulsante "Apri Dashboard Mini PC") |

Opzionale: `DEEPSEEK_MODEL` (default `deepseek-flash`), `EMAIL_MITTENTE` (default `Cruscotto Mini PC <onboarding@resend.dev>`).

### Comandi

```bash
.venv/bin/python aggiorna_minipc.py --test-email   # email di prova Resend
.venv/bin/python aggiorna_minipc.py --dry-run      # tutto + preview_email.html, nessun invio
.venv/bin/python aggiorna_minipc.py --no-email     # aggiorna solo i JSON
.venv/bin/python aggiorna_minipc.py --force-email  # invia l'email anche senza novità
.venv/bin/python aggiorna_minipc.py                # run completo (come su Actions)
```

### Dashboard in locale

```bash
python3 -m http.server 8000 --directory docs
# poi apri http://localhost:8000
```

Aprire `docs/index.html` con `file://` fa bloccare il `fetch` di `offerte.json` dal browser: la dashboard mostra un avviso con il comando corretto.

---

## Dashboard (3 schede)

1. **Offerte eBay & Calcolatore Costo Reale** — filtri per modello, tipo vendita, paese, alimentatore incluso, solo affaroni/ribassi, budget massimo; costo reale Home Lab = prezzo totale + alimentatore stimato (default 22 €) + SSD extra (default 0 €); soglie Affarone personalizzabili.
2. **Confronto 5 Modelli & Scheda Home Lab** — tabella tecnica comparativa (CPU, UHD 630/QuickSync, slot PCIe, M.2 + bay SATA, fascia prezzo, pro/contro) e confrontatore fino a 3 inserzioni con evidenziazione della più conveniente.
3. **Checklist Anti-Fregatura eBay & Calcolatore Upgrade** — 8 controlli pre-acquisto + calcolatore budget finale (PC, spedizione, alimentatore, 2.5GbE PCIe, riser, SSD/RAM).

Tutto è salvato solo nel `localStorage` del browser: nessuna chiamata API all'apertura.

---

## Automazione GitHub Actions

- Cron `0 6 * * *` (06:00 UTC = 08:00 CET) e `0 7 * * *` (07:00 UTC = 08:00 CEST): il primo step verifica `TZ=Europe/Rome date +%H` ed esegue solo se l'ora italiana è `08`, gestendo automaticamente ora solare e legale.
- `workflow_dispatch` per lanciarlo a mano in qualsiasi momento (ignora il controllo orario).
- Al termine committa solo `docs/offerte.json` e `docs/storico.json` se sono cambiati.
- **Anti-svuotamento**: se una run trova 0 offerte valide, i JSON esistenti non vengono sovrascritti.

I 5 valori vanno aggiunti come **Secrets** del repository: `DEEPSEEK_API_KEY`, `TAVILY_API_KEY`, `RESEND_API_KEY`, `EMAIL_DESTINATARIO`, `DASHBOARD_URL`.

---

## Note

- Lo storico è indicizzato per ID inserzione eBay: un secondo run nello stesso giorno (es. `--dry-run`) non rovina lo stato `nuova`, perché gli snapshot del giorno corrente vengono esclusi dal confronto.
- `preview_email.html` e `.env` sono in `.gitignore`: non finiscono mai nel repository.
