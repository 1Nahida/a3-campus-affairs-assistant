# -*- coding: utf-8 -*-
"""RAG 数据模型：检索单元 Chunk。

设计约定：
1. Chunk 是不可变对象，切分后不再修改，便于缓存与并发检索。
2. 字段只保留「回答需要引用的元数据 + 原文」，不塞业务规则。
3. 已废止文档不丢弃，用 status 标记，由上层决定是否提示历史版本。
4. to_embed_text() 是唯一的「检索文本」出口：
   关键词检索与后续向量 Embedding 使用同一份文本，避免两套口径。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# 文档类型：办事指南 / 大厅设施与窗口 / 异常与退件说明
DocType = Literal["guide", "facility", "exception"]

# 版本状态：现行有效 / 已废止（含部分废止）
ChunkStatus = Literal["active", "deprecated"]

DOC_TYPE_LABELS: dict[str, str] = {
    "guide": "办事指南",
    "facility": "大厅设施",
    "exception": "异常说明",
}


@dataclass(frozen=True)
class Chunk:
    """知识库切分后的最小检索单元（通常对应一个 `##` 章节）。

    字段说明：
        chunk_id        : 稳定唯一标识，形如 `01_学籍证明办理指南_2026版#03`。
        item_id         : 事项编号（如 ITEM-0001）；非事项文档为空串，不臆造。
        item_name       : 事项/文档名称，同时用于检索与回答引用。
        aliases         : 别名，补充口语说法（旧版、窗口分布等）。
        section         : 章节标题（`##` 标题，去掉序号前缀前的原文）。
        text            : 章节正文，已做空白归一化。
        version         : 版本标识，如 `2026版`、`2025版`、`2026-09`。
        status          : active / deprecated；deprecated 保留但不参与「现行要求」。
        doc_type        : guide / facility / exception。
        office          : 负责部门（来自元数据，缺失为空串）。
        processing_time : 办理时限原文（缺失为空串）。
        source          : 来源文件名，用于回答标注出处。
    """

    chunk_id: str
    item_id: str
    item_name: str
    aliases: tuple[str, ...]
    section: str
    text: str
    version: str
    status: ChunkStatus
    doc_type: DocType
    office: str
    processing_time: str
    source: str = ""

    @property
    def deprecated(self) -> bool:
        """是否来自已废止版本。"""
        return self.status == "deprecated"

    @property
    def is_facility(self) -> bool:
        """是否为大厅窗口/设施类片段（检索时固定召回）。"""
        return self.doc_type == "facility"

    @property
    def citation(self) -> str:
        """回答里可读的出处，如「《学籍证明办理指南》· 二、材料清单（2026版）」。"""
        parts = [f"《{self.item_name}》"]
        if self.section:
            parts.append(f"· {self.section}")
        if self.version:
            parts.append(f"（{self.version}）")
        return "".join(parts)

    def to_embed_text(self) -> str:
        """生成检索文本：元数据抬头 + 正文。

        抬头补上事项名、别名、章节、版本、部门与时限，
        让「报销多久能到账」这类只含口语词的问句也能命中。
        已废止片段额外带「已废止」字样，便于关键词检索识别旧版。
        """
        header: list[str] = [self.item_name]
        other_aliases = [a for a in self.aliases if a and a != self.item_name]
        if other_aliases:
            header.append("别名：" + "、".join(other_aliases))
        if self.section:
            header.append("章节：" + self.section)
        if self.version:
            header.append("版本：" + self.version)
        if self.deprecated:
            header.append("状态：已废止，仅作历史参考")
        if self.office:
            header.append("负责部门：" + self.office)
        if self.processing_time:
            header.append("办理时限：" + self.processing_time)
        return "\n".join(header) + "\n\n" + self.text.strip()
