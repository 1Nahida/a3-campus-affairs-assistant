# -*- coding: utf-8 -*-
"""集中读取运行配置。

设计约定：
1. 所有可调参数只在这里读取一次，业务代码不直接碰 os.environ。
2. 默认值写在 DEFAULT_* 常量与 _PROVIDER_PRESETS 里，可被 .env 覆盖，
   不把地址写死在调用处。
3. 本模块只负责“读取 + 转换 + 检查”，不发起任何网络请求、不创建目录。
4. 缺少 Key 等致命问题不在导入时抛出，由 validate() 统一报告，
   便于 env_check.py 一次性列全所有问题。

模型方案：默认本地 Ollama（qwen3.5:9b），备用 DeepSeek（deepseek-chat），
两者都走 OpenAI 兼容协议。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# 读取项目根目录的 .env；文件不存在时 load_dotenv 静默跳过，
# 此时全部配置回落到下面的默认值。
load_dotenv(BASE_DIR / ".env", override=False)

DEFAULT_APP_NAME = "A3校园事务咨询助手"
DEFAULT_APP_HOST = "127.0.0.1"
DEFAULT_APP_PORT = 7860

DEFAULT_LLM_PROVIDER = "ollama"
DEFAULT_LLM_API_BASE = "http://127.0.0.1:11434/v1"
DEFAULT_LLM_MODEL = "qwen3.5:9b"
DEFAULT_TEMPERATURE = 0.3
DEFAULT_MAX_TOKENS = 1024

DEFAULT_EMBEDDING_PROVIDER = "ollama"
DEFAULT_EMBEDDING_API_BASE = "http://127.0.0.1:11434"
DEFAULT_EMBEDDING_MODEL = "bge-m3"

DEFAULT_MOCK_BASE_URL = "http://127.0.0.1:8103"

# 支持的生成模型服务商；新增服务商时在这里登记并补一条预设。
SUPPORTED_LLM_PROVIDERS: tuple[str, ...] = ("ollama", "deepseek", "dashscope")

# 每个服务商的默认地址、模型名、Key 环境变量名，以及是否必须提供 Key。
# 本地 Ollama 不校验 Key，key_required 为 False。
_PROVIDER_PRESETS: dict[str, dict[str, object]] = {
    "ollama": {
        "api_base": DEFAULT_LLM_API_BASE,
        "model": DEFAULT_LLM_MODEL,
        "key_env": "OLLAMA_API_KEY",
        "key_required": False,
    },
    "deepseek": {
        "api_base": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
        "key_required": True,
    },
    "dashscope": {
        "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen4-max",
        "key_env": "DASHSCOPE_API_KEY",
        "key_required": True,
    },
}


class ConfigError(RuntimeError):
    """配置不可用（缺 Key、值非法等）时抛出。"""


def _env(name: str, default: str = "") -> str:
    """读取字符串配置，空串按“未设置”处理。"""
    return os.getenv(name, "").strip() or default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是数字，当前值：{raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数，当前值：{raw!r}") from exc


def _env_bool(name: str, default: bool = False) -> bool:
    """布尔配置只接受 true/false 两组合法值。

    true 组：true / 1 / yes / on
    false 组：false / 0 / no / off
    其他非空值一律视为配置错误，不静默按 False 处理。
    """
    raw = _env(name)
    if not raw:
        return default
    value = raw.lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise ConfigError(f"{name} 只能是 true 或 false，当前值：{raw!r}")


@dataclass(frozen=True)
class LLMConfig:
    """文本生成模型配置（默认 Ollama，备用 DeepSeek）。"""

    provider: str
    api_base: str
    model: str
    api_key: str
    temperature: float
    max_tokens: int
    key_env: str = ""
    key_required: bool = True

    @property
    def ready(self) -> bool:
        """配置层面是否具备发起请求的条件。

        注意：这里只判断配置齐全，不代表 Ollama / DeepSeek 服务真的可达；
        连通性由 env_check 或运行期告警负责。
        """
        if self.provider not in SUPPORTED_LLM_PROVIDERS:
            return False
        if not (self.api_base and self.model):
            return False
        return bool(self.api_key) or not self.key_required


@dataclass(frozen=True)
class EmbeddingConfig:
    """向量模型配置（Ollama + bge-m3）。

    本期只预留配置，不调用、不安装向量库；
    enabled 为 False 时不检查 Key 与连通性。
    """

    provider: str
    api_base: str
    model: str
    api_key: str
    enabled: bool


@dataclass(frozen=True)
class AppConfig:
    """整个应用共用的配置对象。"""

    app_name: str
    app_host: str
    app_port: int
    llm: LLMConfig
    embedding: EmbeddingConfig
    base_dir: Path
    log_dir: Path
    mock_base_url: str

    def validate(self) -> list[str]:
        """返回问题列表；空列表表示可以正常运行。"""
        problems: list[str] = []

        if not self.app_name:
            problems.append("APP_NAME 不能为空")
        if not self.app_host:
            problems.append("APP_HOST 不能为空")
        if not 1 <= self.app_port <= 65535:
            problems.append(f"APP_PORT 应在 1~65535 之间，当前值：{self.app_port}")

        if self.llm.provider not in SUPPORTED_LLM_PROVIDERS:
            # 未知服务商只报这一条，避免再抛一串无意义的 Key/模型错误。
            supported = "、".join(SUPPORTED_LLM_PROVIDERS)
            problems.append(
                f"不支持的 LLM_PROVIDER：{self.llm.provider!r}（可选：{supported}）"
            )
        else:
            if not self.llm.api_base:
                problems.append("LLM_API_BASE 不能为空")
            if not self.llm.model:
                problems.append("LLM_MODEL 不能为空")
            if self.llm.key_required and not self.llm.api_key:
                problems.append(
                    f"未设置 {self.llm.key_env}（请写入项目根目录的 .env）"
                )

        if not 0.0 <= self.llm.temperature <= 2.0:
            problems.append(f"LLM_TEMPERATURE 应在 0~2 之间，当前值：{self.llm.temperature}")
        if self.llm.max_tokens <= 0:
            problems.append(f"LLM_MAX_TOKENS 应为正整数，当前值：{self.llm.max_tokens}")

        if self.embedding.enabled:
            if self.embedding.provider != "ollama":
                problems.append(
                    f"EMBEDDING_PROVIDER 目前只支持 ollama，当前值：{self.embedding.provider!r}"
                )
            if not self.embedding.model:
                problems.append("EMBEDDING_MODEL 不能为空")

        return problems

    def require_ready(self) -> None:
        """启动前调用：配置有问题就抛 ConfigError。"""
        problems = self.validate()
        if problems:
            raise ConfigError("配置存在问题：\n" + "\n".join(f"- {p}" for p in problems))


def _load_llm_config() -> LLMConfig:
    """按 LLM_PROVIDER 组装模型配置。

    未知服务商不抛 KeyError、也不静默回退到默认服务商：
    只取 .env 里显式写的地址与模型，Key 一律为空，
    由 validate() 报“不支持”，由 ready 判定为不可用。
    """
    provider = _env("LLM_PROVIDER", DEFAULT_LLM_PROVIDER).lower()
    preset = _PROVIDER_PRESETS.get(provider)

    if preset is None:
        api_base = _env("LLM_API_BASE")
        model = _env("LLM_MODEL")
        key_env = ""
        key_required = True
        api_key = ""
    else:
        api_base = _env("LLM_API_BASE", str(preset["api_base"]))
        model = _env("LLM_MODEL", str(preset["model"]))
        key_env = str(preset["key_env"])
        key_required = bool(preset["key_required"])
        api_key = _env(key_env)

    return LLMConfig(
        provider=provider,
        api_base=api_base,
        model=model,
        api_key=api_key,
        temperature=_env_float("LLM_TEMPERATURE", DEFAULT_TEMPERATURE),
        max_tokens=_env_int("LLM_MAX_TOKENS", DEFAULT_MAX_TOKENS),
        key_env=key_env,
        key_required=key_required,
    )


def load_config() -> AppConfig:
    """按 .env 与环境变量构造配置对象。

    每次调用都会重新读取环境变量（有 I/O 读入，不是纯函数），
    便于测试时用临时环境变量覆盖；常规代码请用 get_config()。
    """
    embedding = EmbeddingConfig(
        provider=_env("EMBEDDING_PROVIDER", DEFAULT_EMBEDDING_PROVIDER),
        api_base=_env("EMBEDDING_API_BASE", DEFAULT_EMBEDDING_API_BASE),
        model=_env("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
        api_key=_env("OLLAMA_API_KEY"),
        enabled=_env_bool("EMBEDDING_ENABLED", False),
    )
    return AppConfig(
        app_name=_env("APP_NAME", DEFAULT_APP_NAME),
        app_host=_env("APP_HOST", DEFAULT_APP_HOST),
        app_port=_env_int("APP_PORT", DEFAULT_APP_PORT),
        llm=_load_llm_config(),
        embedding=embedding,
        base_dir=BASE_DIR,
        log_dir=BASE_DIR / "logs",
        mock_base_url=_env("MOCK_BASE_URL", DEFAULT_MOCK_BASE_URL),
    )


_cached: AppConfig | None = None


def get_config() -> AppConfig:
    """进程内单例，避免每个模块重复读 .env。"""
    global _cached
    if _cached is None:
        _cached = load_config()
    return _cached
