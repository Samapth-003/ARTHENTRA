# Architecture

```
Official PDFs and tables   Import packs (CSV, XLSX)   NSE and BSE issuer files
          |                          |                          |
     fetch + parse                validate                  match by ISIN
          +--------------------------+--------------------------+
                                     |
             database: documents, companies, figures, events, forecasts
                                     |
        metrics        forecasting        research (search, ask, brief)
                                     |
                      FastAPI        Streamlit dashboard
```

| Folder | Job |
|---|---|
| `src/arthanetra/catalogue` | Companies, names, ownership links, industries, peer sets, coverage |
| `src/arthanetra/ingestion` | Downloads, PDF parsers, imports, corrections |
| `src/arthanetra/metrics` | Comparisons, leaders, combined view |
| `src/arthanetra/forecasting` | Methods, release-time backtest, selection, scoring |
| `src/arthanetra/research` | Developments, search, Ask Research, briefs |
| `src/arthanetra/api`, `ui` | REST API and dashboard, both calling the same functions |
| `config` | Sector profiles, definition breaks, question words |
| `migrations` | Alembic schema versions |

## Rules that hold everywhere

- **Every figure has a document.** The document has a link, a publication date and a checksum. Figures are exact decimals.
- **Known by a date.** When only a publication date is known, a document counts from 23:59:59 IST that day. The ports
  ministry shows no publication date, so the PDF's creation date is used. If that is missing, 45 days after the month ends.
- **Nothing is overwritten.** A restated figure, a replaced file or a correction is a new row with its own release time.
- **Tables must add up.** The TRAI and ports parsers accept a table only if its rows match the printed total. Failures go to
  the review queue.
- **Definition changes are recorded.** `config/definition_breaks.yaml` lists each break with its evidence. No change or
  forecast crosses one.
- **No double counting.** Docks and terminals are linked to their port and left out of port rankings.
- **Leaders are separate.** Largest, largest gain and fastest growing are three answers. A change leader needs figures from
  at least half of the selected companies.

## Forecasting

`forecasting/backtest.py` replays each past release with only the data out at that moment. `forecasting/service.py` picks a
method on earlier months, then checks it once on the final block. See [EVALUATION.md](EVALUATION.md).

## Ask Research

Answers are built from database results, not generated freely. A validator then checks that every citation exists and every
number appears in the evidence. If not, the reply is “I couldn’t verify this in the available sources”. Document text is only
ever treated as text. An optional local model may reword an answer, and its wording passes the same validator or is dropped.

## Security

- Downloads use HTTPS and an allowlist of hosts. Redirects are checked too.
- API writes need a bearer token. Without a token of 16 characters or more, those routes are off.
- Uploads are limited in size and type. Macro workbooks are refused. CSV exports neutralise formulas.

## Add a data source

1. Add the host to `ALLOWED_HOSTS` in `ingestion/fetch.py`.
2. Write a function `(session, fetcher) -> dict` that stores documents and figures through `ingestion/importer.py`.
3. Register it in `ADAPTERS` in `ingestion/refresh.py` and in `SOURCES` in `ingestion/loader.py`.

One failing source never stops the others, and its last good data stays.

## ARTHANETRA Core adapter

ARTHANETRA Core was not available when this was built, so nothing here has been tested against it. The API is the
connection point:

| Core needs | Call |
|---|---|
| Industry list | `GET /v1/industries` |
| Company id from a name | `GET /v1/resolve?name=Jio&context=telecom` |
| Comparison | `GET /v1/industries/{code}/compare?peers=...&as_of=...` |
| Two years side by side | `GET /v1/industries/{code}/years?metric=...&month=9&earlier=2025&later=2026` |
| Every sector, two years | `GET /v1/sectors/years` |
| Operational forecast | `GET /v1/industries/{code}/forecast` |
| Cited answer | `POST /v1/ask` with `{"question": "..."}` |
| Frozen brief | `GET /v1/industries/{code}/report?format=zip` |

Store the entity `id`, not the name. Treat a missing value as unknown, never as zero. Do not feed forecasts from here into
price or trading logic.
