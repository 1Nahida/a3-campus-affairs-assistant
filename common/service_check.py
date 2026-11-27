# -*- coding: utf-8 -*-
"""模型服务连通性探测（仅用标准库，供 env_check 与 app 复用）。

只探测本地 Ollama：云端服务（deepseek）由 SDK 在真实请求时报错，
这里不做网络请求，避免把 Key 带进探测逻辑与日志。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


def probe_llm_service(
    provider: str,
    api_base: str,
    model: str,
    timeout: float = 2.0,
) -> tuple[bool, str]:
    """返回（是否就绪，给用户看的一句话说明）。

    - provider 不是 ollama：直接视为就绪，交给真实请求暴露问题；
    - Ollama 未启动：提示 `ollama serve`；
    - Ollama 已启动但模型没拉：列出当前已有模型并给出 `ollama pull` 命令。
    """
    provider = (provider or "").strip().lower()
    if provider != "ollama":
        return True, f"{provider or '未知'} 为云端服务，跳过本地连通性探测"

    base = (api_base or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    url = base + "/api/tags"

    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, (
            f"未连接到 Ollama（{base}）：{exc}。"
            "请先在终端运行 `ollama serve`，再重新执行。"
        )

    names = [
        str(item.get("name", ""))
        for item in (payload.get("models") or [])
        if isinstance(item, dict)
    ]
    if model and model not in names and f"{model}:latest" not in names:
        available = "、".join(names[:5]) or "（无）"
        return False, (
            f"Ollama 已启动，但没有模型 {model}。"
            f"请执行 `ollama pull {model}`，或在 .env 里把 LLM_MODEL 改成已安装的模型。"
            f"当前已有：{available}"
        )
    return True, f"Ollama 可用，模型 {model} 已就绪"
