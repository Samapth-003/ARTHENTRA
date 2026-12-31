# ARTHANETRA Research AI

Sector-wise research on Indian industries, built from dated public documents. It answers five questions about a group of
companies: how they compare now, what changed, what management said, what may happen next in operating terms, and how good
the evidence is.

It gives no share-price targets, stock picks or trading signals.

## Start it

You need Python 3.11 or newer. The first start installs packages and takes a few minutes.

**Windows (VS Code or PowerShell)**

```powershell
powershell -ExecutionPolicy Bypass -File .\run.ps1
```

**Linux or macOS**

```bash
./run.sh
```

Then open http://localhost:8501 for the dashboard or http://localhost:8000/docs for the API. Press Ctrl+C to stop.
Official data is bundled, so it works without internet access after the installation.

**Docker with PostgreSQL:** copy `.env.example` to `.env`, add a line `POSTGRES_PASSWORD=...`, then run
`docker compose up --build`.

## What is inside

| Sector | Discovered | Evidence | Forecast |
|---|---|---|---|
| Mobile telecom | 8 operators and groups | TRAI monthly reports, Sep 2018 to Nov 2026, India and 22 areas | Jio, Vi, BSNL, and MTNL three months ahead. Airtel withheld |
| Telecom revenue | Jio, Airtel, Vi, BSNL, MTNL | TRAI quarterly reports, adjusted gross revenue, Dec 2014 to Sep 2026 | Airtel, Jio, BSNL. Vi and MTNL withheld |
| Large listed companies | 91, across about 30 sectors | Their own exchange filings, mostly 4 to 7 quarters | Withheld: too little history |
| Seaports | 12 major ports, plus docks, terminals and private ports | Ministry of Ports monthly cargo, Jul 2021 to Nov 2026 | All 12 major ports |
| PSU banks | 12 | RBI tables, plus Sep 2026 quarter figures from the press | Withheld: too little history |
| Healthcare, food, real estate | Leading companies | Sep 2026 quarter figures, mostly from the press | Withheld: too little history |
| All 60 sectors (full edition) | Every sector has companies and at least two with figures | Revenue and profit for the September 2026 quarter, mostly from the press | Withheld: one quarter only |
| Oil, vehicle makers, aviation | Also refining, fuel outlets, vehicle registrations and airline market share | Petroleum Ministry, dealer association, regulator figures | Withheld: too little history |

The company list of the full edition holds 5,930 companies listed on NSE or BSE.

[docs/STATUS.md](docs/STATUS.md) lists what works, what is partial and what is blocked.
[docs/EVALUATION.md](docs/EVALUATION.md) has the forecast test results.

## Everyday commands

Run these after the first start. On Windows use `.venv\Scripts\python`, on Linux `.venv/bin/python`.

| Task | Command |
|---|---|
| Look for new official releases | `python -m arthanetra refresh` |
| Add new releases to the bundled data (the daily GitHub job runs this) | `python -m arthanetra collect`, then `python -m arthanetra save-checks` |
| Keep refreshing | `python -m arthanetra refresh --every-hours 24` |
| Import your own companies or figures | `python -m arthanetra import data/templates/import-template.xlsx` |
| Import an NSE or BSE issuer file | `python -m arthanetra import-exchange EQUITY_L.csv --exchange NSE --evidence-url https://...` |
| Ask a question | `python -m arthanetra ask "Compare Jio, Airtel, Vi and BSNL subscribers"` |
| Write a brief | `python -m arthanetra report telecom.mobile_access --output telecom.pdf` |
| Repeat the forecast test | `python -m arthanetra evaluate` |
| Run the tests | `pytest` |

## Add companies or a new sector without code

1. Fill in the sheets of `data/templates/import-template.xlsx`. Leave unused sheets empty.
2. A new sector is one row in `industries`. Use the profile `generic`, or any key from `config/profiles`.
3. A company needs an evidence link. Without one it waits in the review queue.
4. A figure needs its source, link, publication date, period and unit.
5. Import the file. One bad row rejects the whole file, with the reason.

The sector menu itself is `config/sectors.yaml`: names, companies and the words that suggest a sector.
Sector measures, thresholds and forecast settings live in `config/profiles/*.yaml`.

## Admin tools

Set `ARTHANETRA_ADMIN_TOKEN` in `.env` to at least 16 characters. This turns on imports, refresh, the review queue and
corrections. The dashboard has no user accounts. Keep it on your own computer, or put a login in front of it.

## Public edition and full edition

This repository holds the **public edition**: official telecom, ports, bank, oil, vehicle and aviation data, results
of 91 large companies read from their exchange filings, and a small set of cited figures. Sectors without a company are left out of the menu.

The full edition adds one folder, `data/private`: the NSE and BSE company lists and a table of press-reported results for
the September 2026 quarter. It fills all 60 sectors. NSE's terms forbid automated collection and republishing without
written permission, AMFI allows personal use, and the results come from another publisher's pages. So Git ignores the
folder. Do not force it in, and do not host the full edition on a public site.

A normal refresh never contacts NSE. `refresh --source nse-issuers` does, so use it only if you have NSE's permission.

## Put it online

On [Streamlit Community Cloud](https://share.streamlit.io) choose **Create app**, pick this repository and branch `main`,
and set the main file to `streamlit_app.py`. Under **Advanced settings** choose Python 3.13. Installing takes a
minute or two, and loading the data about 10 seconds. Visitors can read everything and save nothing. Leave the admin token unset there.

## New data every day

`.github/workflows/new-data.yml` runs at 20:47 India time. It looks for new TRAI, ports, company-result and headline data,
tests it, and saves it in `data/extracted`. A hosted site then loads it by itself. A source that fails changes nothing, and
the job log says why. GitHub pauses such jobs after 60 days without any change in a repository; the Actions page has the
button to turn it on again.

## Many visitors

Streamlit and SQLite are enough for a small public site: 15 people opening pages at the same moment on a 4-processor
computer all got their page. For steady heavy use, run several copies against one PostgreSQL database: set `DATABASE_URL`,
run `python -m arthanetra setup` once, and put a load balancer that keeps each visitor on one copy in front.

## Update to a newer version

Unzip or pull the new version over the old folder and start it as usual. It installs new packages and adds new data by
itself. Your corrections, uploads and refreshed releases stay in `data/arthanetra.db`.

## More

- [Architecture and the ARTHANETRA Core adapter](docs/ARCHITECTURE.md)
- [Data dictionary](docs/DATA_DICTIONARY.md)
- [Five-minute demo](docs/DEMO.md)
- [Search comparison](docs/RETRIEVAL.md)
