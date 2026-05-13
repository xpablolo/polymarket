# State Before Near-Certain Research

## Timestamp
- UTC: 20260502T172016Z
- Local timezone from environment: Europe/Madrid

## Git
- Repo initialized: yes
- Branch before near-certain branch switch: main
- Commit: 69324905b14b194af53dc54bfe1557d76cbb2bab

### Git status before near-certain work
```
## main
 M config/config.yaml
 M config/markets.yaml
 M src/pm_sports/cli.py
 M src/pm_sports/clients/polymarket_ws.py
 M src/pm_sports/config.py
 M src/pm_sports/data/loaders.py
 M src/pm_sports/data/market_universe.py
 M src/pm_sports/data/schemas.py
 M src/pm_sports/math/odds_math.py
 M src/pm_sports/research/external_fair_value.py
 M src/pm_sports/research/football_matching.py
 M src/pm_sports/research/football_odds_validation.py
?? data/examples/esports/
?? data/examples/polymarket_ws_market_mock.jsonl
?? data/examples/the_odds_api_esports_sports_mock.json
?? data/examples/the_odds_api_football_mock.json
?? data/manual_odds/esports_odds_template_20260502T154928Z.csv
?? data/manual_odds/football_candidate_review_approved_v1.csv
?? data/manual_odds/football_candidate_review_approved_v1.csv.meta.json
?? data/manual_odds/football_odds_real_manual_v1.csv
?? data/manual_odds/football_odds_template_20260501T175057Z.csv
?? data/manual_odds/football_odds_template_20260501T175057Z.csv.meta.json
?? data/manual_odds/football_positive_matches_review_approved_v1.csv
?? src/pm_sports/clients/odds_provider_base.py
?? src/pm_sports/clients/the_odds_api_client.py
?? src/pm_sports/config_secrets.py
?? src/pm_sports/data/football_market_parsing.py
?? src/pm_sports/data/websocket_store.py
?? src/pm_sports/research/consensus_fair_value_diagnostics.py
?? src/pm_sports/research/esports/
?? src/pm_sports/research/fair_probability.py
?? src/pm_sports/research/football_candidate_audit.py
?? src/pm_sports/research/football_candidate_logger.py
?? src/pm_sports/research/football_odds_provider_collection.py
?? src/pm_sports/research/football_odds_provider_coverage.py
?? src/pm_sports/research/football_provider_matching_diagnostics.py
?? src/pm_sports/research/lifecycle_token_selection.py
?? src/pm_sports/research/multi_league_expansion.py
?? src/pm_sports/research/multi_league_repeated_research.py
?? src/pm_sports/research/polymarket_ws_stream.py
?? src/pm_sports/research/provider_real_lifecycle.py
?? src/pm_sports/research/threshold_sensitivity.py
?? src/pm_sports/research/ws_candidate_lifecycle.py
?? src/pm_sports/research/ws_token_selection.py
?? tests/test_esports_discovery_fix.py
?? tests/test_esports_fair_value.py
?? tests/test_esports_market_parsing.py
?? tests/test_esports_matching.py
?? tests/test_esports_provider_auto.py
?? tests/test_esports_provider_discovery.py
?? tests/test_market_subtype_hardening.py
?? tests/test_multi_league_expansion.py
?? tests/test_multi_league_repeated_research.py
?? tests/test_phase_3c_candidate_qa.py
?? tests/test_phase_3d_candidate_logger.py
?? tests/test_phase_4a1_4a2_provider_dry_run.py
?? tests/test_phase_4a_odds_provider.py
?? tests/test_phase_4b_bookmaker_scoped_provider.py
?? tests/test_phase_4c_provider_matching_diagnostics.py
?? tests/test_phase_4d_matching_improvements.py
?? tests/test_phase_4e_polymarket_ws.py
?? tests/test_phase_4f_ws_reconciliation_lifecycle.py
?? tests/test_phase_4g1_staleness_preview.py
?? tests/test_phase_4g2_fair_probability.py
?? tests/test_phase_4g_provider_real_lifecycle.py
```

## Validation results
- Baseline test suite: `source .venv/bin/activate && python -m pytest` → PASS, 249 passed in 4.59s.
- Existing smoke test: `source .venv/bin/activate && PYTHONPATH=src python -m pm_sports.cli smoke-test` → PASS (existing mock/backtest-style smoke command; run only for freeze documentation, not part of near-certain feature).
- Attempted `smoke-test --mock`: not supported by existing CLI (Typer reported `No such option: --mock`).

## Completed phase summary
- Current project state includes research-only football/sports and esports pipelines.
- The Odds API football path exists with real read-only provider calls.
- Esports provider adapters/evaluation exist but are mock/stub/coverage-oriented depending on provider configuration.
- Existing repeated loops and websocket flows are read-only/research artifacts.
- No near-certain scanner exists at this freeze point.

## Last important commands/reports
- Baseline tests passed: 249 tests.
- Existing smoke-test command produced a backtest-style smoke report with config hash `44dffc52adbba617`.
- Existing git working tree was already dirty before near-certain work; do not treat those pre-existing changes as part of the near-certain feature.

## Relevant latest report paths
```

```

## Safety status
- New near-certain work must remain research-only/read-only.
- No real trading, no orders, no wallet/private keys, no authenticated Polymarket endpoints, no user websocket, no signing.
- Do not use PaperBroker, BacktestEngine, PaperTrade, live_paper_runner, forward paper, Telegram real, or external alerts for the near-certain feature.
- Do not modify .env or print secrets.
- Public Polymarket Gamma/CLOB reads and local reports only.
- No build and no commits unless explicitly requested.

## Branch/tag action
- Tag skipped because the working tree was already dirty before near-certain work.
- Branch action recorded separately after this document is created.

## Branch after freeze
- Current branch after freeze action: near-certain-research
- Tag: skipped due pre-existing dirty working tree.

## Latest report paths refresh
```
data/reports/esports/the_odds_api_esports_sports_20260502T171911Z.md.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T171911Z.csv.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T171911Z.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T171911Z.md
data/reports/esports/the_odds_api_esports_sports_20260502T171911Z.csv
data/reports/esports/the_odds_api_esports_sports_20260502T170715Z.md.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170715Z.csv.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170715Z.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170715Z.md
data/reports/esports/the_odds_api_esports_sports_20260502T170715Z.csv
data/reports/esports/the_odds_api_esports_sports_20260502T170714Z.md.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170714Z.csv.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170714Z.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170714Z.md
data/reports/esports/the_odds_api_esports_sports_20260502T170714Z.csv
data/reports/esports/the_odds_api_esports_sports_20260502T170612Z.md.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170612Z.csv.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170612Z.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170612Z.md
data/reports/esports/the_odds_api_esports_sports_20260502T170612Z.csv
data/reports/esports/the_odds_api_esports_sports_20260502T170233Z.md.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170233Z.csv.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170233Z.meta.json
data/reports/esports/the_odds_api_esports_sports_20260502T170233Z.md
data/reports/esports/the_odds_api_esports_sports_20260502T170233Z.csv
data/reports/esports/esports_provider_lifecycle_20260502T170218Z.md.meta.json
data/reports/esports/esports_provider_lifecycle_20260502T170218Z.csv.meta.json
data/reports/esports/esports_provider_lifecycle_20260502T170218Z.meta.json
data/reports/esports/esports_provider_lifecycle_20260502T170218Z.md
data/reports/esports/esports_provider_lifecycle_20260502T170218Z.csv
data/reports/esports/esports_fair_value_preview_20260502T170218Z.md.meta.json
data/reports/esports/esports_fair_value_preview_20260502T170218Z.csv.meta.json
data/reports/esports/esports_fair_value_preview_20260502T170218Z.meta.json
data/reports/esports/esports_fair_value_preview_20260502T170218Z.md
data/reports/esports/esports_fair_value_preview_20260502T170218Z.csv
data/reports/esports/esports_market_quality_20260502T170218Z.md.meta.json
data/reports/esports/esports_market_quality_20260502T170218Z.csv.meta.json
data/reports/esports/esports_market_quality_20260502T170218Z.meta.json
data/reports/esports/esports_market_quality_20260502T170218Z.md
data/reports/esports/esports_market_quality_20260502T170218Z.csv
```
