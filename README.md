# A3 校园事务咨询助手

面向高校一站式服务大厅的事务咨询助手，回答办事流程、材料清单、办理地点与办理时限。

当前处于**最小可运行阶段**：只有命令行问答入口，尚未接入校园知识库与业务工具。

## 当前能力

- `python app.py` 发起一次问答，与本机 Ollama 模型对话
- 启动前读取 `.env` 并校验模型配置是否完整
- 每次调用写入 `logs/llm_calls.jsonl`（不含密钥，不写完整对话内容）
- 回答带「没有可靠依据就明确说不确定」的约束

**注意**：尚未接入知识库，回答不含真实校园业务信息，不作为办事依据。

## 环境要求

- Python 3.11（最低 3.10）
- 本机 Ollama，默认模型 `qwen3.5:9b`
- 可选：DeepSeek 云端模型作为备用

## 安装依赖

```bash
pip install -r requirements.txt
```

## 配置

```bash
cp .env.example .env
```

默认使用本地 Ollama，以下三项留空即回退预设：

```
LLM_PROVIDER=ollama
LLM_API_BASE=          # 回退 http://127.0.0.1:11434/v1
LLM_MODEL=             # 回退 qwen3.5:9b
OLLAMA_API_KEY=        # 本地不需要，留空即可
```

切换到 DeepSeek：把 `LLM_PROVIDER` 等三项改成云端值，并填写 `DEEPSEEK_API_KEY`。

`.env` 已被 `.gitignore` 忽略，不要提交。

## 运行

```bash
python app.py                            # 使用内置测试问题
python app.py "学籍证明在哪个窗口办？"     # 自定义问题
```

退出码：`0` 成功 · `2` 配置错误 · `1` 调用失败。

## 环境自检

```bash
python -m common.env_check
python -m common.env_check --strict
python -m common.env_check --json
```

## 尚未实现

- 知识库与检索（RAG）
- 四个业务工具：事项查询、材料清单、办公时间、预审提交
- Mock 数据服务接入
- Web 界面
- 多轮对话与工具调用循环
