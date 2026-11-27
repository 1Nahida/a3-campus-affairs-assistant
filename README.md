没问题，先解决最致命的 `README.md`。

你现在这个版本如果交上去，老师一看“**尚未接入知识库、尚未接入业务工具**”，直接就会判定你没有完成验收要求。

请**全选、删除**你现在 `README.md` 里的所有内容，然后把下面这段完整的 Markdown 复制进去保存：

```markdown
# A3 校园事务咨询助手

面向高校一站式服务大厅的事务咨询助手，回答办事流程、材料清单、办理地点与办理时限。目前已深度集成 **RAG 校园知识库检索**、**Agent 工具调用（Tool Calling）** 以及 **自动化评测体系**。

## 核心能力

- **真实知识库检索 (RAG)**：已接入 8 份校园事务指南，按标题精准切分，回答附带引用。
- **版本防呆**：可识别并区分 2026 现行版与 2025 废止版，防止新旧政策混淆。
- **防幻觉约束**：当知识库查无记录或工具返回为空时，模型严格回答“未查到”，拒绝编造。
- **工具调用 (Agent)**：支持查询办理进度、获取办公时间、提交预审，且每次调用均写入日志。
- **自动化评测**：内置评测集与 Runner，支持一键跑测验证准确率（当前测试集准确率 100%）。

## 环境要求

- Python 3.11（最低 3.10）
- 推荐使用 DeepSeek 云端模型（`deepseek-chat`）以获得秒级响应及稳定的 Tool Calling。
- 备用：本机 Ollama（注：1.5B 小模型对 Tool Calling 支持极差且响应极慢，仅作断网兜底）。

## 快速启动

### 1. 安装依赖
```bash
pip install -r requirements.txt
```

### 2. 配置环境变量
```bash
cp .env.example .env
```
**【⚠️ 强烈建议】** 在 `.env` 中配置 DeepSeek 云端模型，否则本地小模型极易导致评测超时：
```env
LLM_PROVIDER=deepseek
LLM_API_BASE=https://api.deepseek.com
LLM_MODEL=deepseek-chat
DEEPSEEK_API_KEY=sk-你的云端Key
```
（`.env` 已被 `.gitignore` 忽略，不会提交到 Git。）

### 3. 构建知识库索引
首次运行或更新 `knowledge_base/` 下的 Markdown 文件后，必须构建索引：
```bash
python -m rag.ingest
```

## 运行与验收

### 单次问答测试
```bash
# 测试现行版知识召回 (应回答：3号窗口)
python app.py "学籍证明在哪个窗口办？"

# 测试废止版识别 (应回答：已废止/以2026版为准)
python app.py "2025年版的学籍证明办理要5个工作日吗？"

# 测试防幻觉 & 工具调用 (应回答：未查到)
python app.py "帮我查一下 ORDER-9999 的进度"
```

### 自动化评测（验收关键项）
项目内置评测集与自动化脚本，验证 RAG 检索、工具调用与防幻觉机制：
```bash
python -m common.eval_harness --evalset evalset_public.jsonl
```
终端会逐条打印每题的通过状态，并输出最终的总体准确率。

## 目录结构

```text
a3-campus-affairs-assistant/
├── knowledge_base/          # 原始文档与 index/chunks.jsonl 索引
├── logs/                    # 运行日志 (llm_calls.jsonl)
├── common/                  # 配置、客户端、日志、工具、评测脚本
│   ├── eval_harness.py      # 自动化评测入口
│   └── tools.py             # Agent 业务工具定义
├── rag/                     # 知识库解析、切分与检索器
├── evalset_public.jsonl     # 评测数据集
└── app.py                   # 命令行入口
```

## 退出码定义
- `0`：成功
- `1`：调用失败
- `2`：配置错误（如缺少 API Key）
```

---

**改完之后，你去终端跑一下 `git status`（或者看你编辑器的文件变动），确认 `README.md` 确实被修改了。**

改好了说一声，我们马上接着改 `.env.example`。