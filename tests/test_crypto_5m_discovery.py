from __future__ import annotations

import pytest

from pm_sports.research.crypto_5m.discovery import DiscoveryError, candidate_btc_5m_slugs, deterministic_btc_5m_slug, discover_btc_5m_window, normalize_btc_5m_window


class FakeGamma:
    def __init__(self, by_slug=None, fallback=None):
        self.by_slug = by_slug or {}
        self.fallback = fallback or []
        self.event_calls = []
        self.market_calls = []

    def get_event_by_slug(self, slug):
        self.event_calls.append(slug)
        return self.by_slug.get(("event", slug))

    def get_market_by_slug(self, slug):
        self.market_calls.append(slug)
        return self.by_slug.get(("market", slug))

    def list_active_events(self, *, limit=200):
        return self.fallback


def market(slug="btc-updown-5m-1000", outcomes='["Up","Down"]', token_ids='["UP","DOWN"]', **extra):
    row = {
        "slug": slug,
        "question": "Bitcoin Up or Down - 5 minutes?",
        "conditionId": "0xcond",
        "outcomes": outcomes,
        "clobTokenIds": token_ids,
        "startDate": 1000,
        "endDate": 1300,
        "active": True,
        "closed": False,
    }
    row.update(extra)
    return row


def test_deterministic_slug_current_previous_next():
    assert deterministic_btc_5m_slug(1249) == "btc-updown-5m-1200"
    assert candidate_btc_5m_slugs(1249) == ["btc-updown-5m-1200", "btc-updown-5m-900", "btc-updown-5m-1500"]


def test_discovers_current_event_slug_and_normalizes_json_lists():
    payload = {"slug": "btc-updown-5m-1200", "title": "BTC Up/Down 5m", "markets": [market("btc-updown-5m-1200", startDate=1200, endDate=1500)]}
    window = discover_btc_5m_window(1249, gamma_client=FakeGamma({("event", "btc-updown-5m-1200"): payload}))
    assert window.event_slug == "btc-updown-5m-1200"
    assert window.condition_id == "0xcond"
    assert window.up_token_id == "UP"
    assert window.down_token_id == "DOWN"
    assert window.start_ts == 1200
    assert window.end_ts == 1500


def test_reversed_outcome_order_maps_tokens_by_label_not_position_names():
    window = normalize_btc_5m_window(
        event={"slug": "btc-updown-5m-1000", "title": "BTC 5m"},
        market=market(outcomes=["Down", "Up"], token_ids=["DOWN_TOKEN", "UP_TOKEN"]),
        source_type="unit",
    )
    assert window.up_token_id == "UP_TOKEN"
    assert window.down_token_id == "DOWN_TOKEN"


def test_invalid_json_and_missing_mapping_fail_loudly():
    with pytest.raises(DiscoveryError, match="Invalid JSON"):
        normalize_btc_5m_window(event={"slug": "btc-updown-5m-1000"}, market=market(outcomes="not-json"), source_type="unit")
    with pytest.raises(DiscoveryError, match="Missing outcomes"):
        normalize_btc_5m_window(event={"slug": "btc-updown-5m-1000"}, market=market(outcomes=["Up"], token_ids=["UP"]), source_type="unit")


def test_missing_times_warn_and_infer_from_slug_and_duration_warning():
    window = normalize_btc_5m_window(
        event={"slug": "btc-updown-5m-1700000000"},
        market=market(slug="btc-updown-5m-1700000000", startDate="", endDate=""),
        source_type="unit",
    )
    assert window.start_ts == 1700000000
    assert window.end_ts == 1700000300
    assert any("inferred start_ts" in warning for warning in window.warnings)

    bad = normalize_btc_5m_window(
        event={"slug": "btc-updown-5m-1000"},
        market=market(startDate=1000, endDate=1400),
        source_type="unit",
    )
    assert any("duration" in warning for warning in bad.warnings)


def test_fallback_active_events_selects_nearest_window():
    older = {"slug": "btc-updown-5m-900", "title": "BTC", "markets": [market("btc-updown-5m-900", startDate=900, endDate=1200)]}
    newer = {"slug": "btc-updown-5m-1500", "title": "BTC", "markets": [market("btc-updown-5m-1500", startDate=1500, endDate=1800)]}
    window = discover_btc_5m_window(1410, gamma_client=FakeGamma(fallback=[older, newer]))
    assert window.market_slug == "btc-updown-5m-1500"
    assert window.source_type == "fallback_active_events"
