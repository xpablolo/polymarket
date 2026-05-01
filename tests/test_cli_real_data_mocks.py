from __future__ import annotations

from dataclasses import replace

import pm_sports.cli as cli
from pm_sports.config import load_effective_config


def test_real_data_smoke_test_uses_injected_mocks_no_internet(tmp_path, monkeypatch):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)

    class FakeGamma:
        def __init__(self, *args, **kwargs):
            pass

        def iter_active_events(self, *, limit: int, max_records: int):
            return [
                {
                    "id": "e1",
                    "slug": "premier-league",
                    "category": "sports",
                    "tags": [{"label": "Soccer"}],
                    "markets": [
                        {
                            "id": "m1",
                            "question": "Will Arsenal beat Chelsea?",
                            "slug": "arsenal-chelsea",
                            "outcomes": '["Yes", "No"]',
                            "clobTokenIds": '["t1", "t2"]',
                            "enableOrderBook": True,
                            "active": True,
                            "closed": False,
                        }
                    ],
                }
            ]

    class FakeCLOB:
        def __init__(self, *args, **kwargs):
            pass

        def get_order_book(self, token_id: str):
            return {"asset_id": token_id, "bids": [{"price": "0.4", "size": "10"}], "asks": [{"price": "0.5", "size": "20"}]}

    monkeypatch.setattr(cli, "PolymarketGammaClient", FakeGamma)
    monkeypatch.setattr(cli, "CLOBReadOnlyClient", FakeCLOB)

    output = cli.real_data_smoke_test(market_limit=20, orderbook_limit=2)

    assert "Real data smoke test" in output
    assert "markets_saved: 1" in output
    assert "tokens_queried: 2" in output
    assert "Safety: public Gamma/CLOB market-data endpoints only" in output
    assert (tmp_path / "processed" / "market_universe" / "latest.jsonl").exists()
    assert (tmp_path / "processed" / "orderbooks" / "latest.jsonl").exists()
    assert (tmp_path / "reports" / "market_quality_latest.md").exists()


def test_existing_smoke_test_is_mock_only(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("real client should not be constructed by smoke-test")

    monkeypatch.setattr(cli, "PolymarketGammaClient", explode)
    monkeypatch.setattr(cli, "CLOBReadOnlyClient", explode)

    assert "# Backtest Report" in cli.run_smoke_test()
