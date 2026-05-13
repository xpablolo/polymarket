# Polymarket Sports & Crypto Research

Research-only Python toolkit for studying public Polymarket sports/crypto markets, external odds, order-book behavior, and forward paper simulations.

> **Hard safety boundary:** this repository is for research, diagnostics, backtests, and paper simulations only. It does **not** contain wallet code, private-key handling, authenticated trading, real order placement, broker integration, or live execution claims.

## Motivation

The project exists to answer a simple but important research question: can public market data reveal repeatable market microstructure patterns worth studying before any real execution is even considered?

Current research lines include:

1. **BTC 5-minute Up/Down overreaction monitor**
   - Discovers BTC 5m Polymarket windows.
   - Captures Chainlink BTC/USD open price (`K` / price-to-beat).
   - Tracks early-window Polymarket order books.
   - Detects first-minute overreaction thresholds.
   - Runs paper-only normalization exits using ask-based entry and bid-based exit.
   - Shows a local live dashboard for monitoring one selected paper strategy plus research comparisons.

2. **Sports market research**
   - Public Gamma/CLOB market discovery.
   - Football market matching against external odds snapshots.
   - Market-quality, fair-value, and candidate diagnostics.

3. **Near-certain and smart-wallet research**
   - Offline/public-data scanners and reports.
   - No private endpoints and no execution layer.

The point is to build a reproducible research base that can be continued from multiple machines without losing structure, assumptions, or safety constraints.

## What this is not

This is **not** a trading bot.

- No wallet.
- No private keys.
- No authentication for Polymarket trading.
- No order signing.
- No real orders.
- No broker integration.
- No PnL claims from real execution.

Paper simulations are intentionally conservative:

- Paper entries use the **top ask**.
- Paper exits and marks use the **top bid**.
- $100 notional is simulated only when top ask size is enough.
- Rejected paper signals are tracked separately and not counted as filled trades.

## Repository structure

```text
polymarket_sports_research/
├── config/
│   ├── config.yaml          # Main runtime config and safety flags
│   ├── markets.yaml         # Market universe filters / notes
│   ├── strategies.yaml      # Strategy and paper-risk defaults
│   ├── logging.yaml         # Logging config template
│   └── default.yaml         # Legacy scaffold defaults
│
├── data/
│   ├── examples/            # Small committed fixtures/examples
│   ├── manual_odds/         # Small curated/manual odds inputs
│   ├── raw/                 # Generated public data, ignored except .gitkeep
│   ├── processed/           # Generated processed data, ignored except .gitkeep
│   ├── reports/             # Generated reports/dashboards/state, ignored except .gitkeep
│   ├── cache/               # Local cache, ignored except .gitkeep
│   ├── interim/             # Local intermediate files, ignored except .gitkeep
│   ├── paper_trades/        # Local paper outputs, ignored except .gitkeep
│   └── parquet/             # Local parquet outputs, ignored except .gitkeep
│
├── docs/                    # Research notes and project snapshots
├── notebooks/               # Exploratory notebooks
├── scripts/                 # CLI wrappers and live monitors
├── src/pm_sports/
│   ├── backtesting/         # Backtest engine and metrics
│   ├── clients/             # Public-data clients: Gamma/CLOB/RTDS/odds mocks
│   ├── dashboard/           # Dashboard helpers
│   ├── data/                # Loaders, schemas, market universe tools
│   ├── execution/           # Paper broker/fill/risk primitives only
│   ├── math/                # Odds/probability helpers
│   ├── models/              # Model-facing package paths / re-exports
│   ├── paper/               # Paper runner/logger/report extension points
│   ├── research/
│   │   ├── crypto_5m/       # BTC 5m Up/Down overreaction research module
│   │   ├── esports/         # Esports market research
│   │   ├── near_certain/    # Near-certain scanner/reporting research
│   │   └── smart_wallets/   # Public-data smart-wallet research
│   ├── strategies/          # Fair-value/no-arb/research strategy skeletons
│   ├── cli.py               # Main Typer CLI
│   ├── config.py            # Effective config loading
│   └── storage.py           # DuckDB/Parquet with JSONL fallback
│
└── tests/                   # Offline unit/integration tests
```

## Main BTC 5m research module

Location:

```text
src/pm_sports/research/crypto_5m/
```

Key files:

```text
discovery.py       # Finds current/next BTC 5m Up/Down markets
orderbook.py       # Fetches and normalizes CLOB book snapshots
rtds.py            # Reads Polymarket RTDS BTC feeds
k_capture.py       # Reliable Chainlink open-price capture per 5m window
price_to_beat.py   # K / price-to-beat helpers
overreaction.py    # Early overreaction detector and signal schema
paper.py           # Paper-only signal fills, positions, normalization exits, summaries
diagnostics.py     # Early-window extremes, near misses, threshold sweeps
store.py           # CSV/JSONL artifact writing
reports.py         # Summary/report helpers
schemas.py         # Dataclasses and shared types
```

Primary live monitor:

```bash
PYTHONPATH=src python3 scripts/watch_crypto_5m_overreaction_live.py
```

By default, the live monitor is still research-only and paper-only. It can host a local dashboard and write local artifacts under `data/reports/crypto_5m/overreaction/...`.

Useful explicit run:

```bash
PYTHONPATH=src python3 scripts/watch_crypto_5m_overreaction_live.py \
  --duration-minutes 30 \
  --refresh-seconds 1 \
  --poll-orderbook-seconds 1 \
  --output-dir data/reports/crypto_5m/overreaction/live_watch
```

Observer / replay-oriented runner:

```bash
PYTHONPATH=src python3 scripts/run_crypto_5m_overreaction_observer.py \
  --duration-minutes 15 \
  --output-dir data/reports/crypto_5m/overreaction/smoke \
  --poll-orderbook-seconds 1 \
  --use-rtds \
  --debug
```

Replay an existing run:

```bash
PYTHONPATH=src python3 scripts/run_crypto_5m_overreaction_observer.py \
  --analyze-existing-run data/reports/crypto_5m/overreaction/smoke \
  --debug
```

## Local dashboard behavior

The BTC 5m live monitor can generate:

- `dashboard_local_live.html` — self-contained local live dashboard.
- `dashboard.html` — optional server-style dashboard.
- `live_state.json` — current machine-readable state.
- `report_local.html` — self-contained final report.
- `paper_trades.csv` — paper positions and exits.
- `paper_strategy_exit_summary.csv` — strategy/exit-policy summary.
- `paper_exit_summary.json` — summary JSON.

These are generated artifacts and are intentionally ignored by Git.

The dashboard separates two concepts:

- **Live Simulation Mode:** one selected paper strategy and exit policy, shown like a live cockpit.
- **Research Mode:** counterfactual comparison of thresholds and exit policies. These are not simultaneous real trades.

## Setup on a new computer

```bash
git clone <repo-url>
cd polymarket_sports_research
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Optional editable install:

```bash
python3 -m pip install -e .
```

Environment file:

```bash
cp .env.example .env
```

Only add read-only provider keys if needed, for example external odds-provider research. Never commit `.env`.

## Common commands

Run all tests:

```bash
python3 -m pytest
```

Run the BTC 5m suite:

```bash
python3 -m pytest \
  tests/test_crypto_5m_discovery.py \
  tests/test_crypto_5m_orderbook.py \
  tests/test_crypto_5m_price_to_beat.py \
  tests/test_crypto_5m_overreaction.py \
  tests/test_crypto_5m_diagnostics.py \
  tests/test_crypto_5m_k_capture.py \
  tests/test_crypto_5m_paper.py \
  tests/test_crypto_5m_live_watch.py
```

Run CLI smoke test:

```bash
PYTHONPATH=src python3 -m pm_sports.cli smoke-test
```

Collect public/read-only market data:

```bash
PYTHONPATH=src python3 -m pm_sports.cli collect-markets \
  --sports-only \
  --football-only \
  --market-limit 100
```

Collect public/read-only order books:

```bash
PYTHONPATH=src python3 -m pm_sports.cli collect-orderbooks \
  --sports-only \
  --football-only \
  --market-limit 100 \
  --orderbook-limit 50
```

Generate market quality report:

```bash
PYTHONPATH=src python3 -m pm_sports.cli market-quality
```

Run a bounded public/read-only real-data smoke test:

```bash
PYTHONPATH=src python3 -m pm_sports.cli real-data-smoke-test --market-limit 50 --orderbook-limit 10
```

## Collaboration across multiple computers

Recommended workflow:

```bash
git status
git pull --rebase origin <branch>
# work locally
git status
python3 -m pytest tests/test_crypto_5m_live_watch.py  # or the relevant suite
git add <files>
git commit -m "type: short description"
git push origin <branch>
```

Use conventional commit style, for example:

```text
docs: expand project readme
feat: add btc 5m k-capture diagnostics
fix: correct paper fill rejection summary
chore: update git ignore rules
```

Do not commit:

- `.env` or secrets.
- `.venv/`.
- `data/raw/`, `data/processed/`, `data/reports/`, `data/cache/` outputs.
- Live dashboard state from one machine.
- Large generated snapshots unless intentionally curated as fixtures.

If a generated artifact is useful for future research, reduce it to a small fixture under `data/examples/` or document it under `docs/` instead of committing full raw runs.

## Data policy

Committed data should be small, reproducible, and safe:

- Good to commit: fixtures, mock responses, small curated CSV examples, documentation.
- Usually not commit: full raw public-data dumps, live snapshots, local reports, dashboard state, cache files.
- Never commit: private keys, API keys, auth tokens, wallet material.

This keeps the repo cloneable from several machines without moving gigabytes of local runtime data.

## Safety checks before pushing

Before pushing from any computer:

```bash
git status --short
git diff --cached --stat
git ls-files .env .env.*
```

The last command should not show local secret files, except `.env.example` if intentionally tracked.

Optional local scan for suspicious secret names:

```bash
grep -RIn --exclude-dir=.git --exclude-dir=.venv \
  -E "(PRIVATE_KEY|SECRET|API_KEY|AUTH_TOKEN|WALLET|MNEMONIC)" .
```

Review any matches before committing. Some matches are expected in documentation/tests, but secrets themselves should never appear.

## Current safety status

The project is designed to stay inside the research boundary:

- Public Gamma/CLOB/RTDS endpoints for market data.
- Read-only external odds-provider support.
- Paper-only simulations with explicit fillability checks.
- Local reports/dashboards ignored by Git.
- `.env` ignored; `.env.example` is the only environment template intended for Git.

## Next research steps

Near-term useful directions:

1. Accumulate more BTC 5m forward paper data across sessions.
2. Separate clean fillable signals from rejected/unclean observations.
3. Compare normalization exit policies without treating counterfactual exits as simultaneous trades.
4. Improve data-quality annotations around K capture, stale feeds, and order-book gaps.
5. Only after enough forward evidence exists, consider a separate fair-value research module — still paper-only.
