# -*- coding: utf-8 -*-
"""轻量检索：关键词覆盖率 + TF 余弦相似度（向量检索占位）。

为什么先用这套：
- 不依赖 Ollama / BGE-M3 是否就绪，断网也能跑通评测；
- 接口与真实向量检索一致（search → Hit），第 7 天换成 Embedding
  只需要替换 `_cosine` 的分支，上层 Agent 与评测脚本不用改。

打分口径：
    score = keyword_weight * 查询词覆盖率 + cosine_weight * TF 余弦
- 中文按二元组（bigram）切词，英文/数字按单词切，过滤口语停用词；
- 低于 min_score 的片段直接丢弃，检索不到就返回空列表（让上层认怂，
  而不是把不相干内容塞给模型）；
- doc_type='facility' 的片段（大厅窗口分布）不受阈值影响，固定注入，
  保证「3 号窗口办什么」这类问题永远有依据。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Sequence

from rag.schema import Chunk

# 关键词得分与余弦得分的权重；关键词对精确术语更敏感，给更高权重。
KEYWORD_WEIGHT = 0.7
COSINE_WEIGHT = 0.3

# 低于该分数视为「没有可靠依据」；可按场景在调用处覆盖。
DEFAULT_MIN_SCORE = 0.2
DEFAULT_TOP_K = 5

# 检索时默认固定召回的文档类型（窗口/设施信息）。
DEFAULT_FORCE_DOC_TYPES: tuple[str, ...] = ("facility",)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "的", "了", "吗", "呢", "吧", "啊", "我", "你", "他", "她", "它",
        "是", "在", "有", "和", "与", "及", "或", "就", "都", "也", "还",
        "要", "想", "能", "会", "去", "办", "请问", "一下", "怎么", "怎样",
        "什么", "如何", "哪里", "哪个", "多少", "可以", "需要", "是否",
    }
)


def tokenize(text: str) -> list[str]:
    """中文二元组 + 英文/数字单词，用于关键词匹配与余弦计算。"""
    lowered = text.lower()
    tokens: list[str] = []
    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    tokens.extend(_WORD_RE.findall(lowered))
    return [token for token in tokens if token not in _STOPWORDS]


def _cosine(left: Counter[str], right: Counter[str]) -> float:
    """TF 余弦相似度，作为真实向量余弦的占位实现。"""
    if not left or not right:
        return 0.0
    common = set(left) & set(right)
    if not common:
        return 0.0
    dot = sum(left[token] * right[token] for token in common)
    norm_left = math.sqrt(sum(value * value for value in left.values()))
    norm_right = math.sqrt(sum(value * value for value in right.values()))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


@dataclass(frozen=True)
class Hit:
    """一条检索命中。

    forced=True 表示该片段是按 doc_type 固定注入的（未参与阈值过滤），
    日志与评测里要能区分「真命中」和「兜底召回」。
    """

    chunk: Chunk
    score: float
    matched_terms: tuple[str, ...]
    forced: bool = False


class Retriever:
    """内存检索器：构造时对 Chunk 预切词，search 时只做打分。"""

    def __init__(
        self,
        chunks: Sequence[Chunk],
        *,
        keyword_weight: float = KEYWORD_WEIGHT,
        cosine_weight: float = COSINE_WEIGHT,
    ) -> None:
        self._chunks: list[Chunk] = list(chunks)
        self._tokens: list[Counter[str]] = []
        for chunk in self._chunks:
            self._tokens.append(Counter(tokenize(chunk.to_embed_text())))
        self.keyword_weight = keyword_weight
        self.cosine_weight = cosine_weight

    def __len__(self) -> int:
        return len(self._chunks)

    def search(
        self,
        query: str,
        *,
        top_k: int = DEFAULT_TOP_K,
        min_score: float = DEFAULT_MIN_SCORE,
        force_doc_types: Iterable[str] = DEFAULT_FORCE_DOC_TYPES,
    ) -> list[Hit]:
        """检索相关片段；没有达到阈值的内容时返回空列表。

        参数：
            query           : 学生原问题（可含口语）。
            top_k           : 普通命中最多返回多少条。
            min_score       : 最低相关度，低于它的片段一律丢弃。
            force_doc_types : 需要固定召回的 doc_type（默认 facility）；
                              传空元组可关闭。

        注意：固定召回只在「至少有一条真实命中」时触发。
        问题完全不在知识库范围内（如问校外事项）时仍返回空列表，
        避免用窗口分布表兜底、把无关内容当成依据。
        """
        query_tokens = tokenize(query)
        if not query_tokens:
            return []

        query_counter = Counter(query_tokens)
        query_set = set(query_tokens)
        scored: list[Hit] = []
        for chunk, chunk_counter in zip(self._chunks, self._tokens):
            chunk_set = set(chunk_counter)
            matched = tuple(sorted(query_set & chunk_set))
            if not matched:
                continue
            coverage = len(matched) / len(query_set)
            score = (
                self.keyword_weight * coverage
                + self.cosine_weight * _cosine(query_counter, chunk_counter)
            )
            # 版面顺序固定，同一分数时按 chunk_id 排，保证结果可复现。
            if score >= min_score:
                scored.append(Hit(chunk=chunk, score=round(score, 4), matched_terms=matched))

        scored.sort(key=lambda hit: (-hit.score, hit.chunk.chunk_id))
        hits = scored[:top_k]

        forced_types = set(force_doc_types)
        if forced_types and hits:
            seen = {hit.chunk.chunk_id for hit in hits}
            for chunk in self._chunks:
                if chunk.doc_type in forced_types and chunk.chunk_id not in seen:
                    hits.append(
                        Hit(chunk=chunk, score=0.0, matched_terms=(), forced=True)
                    )
        return hits


def render_context(hits: Sequence[Hit], *, max_chars: int | None = None) -> str:
    """把检索结果拼成给模型的上下文。

    - 每条都带出处 citation，便于回答里标注来源；
    - 已废止片段显式加「【已废止】」，并在结尾追加换版提醒，
      防止模型把 2025 版材料清单当成现行要求。
    """
    if not hits:
        return ""

    blocks: list[str] = []
    total = 0
    has_deprecated = False
    for index, hit in enumerate(hits, start=1):
        chunk = hit.chunk
        if chunk.deprecated:
            has_deprecated = True
            marker = "【已废止·仅历史参考】"
        else:
            marker = ""
        block = f"[{index}] {chunk.citation}{marker}\n{chunk.text.strip()}"
        if max_chars is not None and total + len(block) > max_chars:
            break
        blocks.append(block)
        total += len(block)

    if has_deprecated:
        blocks.append(
            "【版本提醒】以上标注「已废止」的内容来自 2025 版指南，"
            "相关材料与时限要求已变更，答复时必须引导用户以 2026 版为准。"
        )
    return "\n\n".join(blocks)
