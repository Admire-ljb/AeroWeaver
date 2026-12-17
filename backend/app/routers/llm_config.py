"""LLM 模型配置路由（server.py L2788-2943 平移）。"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from app.state import state
from app.routers.common import jsonify

router = APIRouter()


class ActiveProviderRequest(BaseModel):
    provider: str = ""


class ModuleConfigRequest(BaseModel):
    provider: str | None = None
    model: str | None = None


class ProviderUpsertRequest(BaseModel):
    name: str = ""
    base_url: str = ""
    api_key: str = ""
    default_model: str = ""
    timeout: int = 60
    reasoning_effort: str | None = None


@router.get("/api/llm/config")
def api_llm_config():
    """
    返回当前 LLM 配置: 所有 provider、激活的 provider、各模块配置。
    API key 只返回掩码版本。
    """
    import config as cfg

    def _key_configured(key):
        return bool(key) and key not in {
            "none", "your-llm-api-key-here", "your-key-here"
        }

    def _mask_key(key):
        if not _key_configured(key):
            return ""
        if len(key) < 8:
            return "***"
        return key[:4] + "..." + key[-4:]

    providers = {}
    for name, p in cfg.PROVIDERS.items():
        providers[name] = {
            "api_type": p.get("api_type", "openai_compat"),
            "base_url": p.get("base_url", ""),
            "api_key_masked": _mask_key(p.get("api_key", "")),
            "api_key_configured": _key_configured(p.get("api_key", "")),
            "default_model": p.get("default_model", ""),
            "timeout": p.get("timeout", 60),
            "reasoning_effort": p.get("reasoning_effort"),
        }

    from llm_client import resolve_module_route

    modules = {}
    for mod, mc in cfg.MODULE_CONFIG.items():
        resolved_provider, resolved_model = resolve_module_route(mod)
        modules[mod] = {
            "provider": mc.get("provider"),
            "model": mc.get("model"),
            "resolved_provider": resolved_provider,
            "resolved_model": resolved_model,
        }

    return jsonify({
        "ok": True,
        "active_provider": cfg.ACTIVE_PROVIDER,
        "providers": providers,
        "modules": modules,
    })


@router.put("/api/llm/active")
def api_set_active_provider(payload: ActiveProviderRequest = ActiveProviderRequest()):
    """切换全局激活 provider。body: {"provider": "ollama_local"}"""
    import config as cfg
    data = payload.model_dump()
    provider = data.get("provider", "").strip()
    if not provider:
        return jsonify({"ok": False, "msg": "provider 不能为空"}, 400)
    if provider not in cfg.PROVIDERS:
        return jsonify({"ok": False, "msg": f"未知 provider: {provider}"}, 404)
    cfg.ACTIVE_PROVIDER = provider
    from llm_config_store import save_runtime_config
    save_runtime_config(cfg)
    state.push_log("info", f"全局 LLM 已切换到: {provider} ({cfg.PROVIDERS[provider]['default_model']})")
    return jsonify({"ok": True, "active_provider": provider})


@router.put("/api/llm/module/{module_name}")
def api_set_module_config(module_name: str, payload: ModuleConfigRequest = ModuleConfigRequest()):
    """
    设置模块级 LLM 配置。
    body: {"provider": "openai", "model": "gpt-4o"}
    provider/model 设为 null 表示跟随全局。
    """
    import config as cfg
    if module_name not in cfg.MODULE_CONFIG:
        return jsonify({"ok": False, "msg": f"未知模块: {module_name}"}, 404)
    data = payload.model_dump(exclude_unset=True)  # 未传字段不得触碰（provider=null 才表示跟随全局）
    if "provider" in data:
        p = data["provider"]
        if p is not None and p not in cfg.PROVIDERS:
            return jsonify({"ok": False, "msg": f"未知 provider: {p}"}, 400)
        cfg.MODULE_CONFIG[module_name]["provider"] = p
    if "model" in data:
        cfg.MODULE_CONFIG[module_name]["model"] = data["model"] or None
    from llm_config_store import save_runtime_config
    save_runtime_config(cfg)
    resolved_p = cfg.MODULE_CONFIG[module_name].get("provider") or cfg.ACTIVE_PROVIDER
    resolved_m = cfg.MODULE_CONFIG[module_name].get("model") or cfg.PROVIDERS.get(resolved_p, {}).get("default_model", "")
    state.push_log("info", f"模块 {module_name} LLM 配置更新: {resolved_p}/{resolved_m}")
    return jsonify({"ok": True, "module": module_name, "resolved_provider": resolved_p, "resolved_model": resolved_m})


@router.post("/api/llm/provider")
def api_add_provider(payload: ProviderUpsertRequest = ProviderUpsertRequest()):
    """
    新增或更新一个 provider。
    body: {
      "name": "my_provider",
      "base_url": "https://...",
      "api_key": "sk-...",
      "default_model": "gpt-4o",
      "timeout": 60
    }
    """
    import config as cfg
    data = payload.model_dump()
    name = data.get("name", "").strip()
    base_url = data.get("base_url", "").strip()
    api_key = data.get("api_key", "").strip()
    default_model = data.get("default_model", "").strip()
    timeout = data.get("timeout", 60)

    try:
        from llm_config_store import validate_provider_name
        name = validate_provider_name(name)
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)}, 400)
    if not base_url:
        return jsonify({"ok": False, "msg": "base_url 不能为空"}, 400)
    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        return jsonify({"ok": False, "msg": "base_url 必须以 http:// 或 https:// 开头"}, 400)
    if not default_model:
        return jsonify({"ok": False, "msg": "default_model 不能为空"}, 400)

    is_new = name not in cfg.PROVIDERS
    existing = cfg.PROVIDERS.get(name, {})
    existing_key = existing.get("api_key", "")
    reasoning_effort = data.get("reasoning_effort")
    if isinstance(reasoning_effort, str):
        reasoning_effort = reasoning_effort.strip() or None
    if reasoning_effort is None:
        reasoning_effort = existing.get("reasoning_effort")
    cfg.PROVIDERS[name] = {
        "api_type": "openai_compat",
        "base_url": base_url.rstrip("/"),
        "api_key": api_key or existing_key,
        "default_model": default_model,
        "timeout": int(timeout),
        "reasoning_effort": reasoning_effort,
    }
    from llm_config_store import save_runtime_config
    save_runtime_config(cfg)
    action = "新增" if is_new else "更新"
    state.push_log("success", f"{action} LLM 渠道: {name} ({default_model} @ {base_url})")
    return jsonify({"ok": True, "action": action, "name": name})


@router.delete("/api/llm/provider/{name}")
def api_delete_provider(name: str):
    """删除一个 provider (不能删除当前激活的)。"""
    import config as cfg
    if name not in cfg.PROVIDERS:
        return jsonify({"ok": False, "msg": f"provider '{name}' 不存在"}, 404)
    if name == cfg.ACTIVE_PROVIDER:
        return jsonify({"ok": False, "msg": "不能删除当前激活的 provider"}, 400)
    del cfg.PROVIDERS[name]
    from llm_config_store import save_runtime_config
    save_runtime_config(cfg)
    state.push_log("info", f"已删除 LLM 渠道: {name}")
    return jsonify({"ok": True, "name": name})
