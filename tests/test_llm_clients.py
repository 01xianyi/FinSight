import json
from unittest.mock import Mock, patch

import pytest

from fin_report.llm_clients import OpenAICompatClient, get_llm_config


def test_all_roles_default_to_deepseek_flash(monkeypatch):
    for key in ("ZHIPU_MODEL", "GENERATOR_A_MODEL", "GENERATOR_B_MODEL", "JUDGE_MODEL"):
        monkeypatch.delenv(key, raising=False)
    config = get_llm_config()
    assert [config[key] for key in ("default_model", "generator_a_model", "generator_b_model", "judge_model")] == ["deepseek-flash"] * 4


@pytest.mark.parametrize("stream", [False, True])
def test_flash_payload_disables_thinking_and_handles_content(stream):
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": "verified answer"}}]}
    response.iter_lines.return_value = [
        "data: " + json.dumps({"choices": [{"delta": {"content": part}}]})
        for part in ("verified ", "answer")
    ] + ["data: [DONE]"]
    chunks = []
    client = OpenAICompatClient("https://api.deepseek.com/v1/chat/completions", "test-key", "deepseek-flash")
    messages = [{"role": "user", "content": "test question"}]
    with patch("fin_report.llm_clients.requests.post", return_value=response) as post:
        answer = client.generate(messages, stream_callback=chunks.append if stream else None)
        payload = post.call_args.kwargs["json"]
        assert payload["model"] == "deepseek-flash"
        assert payload["thinking"] == {"type": "disabled"}
        assert payload.get("stream", False) == stream
        assert payload["messages"] == messages
    assert answer == "verified answer"
    if stream:
        assert "".join(chunks) == answer
