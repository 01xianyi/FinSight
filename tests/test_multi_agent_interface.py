import json
import os
import threading
import time
from unittest.mock import patch

import pytest
from sqlalchemy import inspect, text

import app as web
from fin_report.zhipu_service import RESULT_DIR


@pytest.mark.parametrize("method,path", [
    ("get", "/read_report/600519_贵州茅台_stock_analysis.md"),
    ("get", "/report_status/unknown"),
    ("get", "/task_status/unknown"),
    ("get", "/api/search_stocks?q=600519"),
    ("get", "/api/reports"),
    ("get", "/api/stock_snapshot?code=600519.SH"),
    ("post", "/generate_report"),
    ("post", "/generate_report_stream"),
    ("post", "/ask_question"),
    ("post", "/ask_question_stream"),
])
def test_protected_routes_require_login(client, method, path):
    assert getattr(client, method)(path).status_code == 401


def test_login_and_task_ownership(logged_in):
    with web.app.app_context():
        owner = web.User.query.filter_by(username="demo").one()
        web.db.session.add_all([
            web.Task(id="owned", user_id=owner.id, status="评审中", result=json.dumps({"progress": {"step": "judge_round_1"}})),
            web.Task(id="other", user_id=owner.id + 1, status="完成"),
            web.Task(id="legacy", status="完成"),
        ])
        web.db.session.commit()
    assert logged_in.get("/chat").status_code == 200
    data = logged_in.get("/report_status/owned").get_json()
    assert data["stage"] == "评审中"
    assert data["progress"]["step"] == "judge_round_1"
    for task_id in ("other", "legacy", "missing"):
        for endpoint in ("report_status", "task_status"):
            assert logged_in.get(f"/{endpoint}/{task_id}").status_code == 404


def test_legacy_schema_migration_and_interrupted_tasks(logged_in):
    with web.app.app_context():
        web.db.session.execute(text("DROP TABLE task"))
        web.db.session.execute(text("CREATE TABLE task (id VARCHAR(36) PRIMARY KEY, status VARCHAR(20) NOT NULL, result TEXT, created_at DATETIME)"))
        web.db.session.execute(text("INSERT INTO task (id, status) VALUES ('pending', '评审中'), ('finished', '完成')"))
        web.db.session.commit()
        web.initialize_database()
        assert "user_id" in {c["name"] for c in inspect(web.db.engine).get_columns("task")}
        pending = web.db.session.get(web.Task, "pending")
        assert pending.status == "失败"
        assert "重启" in json.loads(pending.result)["error"]
        assert web.db.session.get(web.Task, "finished").status == "完成"
    assert logged_in.get("/chat").status_code == 200


def test_report_aliases_used_by_read_and_both_question_routes(logged_in):
    report = RESULT_DIR / "600519_贵州茅台_stock_analysis.md"
    report.write_text("# Report\nExisting analysis", encoding="utf-8")
    payload = {"stock_code": "600519.SH", "stock_name": "贵州茅台", "question": "估值如何？"}
    data = logged_in.get("/read_report/600519.SH_贵州茅台_stock_analysis.md").get_json()
    assert data["filename"] == report.name
    assert "Existing analysis" in data["full_content"]
    answer = {"answer": "mock answer", "used_report": True, "source": "test"}
    with patch.object(web, "answer_user_question", return_value=answer) as mocked:
        assert logged_in.post("/ask_question", json=payload).get_json()["answer"] == "mock answer"
        response = logged_in.post("/ask_question_stream", json=payload)
        assert "mock answer" in response.get_data(as_text=True)
        assert mocked.call_count == 2
        assert mocked.call_args.kwargs["report_filename"] == report.name


@pytest.mark.parametrize("code,name", [("../600519", "贵州茅台"), ("600519", "../escape"), ("600519", "C:escape"), (None, "贵州茅台")])
def test_invalid_report_paths_rejected_before_generation(logged_in, code, name):
    with patch.object(web, "generate_debated_report") as mocked:
        response = logged_in.post("/generate_report", json={"stock_code": code, "stock_name": name})
        assert response.status_code == 400
        mocked.assert_not_called()


def test_cannot_read_non_report_files(logged_in):
    assert logged_in.get("/read_report/.env").status_code == 400
    assert logged_in.get("/read_report/C:secrets.md").status_code == 400


def test_report_age_and_latest_alias(logged_in):
    older = RESULT_DIR / "600519.SH_新旧测试_analysis_report.md"
    newer = RESULT_DIR / "600519_新旧测试_stock_analysis.md"
    older.write_text("old", encoding="utf-8")
    newer.write_text("new", encoding="utf-8")
    os.utime(older, (0, 0))
    data = logged_in.get("/read_report/600519.SH_新旧测试_stock_analysis.md").get_json()
    assert data["full_content"] == "new"
    assert data["is_stale"] is False
    expired = time.time() - 86401
    os.utime(newer, (expired, expired))
    assert logged_in.get("/read_report/600519.SH_新旧测试_stock_analysis.md").get_json()["is_stale"] is True


def test_report_sse_includes_body_chunks(logged_in):
    def generate(**kwargs):
        kwargs["stream_callback"]("report_chunk", {"chunk": "streamed report"})
        return {"filename": "600519_贵州茅台_stock_analysis.md", "report_path": "test.md"}

    with patch.object(web, "generate_debated_report", side_effect=generate):
        response = logged_in.post("/generate_report_stream", json={"stock_code": "600519", "stock_name": "贵州茅台"})
        content = response.get_data(as_text=True)
        assert response.mimetype == "text/event-stream"
        assert '"event": "report_chunk"' in content
        assert "streamed report" in content
        assert '"status": "completed"' in content


def test_background_generation_persists_owner_progress_and_completion(logged_in):
    entered = threading.Event()
    release = threading.Event()
    completed = threading.Event()

    def generate(**kwargs):
        kwargs["status_callback"]("评审中", {"step": "judge_round_1"})
        entered.set()
        assert release.wait(5)
        return {"filename": "600519_贵州茅台_stock_analysis.md", "report_path": "test.md", "winner": "generator_b"}

    real_commit = web.db.session.commit

    def commit():
        real_commit()
        if release.is_set():
            completed.set()

    try:
        with patch.object(web, "generate_debated_report", side_effect=generate), patch.object(web.db.session, "commit", side_effect=commit):
            response = logged_in.post("/generate_report", json={"stock_code": "600519", "stock_name": "贵州茅台"})
            assert response.status_code == 200
            task_id = response.get_json()["task_id"]
            assert entered.wait(5)
            assert logged_in.get(f"/report_status/{task_id}").get_json()["progress"]["step"] == "judge_round_1"
            release.set()
            assert completed.wait(5)
            result = logged_in.get(f"/report_status/{task_id}").get_json()
            assert result["status"] == "完成"
            assert result["filename"].endswith("stock_analysis.md")
    finally:
        release.set()
