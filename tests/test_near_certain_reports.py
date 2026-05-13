import json

from pm_sports.config import load_effective_config
from pm_sports.research.near_certain.near_certain_reports import write_near_certain_reports


def test_report_generated_and_metadata_has_no_secrets(tmp_path):
    cfg = load_effective_config()
    row = {"question":"Q","outcome":"Yes","market_id":"m","token_id":"t","best_ask":0.98,"net_return_if_correct":0.01,"confidence_score":80,"recommendation":"HIGH_CONFIDENCE_RESEARCH"}
    paths = write_near_certain_reports(rows=[row], rejected_rows=[], meta={"metrics":{"candidates":1},"parameters":{}}, config=cfg, data_dir=tmp_path)
    assert paths["csv"].exists()
    assert paths["md"].exists()
    meta = json.loads(paths["meta_json"].read_text())
    blob = json.dumps(meta).lower()
    assert "secret" not in blob
    assert "api_key" not in blob
