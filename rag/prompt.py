# -*- coding: utf-8 -*-
"""Agent 提示词与知识库上下文拼装。

拆成独立模块的原因：system prompt 是「回答规范」，需要和编排逻辑分开，
后续接 Web 界面或多轮对话时复用同一份提示词，避免两处口径不一致。
"""

from __future__ import annotations

# 中性业务约束：只写角色、依据与安全边界，不写具体窗口/材料/时限。
SYSTEM_PROMPT = (
    "你是高校一站式服务大厅的校园事务咨询助手，服务对象是在校学生。\n"
    "【必须遵守】\n"
    "1. 只依据提供的工具返回和知识库参考资料回答；没有依据就明确说不知道。\n"
    "2. 工具返回 ok=false、status 为 not_found / deprecated / unknown / error，"
    "或工具结果为空时，必须如实回答「未查到」，"
    "严禁编造窗口、材料、时限、部门、编号或办理结果。\n"
    "3. 参考资料标注「已废止」时，只能用于解释历史版本，"
    "必须提示以 2026 版为准，不得复述旧版材料与时限作为办理依据。\n"
    "4. 回答先给结论，再列材料或步骤，控制在 400 字以内。\n"
    "5. 不承诺办理结果或加急，不查询他人信息，不代替学生提交正式申请；"
    "预审提交不等于受理。\n"
    "6. 回答末尾提示「以窗口受理为准」。"
)

STAGE_NOTICE = "（依据知识库与本地 Mock 业务工具回答，最终以窗口受理为准）"

_NO_CONTEXT_NOTICE = (
    "【本轮检索】知识库没有检索到相关片段。"
    "涉及具体窗口、材料、时限时，必须说明无法确认，不得凭常识补全。"
)


def build_system_prompt(context: str = "") -> str:
    """在固定回答规范后拼接本轮知识库召回结果。"""
    context = (context or "").strip()
    if not context:
        return SYSTEM_PROMPT + "\n\n" + _NO_CONTEXT_NOTICE
    return SYSTEM_PROMPT + "\n\n【知识库参考资料】\n" + context
