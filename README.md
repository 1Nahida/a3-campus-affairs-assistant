# A3 校园事务咨询助手

面向高校一站式服务大厅的事务咨询助手，回答办事流程、材料清单、办理地点与办理时限。已接入 **RAG 校园知识库检索**、**Agent 工具调用** 与 **自动化评测**。

## 核心能力

- **知识库检索 (RAG)**：接入 8 份校园事务指南，按标题切分，回答附带版本判断。
- **版本防呆**：区分 2026 现行版与 2025 废止版，旧版条款明确标注「已废止」，不再据此答复。
- **业务工具**：4 个工具——事项查询、材料清单、部门办公时间、材料预审，调用全程写日志。
- **数据驱动**：事项、材料、部门三张表来自 `data/`，与 Mock 服务同源（24 事项 / 40 材料 / 15 部门）。
- **防幻觉约束**：知识库查无记录或工具返回空时，明确回答「未查到」，拒绝编造。
- **自动化评测**：老师公开评测集 12 条，命中率 11/12（详见「评测」一节）。

## 环境要求

- Python 3.11（最低 3.10）
- 默认使用本机 Ollama（`qwen3.5:9b`），无需联网与 API Key
- 可选：DeepSeek（`deepseek-chat`），在 `.env` 中配置 Key 后切换

## 快速启动

### 1. 安装依赖
```bash
pip install -r requirements.txt
```

### 2. 配置环境变量（可选）

Windows 命令提示符：
```bat
copy .env.example .env
```
PowerShell 用 `Copy-Item .env.example .env`，macOS/Linux 用 `cp .env.example .env`。

不配置也能跑：默认连接本机 Ollama。若要改用 DeepSeek：
```env
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=你的Key
```
（`.env` 已被 `.gitignore` 忽略，不会提交。）

### 3. 确认本机 Ollama 与模型

```bash
ollama list
```
应能看到 `qwen3.5:9b`。没有的话先拉取：
```bash
ollama pull qwen3.5:9b
```

Ollama 安装后通常常驻后台，一般不用手动启动。
确实需要手动启动时，请**另开一个终端**执行——`ollama serve` 会占住当前窗口：

```bash
ollama serve
```

> 知识库无需预先建索引：`rag/` 在启动时直接读取 `knowledge_base/*.md`。

## 运行与验收

### 单次问答
```bash
python app.py
python app.py "学籍证明在哪个窗口办？要几天？"
```

### Mock 数据服务（可选）

只读数据接口，用于核对 `data/` 里的三张表：

```bash
python mock_server.py
```

默认监听 `http://127.0.0.1:8103`，浏览器打开 `/docs` 可交互调试：

```bash
curl http://127.0.0.1:8103/health
curl http://127.0.0.1:8103/service_items/ITEM-0001
curl "http://127.0.0.1:8103/materials?item_id=ITEM-0001"
```

项目默认直接读 `data/`，不依赖这个服务；它和 `data/` 同源，
用来核对数据，或将来把数据源换成 HTTP。

### 网页版

```bash
python -m uvicorn server:app --host 127.0.0.1 --port 7861
```

浏览器打开 `http://127.0.0.1:7861`。页面左侧问答，右侧会把这次涉及的事项列成一张「办事条」：编号、负责部门、办理窗口、承诺时限、版本状态；遇到已废止的旧版会盖红章。

### 环境自检
```bash
python -m common.env_check
```

### 评测

老师公开评测集（12 条）：
```bash
python -m common.eval_harness --evalset evalset_teacher.jsonl
```

也支持显式指定回答函数，两种写法等价：
```bash
python -m common.eval_harness --evalset evalset_teacher.jsonl --module app --func answer
```
`--module` 默认 `app`、`--func` 默认 `answer`；换成自己的模块也可以，
只要该函数接受一个问题字符串、返回字符串或 `AnswerResult`。

本地离线用例（不起模型，校验检索、工具、日志）：
```bash
python -m eval.run_eval
```

## 目录结构

```text
a3-campus-affairs-assistant/
├── app.py                   # 命令行入口
├── server.py                # 网页版服务（FastAPI）
├── mock_server.py           # 只读 Mock 数据服务（8103）
├── web/index.html           # 网页版界面
├── data/                    # 事项 / 材料 / 部门三张表（与 Mock 同源）
├── knowledge_base/          # 8 份校园事务指南 Markdown
├── rag/                     # 知识库解析、切分与检索器
├── common/                  # 配置、客户端、日志、工具、评测脚本
│   ├── datastore.py         # 数据层：读 data/*.json 并提供查询
│   ├── tools.py             # 4 个 Agent 业务工具
│   └── eval_harness.py      # 评测入口
├── eval/                    # 离线单测
├── logs/                    # 运行日志（llm_calls.jsonl）
├── evalset_teacher.jsonl    # 老师公开评测集（12 条）
├── evalset_public.jsonl     # 本地自造评测集
└── tasks/                   # 产品待办
```

## 已知限制

- 本地模型 `qwen3.5:9b` 是 thinking 模型，单题约 15~60 秒，temperature 波动会让个别题目的措辞偶发越界（评测曾有 1 题因表述偶然命中禁止词失败，重跑即通过）。
- 材料预审为演示接口，不落真实单号，不代表学校受理。
- 未接入 Mock 服务的 HTTP 调用，当前直接读 `data/`；后续可切换到 8103 Mock。

## 退出码定义
- `0`：成功
- `1`：调用或评测失败
- `2`：配置错误（如缺少 API Key）
