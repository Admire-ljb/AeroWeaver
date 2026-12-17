"""Per-UAV LLM routing + reasoning_effort pass-through tests."""

import json
from unittest.mock import patch

import config
import llm_client
from llm_client import LLMClient, get_uav_client, uav_module_name
from llm_config_store import _public_provider


class FakeResponse:
    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def __iter__(self):
        return iter(self._lines)


def _provider(base_url="https://example.invalid/v1"):
    return {
        "api_type": "openai_compat",
        "base_url": base_url,
        "api_key": "test-key",
        "default_model": "default-model",
        "timeout": 5,
        "max_retries": 0,
    }


def test_all_eight_uav_modules_exist():
    for index in range(1, 9):
        assert f"uav_{index}" in config.MODULE_CONFIG


def test_uav_module_name_normalizes_robot_ids():
    assert uav_module_name("UAV_3") == "uav_3"
    assert uav_module_name("uav-7") == "uav_7"
    assert uav_module_name("2") == "uav_2"


def test_uav_follows_planner_when_unset(monkeypatch):
    monkeypatch.setitem(config.PROVIDERS, "test_provider", _provider())
    monkeypatch.setitem(
        config.MODULE_CONFIG,
        "planner",
        {"provider": "test_provider", "model": "planner-model"},
    )
    monkeypatch.setitem(
        config.MODULE_CONFIG, "uav_3", {"provider": None, "model": None}
    )

    client = get_uav_client("UAV_3")

    assert client.model == "planner-model"
    assert client.provider_url == "https://example.invalid/v1"
    assert llm_client.resolve_module_route("uav_3") == (
        "test_provider",
        "planner-model",
    )


def test_uav_override_wins_over_planner(monkeypatch):
    monkeypatch.setitem(
        config.PROVIDERS, "planner_provider", _provider("https://planner.invalid/v1")
    )
    monkeypatch.setitem(
        config.PROVIDERS, "uav_provider", _provider("https://uav.invalid/v1")
    )
    monkeypatch.setitem(
        config.MODULE_CONFIG,
        "planner",
        {"provider": "planner_provider", "model": "planner-model"},
    )
    monkeypatch.setitem(
        config.MODULE_CONFIG,
        "uav_5",
        {"provider": "uav_provider", "model": "qwen3.5:2b-q4_K_M"},
    )

    client = get_uav_client("UAV_5")

    assert client.model == "qwen3.5:2b-q4_K_M"
    assert client.provider_url == "https://uav.invalid/v1"


def test_reasoning_effort_is_forwarded():
    provider = _provider()
    provider["reasoning_effort"] = "none"
    client = LLMClient(provider, "qwen3.5:2b-q4_K_M")
    response = FakeResponse(
        [
            b'data: {"choices":[{"delta":{"content":"{\\"ok\\":true}"}}]}\n',
            b"data: [DONE]\n",
        ]
    )

    with patch("llm_client.urllib.request.urlopen", return_value=response) as urlopen:
        reply = client.chat([{"role": "user", "content": "ping"}], max_tokens=200)

    payload = json.loads(urlopen.call_args.args[0].data)
    assert payload["reasoning_effort"] == "none"
    assert payload["max_tokens"] == 200
    assert reply == '{"ok":true}'


def test_public_provider_keeps_reasoning_effort():
    provider = _provider()
    provider["reasoning_effort"] = "none"
    assert _public_provider(provider)["reasoning_effort"] == "none"
