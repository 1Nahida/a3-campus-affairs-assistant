# A3 校园事务咨询助手

面向高校一站式服务大厅的事务咨询助手，回答办事流程、材料清单、办理地点与办理时限。已接入 **RAG 校园知识库检索**、**Agent 工具调用**、**自动化评测**，以及 **登录 / 后台管理 / MySQL 会话记忆**。

## 核心能力

- **知识库检索 (RAG)**：接入 8 份校园事务指南，按标题切分，回答附带版本判断。
- **版本防呆**：区分 2026 现行版与 2025 废止版，旧版条款明确标注「已废止」，不再据此答复。
- **业务工具**：4 个工具——事项查询、材料清单、部门办公时间、材料预审，调用全程写日志。
- **数据驱动**：事项、材料、部门三张表来自 `data/`，与 Mock 服务同源（24 事项 / 40 材料 / 15 部门）。
- **防幻觉约束**：知识库查无记录或工具返回空时，明确回答「未查到」，拒绝编造。
- **自动化评测**：老师公开评测集 12 条，命中率 11/12（详见「评测」一节）。
- **登录与角色**：管理员 / 学生 / 老师三种身份，管理员可进后台，其他人默认只进信息查询。
- **后台管理**：用户、会话、问题追踪、预审记录、知识库五个面板，数据存 MySQL。
- **跨会话记忆**：今天没答上的问题会被登记，第二天问「昨天那个问题有答案了吗」能直接说清是哪一题。
- **文件上传入库**：支持 PDF / Markdown / TXT / DOCX，自动清洗、按内容去重、分块入库，入库后立即可被问答检索到。
- **模型切换**：页面右上角按「本地 Ollama / 云端」分组切换；本地列出已安装的对话模型（向量模型会被过滤掉），云端支持阿里云百炼 `qwen4-max` 与 DeepSeek `deepseek-chat`。

## 环境要求

- Python 3.11（最低 3.10）
- 默认使用本机 Ollama（`qwen3.5:9b`），无需联网与 API Key
- 可选：阿里云百炼 `qwen4-max`（`DASHSCOPE_API_KEY`）或 DeepSeek `deepseek-chat`（`DEEPSEEK_API_KEY`），在 `.env` 中配置 Key 后即可在页面切换
- **MySQL 8.0**（登录、会话、问题追踪、知识库分块都存在这里）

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

不配置也能跑：默认连接本机 Ollama。若要改用云端模型：

```env
# 阿里云百炼（有免费额度时优先用这个）
LLM_PROVIDER=dashscope
LLM_MODEL=qwen4-max
DASHSCOPE_API_KEY=你的Key

# 或 DeepSeek
LLM_PROVIDER=deepseek
LLM_MODEL=deepseek-chat
DEEPSEEK_API_KEY=你的Key
```

配了 Key 之后，页面右上角的模型下拉会多出「云端」一组，随时切回来也行。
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

### 4. 初始化数据库（首次运行）

Web 版需要 MySQL。建库建表与预置账号：

```bat
mysql -u root -p < db/schema.sql
```

> 若不想手敲，也可只跑一次：`python -c "from common import db, auth; db.init_db(); print(auth.seed_defaults())"`

预置账号：`admin` / `student` / `teacher`，初始密码均为 `123456`。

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

浏览器打开 `http://127.0.0.1:7861`，会先跳到登录页。

- **管理员**（`admin`）登录后进入后台：用户、会话、问题追踪、预审记录、知识库五个面板；顶部「信息查询」可切回问答页。
- **学生 / 老师**（`student` / `teacher`）登录后直接进信息查询；在地址栏手动访问 `/admin` 会被挡回首页。
- 问答页右上角可以**切换模型**：下拉按「本地 Ollama / 云端」分组，本地是已安装的对话模型（`bge-m3` 这类向量模型不会出现），云端是 `qwen4-max` 和 `deepseek-chat`，没配 Key 的会标注「未配 Key」。左侧问答，右侧把这次涉及的事项列成一张「办事条」：编号、负责部门、办理窗口、承诺时限、版本状态，遇到已废止的旧版会盖红章。
- 后台「知识库」面板可以**上传资料**：PDF / Markdown / TXT / DOCX，系统会清洗乱码、按整篇内容去重、分块入库，并同步一份到 `knowledge_base/`，上传完立刻可以被问答检索到。
- 问「我昨天那个问题有答案了吗」时，系统会查问题追踪表，直接列出之前没查到答案的问题，不再让模型现场编一段。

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
├── server.py                # 网页版服务（FastAPI：登录 / 问答 / 上传 / 后台）
├── mock_server.py           # 只读 Mock 数据服务（8103）
├── web/
│   ├── login.html           # 登录页
│   ├── index.html           # 信息查询页
│   └── admin.html           # 后台管理页
├── db/schema.sql            # MySQL 建库建表（8 张表）
├── data/                    # 事项 / 材料 / 部门三张表（与 Mock 同源）
├── knowledge_base/          # 8 份校园事务指南 Markdown + 上传同步副本（up_*.md）
├── rag/                     # 知识库解析、切分与检索器
├── common/                  # 配置、客户端、日志、工具、评测脚本
│   ├── datastore.py         # 数据层：读 data/*.json 并提供查询
│   ├── tools.py             # 4 个 Agent 业务工具
│   ├── db.py                # MySQL 连接池与初始化
│   ├── auth.py              # 账号与密码校验（pbkdf2_hmac）
│   ├── memory.py            # 会话、消息、问题追踪、预审记录
│   ├── ingestion.py         # 文件上传：清洗 / 去重 / 分块 / 入库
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
- 「昨天那个问题」按关键词识别（含「昨天 / 上次 / 那个问题 / 有答案了」等说法），不是通用语义理解；没识别到就走正常问答。
- 上传的 PDF 若是扫描件（无文字层），提取结果为空或损坏，入库会给出警告但仍可能无法检索。

## 退出码定义
- `0`：成功
- `1`：调用或评测失败
- `2`：配置错误（如缺少 API Key）
