from pathlib import Path

from pm_sports.config import config_hash, load_effective_config


CONFIG_TEXT = """
app:
  data_dir: ./custom-data
  paper_mode: true
polymarket:
  gamma_base_url: https://gamma.example.test
  clob_base_url: https://clob.example.test
  clob_ws_url: wss://ws.example.test/ws/market
strategy:
  min_edge_net: 0.03
  max_spread: 0.07
  min_liquidity: 12.5
execution:
  initial_cash: 1234.0
  fee_rate_default: 0.01
  slippage_buffer: 0.002
  delay_seconds: 3
  strict_backtest: false
  allow_partial_fills: true
risk:
  max_notional_per_trade: 111.0
  max_position_per_market: 222.0
  max_total_exposure: 333.0
  allow_shorting: false
safety:
  live_trading_enabled: false
"""


def _write_config(root: Path, text: str = CONFIG_TEXT) -> None:
    (root / "config").mkdir()
    (root / "config" / "config.yaml").write_text(text)


def test_load_effective_config_uses_yaml_as_source_of_truth(tmp_path):
    _write_config(tmp_path)

    cfg = load_effective_config(project_root=tmp_path)

    assert cfg.initial_cash == 1234.0
    assert cfg.min_edge_net == 0.03
    assert cfg.max_spread == 0.07
    assert cfg.min_liquidity == 12.5
    assert cfg.fee_rate_default == 0.01
    assert cfg.max_notional_per_trade == 111.0
    assert cfg.max_position_per_market == 222.0
    assert cfg.max_total_exposure == 333.0
    assert cfg.paper_mode is True
    assert cfg.live_trading_enabled is False


def test_config_hash_is_stable_for_same_effective_config(tmp_path):
    _write_config(tmp_path)

    cfg1 = load_effective_config(project_root=tmp_path)
    cfg2 = load_effective_config(project_root=tmp_path)

    assert cfg1.config_hash == cfg2.config_hash
    assert config_hash({"b": 2, "a": 1}) == config_hash({"a": 1, "b": 2})


def test_env_defaults_do_not_override_yaml_unless_explicitly_supported(tmp_path, monkeypatch):
    _write_config(tmp_path)
    monkeypatch.setenv("PM_SPORTS_INITIAL_CASH", "999999")

    cfg = load_effective_config(project_root=tmp_path)

    assert cfg.initial_cash == 1234.0
    assert "PM_SPORTS_INITIAL_CASH" not in cfg.env_overrides

    monkeypatch.setenv("PM_SPORTS_DATA_DIR", "./env-data")
    overridden = load_effective_config(project_root=tmp_path)

    assert overridden.data_dir == Path("env-data")
    assert overridden.initial_cash == 1234.0
    assert overridden.env_overrides == {"PM_SPORTS_DATA_DIR": "./env-data"}
