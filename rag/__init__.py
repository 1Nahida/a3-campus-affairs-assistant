# -*- coding: utf-8 -*-
"""RAG 模块：知识库切分（ingest）、数据模型（schema）与检索（retriever）。

当前阶段只做「本地 Markdown → Chunk → 关键词检索」，
向量检索（BGE-M3）先以 TF 余弦占位，接口保持不变便于后续替换。
"""

from rag.ingest import KB_DIR, ingest_file, load_chunks
from rag.retriever import Hit, Retriever, tokenize
from rag.schema import Chunk

__all__ = [
    "Chunk",
    "Hit",
    "Retriever",
    "KB_DIR",
    "ingest_file",
    "load_chunks",
    "tokenize",
]
