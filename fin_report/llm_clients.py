import json
import logging
import os
from typing import Callable, Dict, List

import requests

logger = logging.getLogger(__name__)


STREAM_CHUNK_SIZE = 8


def _clean_env(value: str | None) -> str:
    return (value or "").strip()


def get_llm_config() -> Dict[str, str]:
    api_url = _clean_env(os.getenv("ZHIPU_API_URL")) or "https://api.deepseek.com/v1/chat/completions"
    env_api_key = _clean_env(os.getenv("ZHIPU_API_KEY"))
    default_model = _clean_env(os.getenv("ZHIPU_MODEL")) or "deepseek-flash"
    return {
        "api_url": api_url,
        "api_key": env_api_key,
        "fallback_api_key": _clean_env(os.getenv("ZHIPU_FALLBACK_API_KEY")),
        "default_model": default_model,
        "generator_a_model": _clean_env(os.getenv("GENERATOR_A_MODEL")) or default_model,
        "generator_b_model": _clean_env(os.getenv("GENERATOR_B_MODEL")) or default_model,
        "judge_model": _clean_env(os.getenv("JUDGE_MODEL")) or default_model,
    }


class OpenAICompatClient:
    def __init__(self, api_url: str, api_key: str, model: str, fallback_api_key: str = ""):
        self.api_url = api_url
        self.api_key = api_key
        self.fallback_api_key = fallback_api_key
        self.model = model

    def generate(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.4,
        max_tokens: int = 4096,
        stream_callback: Callable[[str], None] | None = None,
    ) -> str:
        candidate_keys = [key for key in [self.api_key, self.fallback_api_key] if key]
        if not candidate_keys:
            raise RuntimeError("未配置 ZHIPU_API_KEY。请先在环境变量中设置有效的模型 API Key。")

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.model == "deepseek-flash":
            payload["thinking"] = {"type": "disabled"}

        last_error: Exception | None = None
        for index, candidate_key in enumerate(candidate_keys):
            headers = {
                "Authorization": f"Bearer {candidate_key}",
                "Content-Type": "application/json",
            }
            try:
                if stream_callback:
                    # Real SSE streaming
                    payload["stream"] = True
                    resp = requests.post(
                        self.api_url, headers=headers, json=payload,
                        stream=True, timeout=180,
                    )
                    if resp.status_code == 401 and index < len(candidate_keys) - 1:
                        last_error = RuntimeError(f"LLM HTTP 401: {resp.text[:200]}")
                        continue
                    resp.raise_for_status()

                    full_content = []
                    for line in resp.iter_lines(decode_unicode=True):
                        if not line or not line.startswith("data: "):
                            continue
                        data_str = line[6:]
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                            delta = chunk.get("choices", [{}])[0].get("delta", {})
                            content = delta.get("content", "")
                            if content:
                                full_content.append(content)
                                stream_callback(content)
                        except json.JSONDecodeError:
                            continue

                    self.api_key = candidate_key
                    return "".join(full_content).strip()
                else:
                    # Non-streaming mode
                    resp = requests.post(
                        self.api_url, headers=headers, json=payload,
                        timeout=180,
                    )
                    if resp.status_code == 401 and index < len(candidate_keys) - 1:
                        last_error = RuntimeError(f"LLM HTTP 401: {resp.text[:200]}")
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    self.api_key = candidate_key
                    content = data["choices"][0]["message"]["content"].strip()

                    if stream_callback and content:
                        for idx in range(0, len(content), STREAM_CHUNK_SIZE):
                            stream_callback(content[idx:idx + STREAM_CHUNK_SIZE])
                    return content

            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 401 and index < len(candidate_keys) - 1:
                    last_error = RuntimeError(f"LLM HTTP 401: {exc.response.text[:200]}")
                    continue
                raise RuntimeError(f"LLM HTTP {exc.response.status_code if exc.response else '?'}: {exc}") from exc
            except Exception as exc:
                last_error = exc
                if index < len(candidate_keys) - 1:
                    continue
                raise RuntimeError(f"LLM request failed: {exc}") from exc

        raise RuntimeError(f"LLM request failed: {last_error}")


def get_generator_a_client() -> OpenAICompatClient:
    config = get_llm_config()
    return OpenAICompatClient(
        config["api_url"], config["api_key"],
        config["generator_a_model"], config["fallback_api_key"],
    )


def get_generator_b_client() -> OpenAICompatClient:
    config = get_llm_config()
    return OpenAICompatClient(
        config["api_url"], config["api_key"],
        config["generator_b_model"], config["fallback_api_key"],
    )


def get_judge_client() -> OpenAICompatClient:
    config = get_llm_config()
    return OpenAICompatClient(
        config["api_url"], config["api_key"],
        config["judge_model"], config["fallback_api_key"],
    )
