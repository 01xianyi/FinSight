import json
import os
from unittest.mock import patch

import pytest

import app as web
from fin_report import zhipu_service


@pytest.fixture
def report_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "RESULT_DIR", tmp_path)
    monkeypatch.setattr(zhipu_service, "RESULT_DIR", tmp_path)
    return tmp_path


def test_library_deduplicates_aliases_and_exposes_report_quality(logged_in, report_directory):
    old = report_directory / "600519_贵州茅台_analysis_report.md"
    latest = report_directory / "600519.SH_贵州茅台_stock_analysis.md"
    risk = report_directory / "600519.SH_贵州茅台_risk_forecast.md"
    old.write_text("# Old", encoding="utf-8")
    latest.write_text("# Latest analysis", encoding="utf-8")
    risk.write_text("# 回退报告\n公开数据摘要", encoding="utf-8")
    (report_directory / "notes.md").write_text("not a report", encoding="utf-8")
    for timestamp, path in enumerate((old, latest, risk), start=1000):
        os.utime(path, (timestamp, timestamp))
    metadata_dir = report_directory / "metadata"
    metadata_dir.mkdir()
    (metadata_dir / (latest.stem + ".json")).write_text(json.dumps({
        "winner": "generator_b", "scores": {"draft_b_v2": {"total_score": 86}}
    }), encoding="utf-8")

    reports = logged_in.get("/api/reports").get_json()["reports"]
    assert [report["filename"] for report in reports] == [risk.name, latest.name]
    assert reports[0]["report_type"] == "风险预测"
    assert reports[0]["report_mode"] == "structured_fallback"
    assert reports[1]["stock_name"] == "贵州茅台"
    assert reports[1]["characters"] == len("# Latest analysis")
    assert reports[1]["score"] == 86


def test_delete_report_requires_login(client):
    response = client.delete("/api/reports/600519.SH_贵州茅台_stock_analysis.md")
    assert response.status_code == 401


def test_delete_report_removes_history_aliases_and_metadata(logged_in, report_directory):
    aliases = [
        "600519_贵州茅台_analysis_report.md",
        "600519.SH_贵州茅台_stock_analysis.md",
    ]
    for filename in aliases:
        (report_directory / filename).write_text("# 贵州茅台\n", encoding="utf-8")

    risk = report_directory / "600519.SH_贵州茅台_risk_forecast.md"
    risk.write_text("# 风险预测\n", encoding="utf-8")
    metadata_dir = report_directory / "metadata"
    metadata_dir.mkdir()
    for filename in aliases + [risk.name]:
        (metadata_dir / (filename.removesuffix(".md") + ".json")).write_text("{}", encoding="utf-8")

    response = logged_in.delete("/api/reports/" + aliases[-1])

    assert response.status_code == 200
    assert set(response.get_json()["deleted"]) == set(aliases)
    assert all(not (report_directory / filename).exists() for filename in aliases)
    assert all(not (metadata_dir / (filename.removesuffix(".md") + ".json")).exists() for filename in aliases)
    assert risk.exists()
    reports = logged_in.get("/api/reports").get_json()["reports"]
    assert [report["filename"] for report in reports] == [risk.name]
    assert (metadata_dir / (risk.stem + ".json")).exists()


@pytest.mark.parametrize("report_type,slug", [
    ("前景分析", "prospect_analysis"),
    ("风险预测", "risk_forecast"),
    ("行业市场分析", "industry_market"),
])
def test_both_question_routes_use_selected_report(logged_in, report_directory, report_type, slug):
    report = report_directory / f"600519.SH_贵州茅台_{slug}.md"
    content = f"# {report_type}\nThis is the selected report."
    report.write_text(content, encoding="utf-8")
    (report_directory / "600519.SH_贵州茅台_stock_analysis.md").write_text("Wrong report", encoding="utf-8")
    payload = {"stock_code": "600519", "stock_name": "贵州茅台", "report_type": report_type, "question": "结论如何？"}
    answer = {"answer": "Answer based on selected report", "used_report": True, "source": "test"}
    with patch.object(web, "answer_user_question", return_value=answer) as mocked:
        for endpoint in ("/ask_question", "/ask_question_stream"):
            response = logged_in.post(endpoint, json=payload)
            assert response.status_code == 200
            assert "Answer based on selected report" in response.get_data(as_text=True)
            assert mocked.call_args.kwargs["report_filename"] == report.name
            assert mocked.call_args.kwargs["report_content"] == content


def test_snapshot_reuses_history_and_refreshes_on_request(logged_in, monkeypatch, tmp_path):
    monkeypatch.setattr(web, "CACHE_DIR", tmp_path)
    cached = {"records": [{"日期": "2026-10-08", "收盘": 1400}], "summary": {"end_date": "2026-10-08"}}
    refreshed = {"records": [{"日期": "2026-10-09", "收盘": 1410}], "summary": {"end_date": "2026-10-09"}}
    (tmp_path / "600519.json").write_text(json.dumps({
        "history": cached, "spot": {"最新价": 1400}, "financial": {"latest": {"毛利率": 90}},
        "generated_at": "2026-10-08 16:00:00"
    }), encoding="utf-8")
    with patch.object(web, "fetch_stock_history", return_value=refreshed) as fetch:
        snapshot = logged_in.get("/api/stock_snapshot?code=600519.SH").get_json()
        fetch.assert_not_called()
        assert snapshot["history"] == cached
        assert snapshot["financial"]["毛利率"] == 90
        assert snapshot["price_date"] == "2026-10-08"
        snapshot = logged_in.get("/api/stock_snapshot?code=600519.SH&refresh=1").get_json()
        fetch.assert_called_once_with("600519.SH")
        assert snapshot["history"] == refreshed
        assert snapshot["price_date"] == "2026-10-09"


def test_snapshot_invalid_code_never_fetches(logged_in):
    with patch.object(web, "fetch_stock_history") as fetch:
        assert logged_in.get("/api/stock_snapshot?code=../600519").status_code == 400
        fetch.assert_not_called()


def test_snapshot_missing_metrics_are_valid_browser_json(logged_in, monkeypatch, tmp_path):
    monkeypatch.setattr(web, "CACHE_DIR", tmp_path)
    (tmp_path / "600519.json").write_text(json.dumps({
        "financial": {"latest": {"ROE": float("nan"), "ratio": float("inf")}}
    }), encoding="utf-8")
    history = {"records": [{"收盘": 1410, "涨跌幅": float("nan")}], "summary": {}}
    with patch.object(web, "fetch_stock_history", return_value=history):
        response = logged_in.get("/api/stock_snapshot?code=600519.SH")
    snapshot = json.loads(response.get_data(as_text=True), parse_constant=lambda token: pytest.fail(f"Invalid JSON: {token}"))
    assert snapshot["financial"] == {"ROE": None, "ratio": None}
    assert snapshot["history"]["records"][0]["涨跌幅"] is None
