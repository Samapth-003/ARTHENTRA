# What works, what is partial, what is blocked

Checked on 29 December 2026 (India time). Rows about 60 sectors and 5,930 companies describe the full edition. The public
edition leaves out `data/private`, see the [README](../README.md).

## Working

| Feature | How it was checked |
|---|---|
| TRAI November 2026 reference figures: shares, net additions, growth, both totals | Tests compare the database with the printed figures |
| 23 December 2026 cutoff hides the 24 December release | Tests, API and browser |
| Company names, misspellings and unclear names | Tests and browser |
| Comparison by shared period, separate leaders, missing companies, definition breaks | Tests and browser |
| Forecast tests on past releases, held-out block, held-out company, ranges, withheld forecasts | Tests and [EVALUATION.md](EVALUATION.md) |
| Forecasts stored as issued and scored later | Tested by replaying the November release |
| Ask Research with citations, refusals and “couldn’t verify” | Tests and browser |
| Briefs in PDF, CSV and Markdown, and a repeatable snapshot | Tests and browser |
| Live check for new TRAI and ports releases | Run against the real sites; no newer release existed |
| Imports, review queue, corrections, audit log, admin token | Tests |
| New sector and companies by import, one company listed on NSE and BSE | Tests with fictional companies |
| 5,930 listed companies: 3,258 on NSE (issuer files of 27 December 2026) and the rest on BSE only (AMFI list for June 2026) | Tests check symbols and joins to existing companies |
| 60-sector menu, each sector with companies and at least two reported figures | Tests and browser |
| Sector placement with evidence. “Verified” needs an industry stated by NSE that fits; the rest stay in review | Tests |
| Official industry for listed companies | NSE states one for 750. The rest show “Not stated”, never a guess |
| Exchange lists and press tables stay out of Git, and the platform runs without them | Tests run on a copy without the folder |
| Year-to-year comparison for companies, one sector and all 60 sectors | Tests and browser. Worked-out 2025 revenue for TCS and Adani Enterprises is within 0.5% of what they published in 2025 |
| Dark theme on every page, with chart colours checked for colour-blind readers | Browser on desktop and phone widths |
| Listed companies page with search, sector and board filters | Tests and browser |
| SQLite and PostgreSQL 16 | The same figures from both |
| Clean install on Linux | Run from the source ZIP |
| Windows, with Python 3.11 and 3.13 | All tests and the installing part of `run.ps1` run on GitHub's Windows computers |
| Pages stay on the last full quarter while the first companies report a new one | Tests with an invented December 2026 figure |
| A newer version updates an existing database and keeps corrections | Tests |
| Busy ports, a failed refresh round and a console without the rupee sign do not stop it without an explanation | Tests |

## Partial

| Feature | What is missing |
|---|---|
| PSU banks | Deposits, advances and growth for all 12. Bad-loan and capital ratios for only 3, so no combined score |
| Hospitals, food, real estate | Mostly one or two quarters, largely from press reports, so no forecasts |
| Telecom finance | ARPU for Jio, Airtel and Vi only. No margins, network spending or service quality |
| Management statements | Two attributed quotations |
| The 60 sectors | 1,138 companies have figures, for one quarter (September 2026), mostly from one press digest that was not checked against each company's filing. Smaller companies have none |
| Large companies without a figure | One results page (11 November) could not be read. Among the 500 largest, 26 have no figure, including Tata Motors (commercial vehicles), Indian Hotels, Adani Energy Solutions, Gujarat Gas and Hindustan Copper |
| Rounded figures | ICICI Bank, Kotak Mahindra Bank, Karur Vysya Bank, Tata Power, Power Grid and Siemens Energy come from a broker summary rounded to ₹100 crore |
| Sector placements | 3,164 of 4,024 rest on a word in the company name or on main business and wait for review. Some will be wrong. A further 2,341 listed companies fit no sector yet |
| Sector-specific measures | Oil, vehicle makers and aviation have some. Most new sectors have only revenue, growth, profit and margin |
| Unlisted companies | Only those named by the TRAI, RBI and ports sources or added by hand. There is no open register to read them from |
| Developments | 12 hand-checked events. There is no automatic news feed |
| Meaning-based search | A local method works and was measured. MiniLM with FAISS is written but has not been run |
| Local chat model | The checks around it are tested with a stand-in. No real model was run |
| Docker | The files are written but the image has not been built |
| Year-to-year revenue | One pair of quarters only: July to September 2025 and 2026. The 2025 figure is worked out from the 2026 figure and the growth rate in the same source, so it can differ slightly from the filing. Publishers also count revenue differently: UltraTech is 1.2% below its published 2025 figure. Net profit has no earlier year |
| Unusual changes | 41 companies with a fall of more than 50% or a rise of more than 100% are marked and left out of sector totals. Some are real, some follow a demerger, as with India Glycols |

## Blocked

| Feature | Why | What unblocks it |
|---|---|---|
| BSE's own issuer file | BSE offers no open file. The AMFI list fills the gap but does not state the board or industry | Download it from BSE and use `import-exchange` |
| Automatic company filings | NSE and Screener terms forbid automated collection; BSE refuses it | A licensed data feed |
| Market prices | Needs a licensed feed | Pages say “No direct listed quote” or “Listing not verified yet” |
| Testing whether news improves forecasts | Needs about 200 dated events | More history |
| ARTHANETRA Core connection | Core was not available | See the adapter in [ARCHITECTURE.md](ARCHITECTURE.md) |

## Known limits

- 255 table readings wait in the review queue, mostly from scanned TRAI pages and older port reports. Rejected tables are
  not used. August and September 2020 are missing for telecom.
- Major-port figures are provisional and may be revised.
- Bank thresholds in the combined view are a draft and need review by a banking expert.
- Total company coverage is unknown. This is not a list of every company in India.
