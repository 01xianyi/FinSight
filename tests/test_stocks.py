import json
import time
from unittest.mock import Mock

import pytest

from fin_report import report_orchestrator as reports
from fin_report import stock_search
from fin_report.llm_clients import get_llm_config
from fin_report.zhipu_service import RESULT_DIR, find_report_path, get_report_filename


@pytest.mark.parametrize("old_code,new_code", [("600519.SS", "600519.SH"), ("000858.SZ", "000858"), ("300750", "300750.SZ")])
def test_legacy_report_filename_aliases(old_code, new_code):
    path = RESULT_DIR / f"{old_code}_测试公司_analysis_report.md"
    path.write_text("legacy", encoding="utf-8")
    assert find_report_path(f"{new_code}_测试公司_stock_analysis.md") == path


def test_missing_api_keys_do_not_use_hardcoded_credentials(monkeypatch):
    monkeypatch.delenv("ZHIPU_API_KEY", raising=False)
    monkeypatch.delenv("ZHIPU_FALLBACK_API_KEY", raising=False)
    assert get_llm_config()["api_key"] == ""
    assert get_llm_config()["fallback_api_key"] == ""


def test_generation_runs_two_rounds_and_selects_higher_score(monkeypatch):
    data = {"generated_at": "2026-10-11 12:00:00", "cache_info": {}}
    monkeypatch.setattr(reports, "build_stock_data_bundle", lambda *args, **kwargs: data)
    a = Mock(model="deepseek-chat")
    b = Mock(model="deepseek-chat")
    judge = Mock(model="deepseek-chat")
    a.generate.side_effect = ["# A draft", "# A revised"]
    b.generate.side_effect = ["# B draft", "# B revised"]
    judge.generate.side_effect = [json.dumps({"total_score": score}) for score in (60, 70, 75, 90)]
    monkeypatch.setattr(reports, "get_generator_a_client", lambda: a)
    monkeypatch.setattr(reports, "get_generator_b_client", lambda: b)
    monkeypatch.setattr(reports, "get_judge_client", lambda: judge)
    result = reports.generate_debated_report("600519", "生成测试", "股票分析报告")
    assert a.generate.call_count + b.generate.call_count + judge.generate.call_count == 8
    assert result["winner"] == "generator_b"
    assert result["final_score"]["total_score"] == 90
    assert result["report"] == "# B revised"
    assert find_report_path(result["filename"]).read_text(encoding="utf-8") == "# B revised"


def test_failed_generators_produce_explicit_fallback(monkeypatch):
    monkeypatch.setattr(reports, "build_stock_data_bundle", lambda *args, **kwargs: {"generated_at": "2026-10-11", "cache_info": {}})
    failed = Mock(model="test")
    failed.generate.side_effect = RuntimeError("offline")
    for getter in ("get_generator_a_client", "get_generator_b_client", "get_judge_client"):
        monkeypatch.setattr(reports, getter, lambda: failed)
    result = reports.generate_debated_report("600519", "回退测试", "股票分析报告")
    assert result["winner"] == "structured_fallback"
    assert result["fallback_info"]["report_mode"] == "structured_fallback"


def test_stock_memory_cache_expires_and_utf8_disk_cache_is_read(monkeypatch, tmp_path):
    cache = tmp_path / "stock_list.json"
    cache.write_text(json.dumps({"ts": time.time(), "stocks": [{"代码": "sh600519", "名称": "贵州茅台", "pure_code": "600519", "market": "SH", "full_code": "600519.SH"}]}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(stock_search, "CACHE_FILE", cache)
    monkeypatch.setattr(stock_search, "_stock_loaded_at", 0)
    monkeypatch.setattr(stock_search, "_stock_df", stock_search.pd.DataFrame())
    assert stock_search.search_stocks("茅台")[0]["code"] == "600519.SH"


def test_report_type_filenames_are_readable():
    for report_type in ("股票分析报告", "前景分析", "风险预测", "行业市场分析"):
        filename = get_report_filename("600519.SH", "类型测试", report_type)
        assert find_report_path(filename).name == filename
