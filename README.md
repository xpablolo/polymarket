# Polymarket Sports Research

Professional Python 3.11+ scaffold for **research, backtesting, and paper trading only** around sports/football markets on Polymarket.

> **Safety line:** this project does **not** implement real trading, order signing, wallets, private keys, authenticated endpoints, or `.env` secrets. Everything under `execution/` and `paper/` is mock-safe/paper-only.

## What this is

- Public Gamma sports/events/markets collection scaffolding.
- Public CLOB orderbook client helpers for read-only market data.
- External odds comparison and simple fair-value strategies.
- Paper broker, risk checks, fill models, fees/slippage, and backtesting.
- Research modules/notebooks for calibration, CLV, event studies, and market quality.
- Storage facade with DuckDB/Parquet orientation and dependency-light JSONL fallback for tests/smoke.

## Quick start

No install is required for tests/smoke when running from the repo root because `pyproject.toml` configures `pythonpath = ["src"]` for pytest and the CLI can use `PYTHONPATH=src`.

```bash
python3 -m pip install -r requirements.txt  # optional/full runtime deps
python3 -m pytest
PYTHONPATH=src python3 -m pm_sports.cli smoke-test
```

## CLI commands

All data commands are **public/read-only market data**. They use unauthenticated Gamma/CLOB endpoints only: no wallet, no private keys, no API keys, no order signing, no real orders, and no live paper-trading loop. `config/config.yaml` remains the source of truth and must keep `paper_mode: true` plus `live_trading_enabled: false`.

```bash
# mock-only; no internet
PYTHONPATH=src python3 -m pm_sports.cli smoke-test

# public Gamma market/event data -> data/raw + data/processed + .meta.json sidecars
PYTHONPATH=src python3 -m pm_sports.cli collect-markets \
  --sports-only \
  --football-only \
  --market-limit 100 \
  --min-liquidity 0 \
  --min-volume-24h 0

# public CLOB GET /book snapshots for stored market universe -> data/raw + data/processed + .meta.json sidecars
PYTHONPATH=src python3 -m pm_sports.cli collect-orderbooks \
  --sports-only \
  --football-only \
  --market-limit 100 \
  --orderbook-limit 50 \
  --min-liquidity 0 \
  --min-volume-24h 0

# quality CSV/Markdown from latest stored universe/orderbooks -> data/reports + .meta.json for CSV artifacts
PYTHONPATH=src python3 -m pm_sports.cli market-quality

# bounded public/read-only end-to-end smoke
PYTHONPATH=src python3 -m pm_sports.cli real-data-smoke-test --market-limit 50 --orderbook-limit 10

# other safe mock/report commands
PYTHONPATH=src python3 -m pm_sports.cli backtest
PYTHONPATH=src python3 -m pm_sports.cli report
PYTHONPATH=src python3 -m pm_sports.cli paper
```

Notes:

- There is no live collection mode or live flag. Collection is always public/read-only market data; `--dry-run` only prints what would happen.
- `--sports-only`, `--football-only`, `--market-limit`, `--orderbook-limit`, `--min-liquidity`, and `--min-volume-24h` override only the current run's effective config and are recorded in artifact sidecars.
- Script wrappers exist under `scripts/` for the same flows, but the canonical documented interface is `python3 -m pm_sports.cli ...`.

## Project structure

```text
config/
  config.yaml            Single source of truth for runtime config, risk, fills, and safety flags
  markets.yaml           Market universe filters and collection notes
  strategies.yaml        Strategy/paper-risk defaults
  logging.yaml           Stdlib logging config template
  default.yaml           Legacy scaffold defaults kept for compatibility

data/
  raw/ interim/ processed/ paper_trades/ reports/  # .gitkeep only; outputs ignored

notebooks/
  01_market_universe.ipynb
  02_odds_calibration.ipynb
  02_orderbook_quality.ipynb
  03_external_fair_value.ipynb
  03_strategy_backtest.ipynb
  04_calibration_alpha.ipynb
  04_event_study.ipynb
  05_paper_results.ipynb
  05_paper_trading_report.ipynb

src/pm_sports/
  cli.py settings.py logging_utils.py
  clients/               Gamma/CLOB/WS/odds clients and mocks
  data/                  Requested data package paths; reuses core schemas/storage
  models/                Requested model package paths; re-exports existing math modules
  execution/             Paper broker, fill models, fees, slippage, risk
  strategies/            Fair value, no-arb, calibration/event/MM skeletons
  backtesting/           Engine, metrics, P&L, replay, reports
  paper/                 Paper runner/logger/report extension points
  research/              Calibration, CLV, event study, market quality helpers

tests/                   Core tests plus exact requested test filenames
```


## Reproducible config

`config/config.yaml` is the runtime source of truth. `pm_sports.config.load_effective_config()` loads it, applies only the explicit legacy environment overrides (`PM_SPORTS_DATA_DIR`, `PM_SPORTS_GAMMA_BASE_URL`, `PM_SPORTS_CLOB_BASE_URL`, `PM_SPORTS_CLOB_WS_URL`), and produces a stable `config_hash`.

Backtest and smoke reports print the effective config and hash so a run can be reproduced later. Safety flags must remain paper-only: `paper_mode: true` and `live_trading_enabled: false`.

## Storage

`pm_sports.storage.Storage` exposes:

- `save_markets` / `load_markets`
- `save_orderbooks` / `load_orderbooks`
- `save_external_odds` / `load_external_odds`
- `save_signals` / `load_signals`
- `save_trades` / `load_trades`
- `connect` and `query` for DuckDB users

With `duckdb` installed it writes Parquet files through DuckDB. In a minimal environment it writes JSONL fallback files so tests and smoke can still run.

## Official Polymarket docs referenced by the scaffold

- [API introduction](https://docs.polymarket.com/api-reference/introduction)
- [Fetching data quickstart](https://docs.polymarket.com/quickstart/fetching-data)
- [List markets](https://docs.polymarket.com/api-reference/markets/list-markets)
- [Get order book](https://docs.polymarket.com/api-reference/market-data/get-order-book)
- [Trading/orderbook data](https://docs.polymarket.com/trading/orderbook)
- [Markets/events concepts](https://docs.polymarket.com/concepts/markets-events)

## TODOs

- Choose target sports/leagues and harden Gamma tag/league mapping.
- Add deterministic historical replay fixtures from public snapshots only if they preserve the no-real-trading boundary.
- Replace mock external odds with licensed provider exports or curated CSV snapshots.
- Expand event-impact models for injuries/news/kickoff while preserving the no-real-trading boundary.
