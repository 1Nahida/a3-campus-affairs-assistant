# -*- coding: utf-8 -*-
"""启动前的本地开发环境自检。

用法：
    python -m common.env_check
    python -m common.env_check --json
    python -m common.env_check --strict
    python -m common.env_check --skip-port

职责边界：
- 只做本地检查：不联网、不启动服务、不创建真实 .env、不装依赖。
- 端口检查会短暂 bind() 后立即释放，不启动任何监听。
- 不证明 Ollama / DeepSeek / Mock API 可达，连通性留到后续故事验证。

退出码：
    0  无 ERROR（严格模式下还要求无 WARN）
    1  至少一个 ERROR，或严格模式下存在 WARN
    2  脚本自身发生未预期异常
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from dataclasses import asdict, dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.config import ConfigError, load_config  # noqa: E402
from common.service_check import probe_llm_service  # noqa: E402

OK = "OK"
INFO = "INFO"
WARN = "WARN"
ERROR = "ERROR"
SKIP = "SKIP"

GROUPS: dict[str, str] = {
    "A": "运行环境",
    "B": "项目结构",
    "C": "依赖",
    "D": "配置",
    "E": "安全",
    "F": "地址格式",
    "G": "端口",
    "H": "模型服务",
}

MIN_PYTHON = (3, 10)

CORE_DEPS = ("python-dotenv", "python-frontmatter", "openai")
UI_DEPS = ("gradio", "fastapi", "uvicorn", "pydantic", "httpx")
EXTRA_DEPS = ("pandas", "numpy", "pytest", "PyYAML")


@dataclass
class CheckResult:
    """单条检查结果。"""

    check_id: str
    name: str
    status: str
    message: str


# --------------------------------------------------------------------------
# A 运行环境
# --------------------------------------------------------------------------
def check_python_version() -> CheckResult:
    info = sys.version_info
    current = f"{info.major}.{info.minor}.{info.micro}"
    if (info.major, info.minor) >= MIN_PYTHON:
        return CheckResult("A1", "Python 版本", OK, f"{current}（要求 >= 3.10）")
    return CheckResult("A1", "Python 版本", ERROR, f"{current} 低于要求 3.10")


def _env_name() -> str:
    """识别当前解释器所属环境：优先环境变量，其次看解释器所在目录。

    直接调用 envs\\xxx\\python.exe 而没有 activate 时，
    CONDA_DEFAULT_ENV 是空的，只能靠 sys.prefix 判断。
    """
    conda = os.environ.get("CONDA_DEFAULT_ENV", "").strip()
    if conda:
        return conda
    venv = os.environ.get("VIRTUAL_ENV", "").strip()
    if venv:
        return Path(venv).name

    prefix = Path(sys.prefix)
    if (prefix / "conda-meta").is_dir():
        # <conda 根>\envs\<名称> 视为命名环境，其余视为 base
        return prefix.name if prefix.parent.name == "envs" else "base"
    if sys.prefix != sys.base_prefix:
        return prefix.name
    return ""


def check_interpreter() -> CheckResult:
    name = _env_name()
    suffix = f"（环境 {name}）" if name else "（未检测到 conda / venv 环境名）"
    return CheckResult("A2", "解释器路径", INFO, f"{sys.executable}{suffix}")


def check_base_env() -> CheckResult:
    name = _env_name()
    if not name:
        return CheckResult("A3", "环境隔离", WARN, "未检测到 conda / venv，可能运行在系统 Python")
    if name.lower() in {"base", "root"}:
        return CheckResult("A3", "环境隔离", WARN, f"当前处于 {name} 环境，建议使用项目专用环境")
    return CheckResult("A3", "环境隔离", OK, f"当前环境：{name}")


# --------------------------------------------------------------------------
# B 项目结构
# --------------------------------------------------------------------------
def check_project_structure() -> CheckResult:
    init_file = ROOT / "common" / "__init__.py"
    if init_file.is_file():
        return CheckResult("B1", "项目结构", OK, f"{ROOT}（common/__init__.py 存在）")
    return CheckResult("B1", "项目结构", ERROR, f"缺少 {init_file}")


def check_logs_dir() -> CheckResult:
    logs = ROOT / "logs"
    if not logs.is_dir():
        return CheckResult("B2", "日志目录", ERROR, "logs/ 不存在")
    probe = logs / ".env_check_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return CheckResult("B2", "日志目录", ERROR, f"logs/ 不可写：{exc}")
    finally:
        if probe.exists():
            try:
                probe.unlink()
            except OSError:
                pass
    return CheckResult("B2", "日志目录", OK, "logs/ 存在且可写")


def check_expected_files() -> CheckResult:
    missing = [
        name
        for name in (".env.example", str(Path("tasks") / "product-backlog.md"))
        if not (ROOT / name).exists()
    ]
    if missing:
        return CheckResult("B3", "关键文件", WARN, "缺少：" + "、".join(missing))
    return CheckResult("B3", "关键文件", OK, ".env.example、tasks/product-backlog.md 均存在")


# --------------------------------------------------------------------------
# C 依赖
# --------------------------------------------------------------------------
def _missing_packages(packages: tuple[str, ...]) -> list[str]:
    missing: list[str] = []
    for package in packages:
        try:
            version(package)
        except PackageNotFoundError:
            missing.append(package)
    return missing


def check_core_deps() -> CheckResult:
    missing = _missing_packages(CORE_DEPS)
    if missing:
        return CheckResult("C1", "核心依赖", ERROR, "未安装：" + "、".join(missing))
    return CheckResult("C1", "核心依赖", OK, "、".join(CORE_DEPS) + " 均已安装")


def check_ui_deps() -> CheckResult:
    missing = _missing_packages(UI_DEPS)
    if missing:
        return CheckResult("C2", "界面与服务依赖", ERROR, "未安装：" + "、".join(missing))
    return CheckResult("C2", "界面与服务依赖", OK, "、".join(UI_DEPS) + " 均已安装")


def check_extra_deps() -> CheckResult:
    missing = _missing_packages(EXTRA_DEPS)
    if missing:
        return CheckResult("C3", "辅助依赖", WARN, "未安装：" + "、".join(missing))
    return CheckResult("C3", "辅助依赖", OK, "、".join(EXTRA_DEPS) + " 均已安装")


# --------------------------------------------------------------------------
# D 配置
# --------------------------------------------------------------------------
def check_env_file() -> CheckResult:
    env_path = ROOT / ".env"
    if env_path.is_file():
        return CheckResult("D1", ".env 文件", OK, f"{env_path} 存在")
    return CheckResult(
        "D1",
        ".env 文件",
        WARN,
        "未找到 .env，将使用默认配置（dashscope / qwen4-max），未填 Key 时无法调用；"
        "请复制 .env.example 为 .env 并填入 Key",
    )


def _mask_key_state(cfg) -> str:  # noqa: ANN001
    llm = cfg.llm
    if llm.api_key:
        return "Key 已设置"
    if not llm.key_required:
        return "Key 未设置（该 provider 不需要 Key）"
    return f"Key 未设置（{llm.key_env}）"


def check_config_block() -> list[CheckResult]:
    """D2-D5：配置读取、合法性、生成模型与 Embedding 摘要。

    load_config() 失败时只报 D2 为 ERROR，D3/D4/D5 一律 SKIP，脚本不崩溃。
    """
    results: list[CheckResult] = []
    try:
        cfg = load_config()
    except Exception as exc:  # noqa: BLE001
        reason = str(exc) if isinstance(exc, ConfigError) else f"{type(exc).__name__}: {exc}"
        results.append(CheckResult("D2", "加载配置", ERROR, f"load_config() 失败：{reason}"))
        results.append(CheckResult("D3", "配置合法性", SKIP, "配置未加载，跳过校验"))
        results.append(CheckResult("D4", "生成模型", SKIP, "配置未加载，跳过摘要"))
        results.append(CheckResult("D5", "Embedding", SKIP, "配置未加载，跳过摘要"))
        return results

    results.append(CheckResult("D2", "加载配置", OK, "load_config() 成功"))

    problems = cfg.validate()
    if problems:
        results.append(CheckResult("D3", "配置合法性", ERROR, "；".join(problems)))
    else:
        results.append(CheckResult("D3", "配置合法性", OK, "validate() 未发现问题"))

    llm = cfg.llm
    summary = (
        f"provider={llm.provider} · base={llm.api_base} · "
        f"model={llm.model} · {_mask_key_state(cfg)} · ready={llm.ready}"
    )
    results.append(CheckResult("D4", "生成模型", INFO, summary))

    emb = cfg.embedding
    if emb.enabled:
        detail = (
            f"已配置启用（provider={emb.provider}，model={emb.model}），"
            "实际调用留待后续验证"
        )
    else:
        detail = "已关闭（EMBEDDING_ENABLED=false）"
    results.append(CheckResult("D5", "Embedding", INFO, detail))
    return results


# --------------------------------------------------------------------------
# E 安全
# --------------------------------------------------------------------------
def check_gitignore() -> CheckResult:
    path = ROOT / ".gitignore"
    if not path.is_file():
        return CheckResult("E1", ".gitignore 规则", WARN, "文件不存在")
    if path.stat().st_size == 0:
        return CheckResult("E1", ".gitignore 规则", WARN, "文件为空，未包含 .env 忽略规则")
    lines = {line.strip() for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()}
    if lines & {".env", "/.env", ".env*", "*.env"}:
        return CheckResult("E1", ".gitignore 规则", OK, "已包含 .env 忽略规则")
    return CheckResult("E1", ".gitignore 规则", WARN, "未找到 .env 忽略规则")


def check_env_tracked() -> CheckResult:
    if not (ROOT / ".git").exists():
        return CheckResult("E2", ".env 是否被 Git 跟踪", SKIP, "Git 尚未初始化，无法检查")
    return CheckResult(
        "E2",
        ".env 是否被 Git 跟踪",
        SKIP,
        "Git 已初始化，但本轮授权不执行 git 命令，留待 Git 阶段检查",
    )


# --------------------------------------------------------------------------
# F 地址格式
# --------------------------------------------------------------------------
def _is_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def check_llm_base_url(cfg) -> CheckResult:  # noqa: ANN001
    value = cfg.llm.api_base
    if _is_http_url(value):
        return CheckResult("F1", "LLM 地址格式", OK, value)
    return CheckResult("F1", "LLM 地址格式", ERROR, f"不是合法的 http(s) URL：{value!r}")


def check_mock_base_url(cfg) -> CheckResult:  # noqa: ANN001
    value = cfg.mock_base_url
    if _is_http_url(value):
        return CheckResult("F2", "Mock 地址格式", OK, value)
    return CheckResult("F2", "Mock 地址格式", WARN, f"不是合法的 http(s) URL：{value!r}")


# --------------------------------------------------------------------------
# G 端口
# --------------------------------------------------------------------------
def check_port(cfg) -> CheckResult:  # noqa: ANN001
    host, port = cfg.app_host, cfg.app_port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
    except OSError as exc:
        return CheckResult("G1", "端口可绑定", WARN, f"{host}:{port} 无法绑定：{exc}")
    finally:
        sock.close()
    return CheckResult("G1", "端口可绑定", OK, f"{host}:{port} 当前可绑定（仅代表检查瞬间）")


# --------------------------------------------------------------------------
# H 模型服务
# --------------------------------------------------------------------------
def check_llm_service(cfg) -> CheckResult:  # noqa: ANN001
    """H1：本地 Ollama 是否启动、目标模型是否已拉取。

    云端服务不做网络探测（避免把 Key 带进自检请求），交给真实调用暴露。
    """
    provider = cfg.llm.provider
    ready, message = probe_llm_service(provider, cfg.llm.api_base, cfg.llm.model)
    if provider != "ollama":
        return CheckResult("H1", "模型服务", INFO, message)
    return CheckResult("H1", "模型服务", OK if ready else ERROR, message)


# --------------------------------------------------------------------------
# 汇总输出
# --------------------------------------------------------------------------
def run_checks(skip_port: bool = False) -> tuple[list[CheckResult], dict[str, int]]:
    results: list[CheckResult] = [
        check_python_version(),
        check_interpreter(),
        check_base_env(),
        check_project_structure(),
        check_logs_dir(),
        check_expected_files(),
        check_core_deps(),
        check_ui_deps(),
        check_extra_deps(),
        check_env_file(),
    ]

    d_results = check_config_block()
    results.extend(d_results)
    cfg = None
    if d_results[0].status == OK:
        try:
            cfg = load_config()
        except Exception:  # noqa: BLE001  # 理论上不会到这里
            cfg = None

    results.append(check_gitignore())
    results.append(check_env_tracked())

    if cfg is None:
        results.append(CheckResult("F1", "LLM 地址格式", SKIP, "配置未加载，跳过"))
        results.append(CheckResult("F2", "Mock 地址格式", SKIP, "配置未加载，跳过"))
        results.append(CheckResult("G1", "端口可绑定", SKIP, "配置未加载，跳过"))
        results.append(CheckResult("H1", "模型服务", SKIP, "配置未加载，跳过"))
    else:
        results.append(check_llm_base_url(cfg))
        results.append(check_mock_base_url(cfg))
        if skip_port:
            results.append(CheckResult("G1", "端口可绑定", SKIP, "已通过 --skip-port 跳过"))
        else:
            results.append(check_port(cfg))
        results.append(check_llm_service(cfg))

    return results, _count(results)


def _count(results: list[CheckResult]) -> dict[str, int]:
    counts = {OK: 0, INFO: 0, WARN: 0, ERROR: 0, SKIP: 0}
    for item in results:
        counts[item.status] = counts.get(item.status, 0) + 1
    return counts


def _print_text(results: list[CheckResult], counts: dict[str, int]) -> None:
    print("A3 校园事务咨询助手 · 环境自检")
    print(f"Python {sys.version.split()[0]} · 项目根 {ROOT}")
    print()
    current = ""
    for item in results:
        group = item.check_id[:1]
        if group != current:
            current = group
            print(f"[{group}] {GROUPS.get(group, '其他')}")
        print(f"  [{item.status:<5}] {item.check_id:<3} {item.name}：{item.message}")
    print()
    print(
        f"通过 {counts[OK]} 项 · 信息 {counts[INFO]} 项 · 警告 {counts[WARN]} 项 · "
        f"错误 {counts[ERROR]} 项 · 跳过 {counts[SKIP]} 项"
    )


def _print_json(
    results: list[CheckResult],
    counts: dict[str, int],
    exit_code: int,
    strict: bool,
) -> None:
    payload = {
        "project": "A3校园事务咨询助手",
        "python": sys.version.split()[0],
        "root": str(ROOT),
        "strict": strict,
        "checks": [asdict(item) for item in results],
        "summary": counts,
        "exit_code": exit_code,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass

    parser = argparse.ArgumentParser(description="A3 校园事务咨询助手 · 本地环境自检")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument("--strict", action="store_true", help="存在 WARN 也返回退出码 1")
    parser.add_argument("--skip-port", action="store_true", help="跳过端口绑定检查")
    args = parser.parse_args(argv)

    try:
        results, counts = run_checks(skip_port=args.skip_port)
    except Exception as exc:  # noqa: BLE001
        message = f"{type(exc).__name__}: {exc}"
        if args.json:
            print(json.dumps({"error": message, "exit_code": 2}, ensure_ascii=False))
        else:
            print(f"自检脚本自身异常：{message}", file=sys.stderr)
        return 2

    exit_code = 1 if (counts[ERROR] > 0 or (args.strict and counts[WARN] > 0)) else 0
    if args.json:
        _print_json(results, counts, exit_code, args.strict)
    else:
        _print_text(results, counts)
        print(f"退出码 {exit_code}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
