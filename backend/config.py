# ============================================================
# config.py  —— AeroWeaver Global Configuration
#
# Sensitive values can be supplied through environment variables or an
# optional .env file in the repository root.
#
# 敏感配置可通过环境变量或仓库根目录下的可选 .env 文件提供。
# ============================================================

from __future__ import annotations
import os
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _BACKEND_DIR.parent

# ── Load .env ────────────────────────────────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv(_PROJECT_ROOT / ".env")
except ImportError:
    # python-dotenv 未安装，手动解析 .env
    _env_file = _PROJECT_ROOT / ".env"
    if _env_file.exists():
        for _line in _env_file.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                _k, _v = _k.strip(), _v.strip()
                if _v and _k not in os.environ:
                    os.environ[_k] = _v

# ── Helper ───────────────────────────────────────────────────
def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)

# ── 1. Provider Configuration ───────────────────────────────
#
# Each provider entry defines an LLM service endpoint.
# api_key values are read from environment variables.
#
# 每个 provider 定义一个 LLM 服务端点。
# api_key 从环境变量读取，代码中不出现任何密钥。
#
PROVIDERS: dict[str, dict] = {

    # Local model via Ollama (no key needed)
    # 本地模型（通过 Ollama 运行，无需 key）
    "ollama_local": {
        "api_type":      "openai_compat",
        "base_url":      _env("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
        "api_key":       "ollama-local",
        "default_model": _env("OLLAMA_MODEL", "qwen3-vl:4b"),
        "timeout":       300,
        # Ollama OpenAI 兼容接口的思考开关：none = 不生成 reasoning token。
        # 技能选择等调用 max_tokens=200，thinking 会占满预算导致 content 为空。
        "reasoning_effort": _env("OLLAMA_REASONING_EFFORT", "none"),
    },

    # 接入外部 API（GLM / Kimi 等）时，在通道页"保存通道"新增即可，
    # 会持久化到 .aeroweaver_llm_config.json，无需改本文件。
}

# ── 2. Active Provider ───────────────────────────────────────
#
# All modules use this provider by default unless overridden below.
# 所有模块默认使用此 provider，除非在下方单独指定。
#
ACTIVE_PROVIDER: str = _env("ACTIVE_PROVIDER", "ollama_local")

# ── 3. Per-module Configuration (optional) ───────────────────
#
# Override provider/model for specific modules.
# Set to None to follow ACTIVE_PROVIDER and its default_model.
#
# 为特定模块指定不同的 provider/model。
# 设为 None 则跟随 ACTIVE_PROVIDER。
#
MODULE_CONFIG: dict[str, dict] = {

    # Planning module (brain/planner_agent.py)
    # 规划模块
    "planner": {
        "provider": None,
        "model":    None,
    },

    # Skill document generator (skills/skill_doc_generator.py)
    # 技能文档生成
    "doc_generator": {
        "provider": None,
        "model":    None,
    },

    # Tool-calling planner (requires Function Calling support)
    # 工具调用规划（需要模型支持 Function Calling）
    "tool_caller": {
        "provider": None,
        "model":    None,
    },

    # Per-UAV sub-agent LLM (DEAD skill selection / replan / termination / pursuit)
    # 每架无人机的子智能体 LLM；provider/model 都为空时跟随 planner 模块。
    "uav_1": {"provider": None, "model": None},
    "uav_2": {"provider": None, "model": None},
    "uav_3": {"provider": None, "model": None},
    "uav_4": {"provider": None, "model": None},
    "uav_5": {"provider": None, "model": None},
    "uav_6": {"provider": None, "model": None},
    "uav_7": {"provider": None, "model": None},
    "uav_8": {"provider": None, "model": None},
}

# ── 4. Skill Paths ───────────────────────────────────────────
SKILLS_ROOT: Path = _BACKEND_DIR / "skills"

# ── Runtime UI overrides ─────────────────────────────────────
# ModelConfig.jsx edits are persisted in .aeroweaver_llm_config.json and
# applied after bootstrap defaults/env vars are loaded.
try:
    from llm_config_store import load_runtime_config
    load_runtime_config(__import__(__name__))
except Exception as e:
    print(f"[config] runtime LLM 配置加载失败，已使用默认配置: {e}")
