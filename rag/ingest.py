# -*- coding: utf-8 -*-
"""知识库解析：Markdown（含可选 YAML frontmatter）→ Chunk 列表。

解析规则：
1. 元数据优先取 frontmatter；没有 frontmatter 时，从一级标题与
   `>` 引用块里的「负责部门 / 办理时限 / 现行版本」等字段补齐，
   现有 8 份指南都是这种「无 frontmatter」写法，必须兼容。
2. 正文按 `## ` 切分；`### ` 属于当前 `## ` 章节的一部分，不再单切。
3. 第一个 `## ` 之前的引用块/提示语，抽掉元数据后若非空，
   单独作为「文档说明」片段（2025 版顶部的废止提示就靠它保留）。
4. `status: deprecated`（或标题/文件名含「废止」）只打标记，不过滤，
   用于回答「旧版怎么规定」这类历史问题。
5. `doc_type: facility`（或文件名含「窗口分布」）打 facility 标记，
   检索时固定召回，保证「几号窗口在哪」永远有依据。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import frontmatter

from rag.schema import Chunk, ChunkStatus, DocType

BASE_DIR = Path(__file__).resolve().parent.parent
KB_DIR = BASE_DIR / "knowledge_base"

_SECTION_RE = re.compile(r"^##\s+(.+?)\s*$")
_DOC_NO_PREFIX_RE = re.compile(r"^\d+[_\-]\s*")
_VERSION_RE = re.compile(r"(\d{4})\s*版")
_TITLE_TAIL_RE = re.compile(r"[（(][^（()）]*(?:版|废止)[^（()）]*[)）]")
_META_SPLIT_RE = re.compile(r"[｜|]")
_META_KV_RE = re.compile(r"^([^：:]{2,8})[：:]\s*(.+)$")

# 引用块里可识别的元数据键 → 内部字段名
_META_KEYS: dict[str, str] = {
    "负责部门": "office",
    "维护部门": "office",
    "办理时限": "processing_time",
    "办理地点": "location",
    "生效日期": "effective_date",
    "现行版本": "current_version",
    "统计周期": "current_version",
    "适用范围": "scope",
    "适用对象": "audience",
}

_VALID_DOC_TYPES: tuple[str, ...] = ("guide", "facility", "exception")
_VALID_STATUS: tuple[str, ...] = ("active", "deprecated")


def _clean_item_name(title: str) -> str:
    """去掉标题里的版本尾注，如「（2026 版）」「（2025 版，部分条款已废止）」。"""
    name = _TITLE_TAIL_RE.sub("", title).strip()
    return name or title.strip()


def _extract_h1(lines: list[str]) -> tuple[str, int]:
    """返回一级标题与所在行号；没有则返回空串与 -1。"""
    for index, line in enumerate(lines):
        if line.startswith("# "):
            return line[2:].strip(), index
    return "", -1


def _parse_meta_block(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    """解析 `>` 引用块里的 `键：值 ｜ 键：值` 元数据。

    返回（元数据字典，去掉元数据后的普通文本行）。
    未识别的键按原文保留，避免丢掉「【重要提示】」这类有效内容。
    """
    meta: dict[str, str] = {}
    remainder: list[str] = []
    for line in lines:
        text = line[1:].strip() if line.startswith(">") else line.strip()
        if not text:
            continue
        kept: list[str] = []
        for part in _META_SPLIT_RE.split(text):
            part = part.strip()
            if not part:
                continue
            match = _META_KV_RE.match(part)
            if match and match.group(1).strip() in _META_KEYS:
                meta[_META_KEYS[match.group(1).strip()]] = match.group(2).strip()
                continue
            kept.append(part)
        if kept:
            remainder.append("；".join(kept))
    return meta, remainder


def _split_sections(body: str) -> tuple[list[str], list[tuple[str, str]]]:
    """按 `## ` 切分正文，返回（首个二级标题前的行，[(章节标题, 正文), ...]）。"""
    lines = body.splitlines()
    preamble: list[str] = []
    sections: list[tuple[str, str]] = []
    current_title: str | None = None
    current_lines: list[str] = []

    for line in lines:
        match = _SECTION_RE.match(line)
        if match:
            if current_title is not None:
                sections.append((current_title, "\n".join(current_lines).strip()))
            current_title = match.group(1).strip()
            current_lines = []
            continue
        if current_title is None:
            preamble.append(line)
        else:
            current_lines.append(line)

    if current_title is not None:
        sections.append((current_title, "\n".join(current_lines).strip()))
    return preamble, sections


def _infer_version(title: str, meta: dict[str, str], meta_block: dict[str, str]) -> str:
    """版本优先级：frontmatter > 标题年份 > 引用块「现行版本/生效日期」。"""
    version = str(meta.get("version", "")).strip()
    if version:
        return version
    match = _VERSION_RE.search(title)
    if match:
        return f"{match.group(1)}版"
    return meta_block.get("current_version") or meta_block.get("effective_date") or ""


def _infer_status(title: str, filename: str, meta: dict[str, str]) -> ChunkStatus:
    raw = str(meta.get("status", "")).strip().lower()
    if raw in _VALID_STATUS:
        return raw  # type: ignore[return-value]
    if "废止" in title or "废止" in filename:
        return "deprecated"
    return "active"


def _infer_doc_type(filename: str, meta: dict[str, str]) -> DocType:
    raw = str(meta.get("doc_type", "")).strip().lower()
    if raw in _VALID_DOC_TYPES:
        return raw  # type: ignore[return-value]
    if "窗口分布" in filename or "设施" in filename:
        return "facility"
    if "退件" in filename or "异常" in filename:
        return "exception"
    return "guide"


def _infer_aliases(name: str, filename: str, meta: dict[str, str]) -> tuple[str, ...]:
    """别名优先取 frontmatter；否则用「文件名去掉编号与版本」补一个。"""
    raw = meta.get("aliases")
    if isinstance(raw, (list, tuple)):
        items = [str(item).strip() for item in raw]
    elif isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[,，、]", raw)]
    else:
        items = []

    stem = _DOC_NO_PREFIX_RE.sub("", Path(filename).stem)
    stem = stem.replace("_", "")
    items.extend([name, _clean_item_name(stem)])

    deduped: list[str] = []
    for item in items:
        if item and item not in deduped:
            deduped.append(item)
    return tuple(deduped)


def ingest_file(path: str | Path) -> list[Chunk]:
    """解析单个 Markdown 文件，返回按原文顺序排列的 Chunk 列表。"""
    path = Path(path)
    post = frontmatter.load(path)
    meta: dict[str, Any] = dict(post.metadata or {})
    body = post.content or ""

    preamble, sections = _split_sections(body)
    title, h1_index = _extract_h1(preamble)

    # 二级标题之前的内容：跳过一级标题行，其余按引用块解析元数据
    head_lines = [
        line for index, line in enumerate(preamble) if index != h1_index
    ]
    meta_block, head_text = _parse_meta_block(head_lines)

    doc_type = _infer_doc_type(path.name, meta)
    status = _infer_status(title, path.name, meta)
    version = _infer_version(title, meta, meta_block)
    name = str(meta.get("item_name", "")).strip() or _clean_item_name(title) or path.stem
    item_id = str(meta.get("item_id", "")).strip()
    office = str(meta.get("office", "")).strip() or meta_block.get("office", "")
    processing_time = (
        str(meta.get("processing_time", "")).strip()
        or meta_block.get("processing_time", "")
    )
    aliases = _infer_aliases(name, path.name, meta)

    raw_chunks: list[tuple[str, str]] = []
    if head_text:
        raw_chunks.append(("文档说明", "\n".join(head_text)))
    raw_chunks.extend((section, text) for section, text in sections if text)

    chunks: list[Chunk] = []
    for index, (section, text) in enumerate(raw_chunks, start=1):
        chunks.append(
            Chunk(
                chunk_id=f"{path.stem}#{index:02d}",
                item_id=item_id,
                item_name=name,
                aliases=aliases,
                section=section,
                text=text,
                version=version,
                status=status,
                doc_type=doc_type,
                office=office,
                processing_time=processing_time,
                source=path.name,
            )
        )
    return chunks


def load_chunks(kb_dir: str | Path = KB_DIR) -> list[Chunk]:
    """解析知识库目录下全部 Markdown，返回按文件名排序的 Chunk 列表。"""
    kb_path = Path(kb_dir)
    if not kb_path.is_dir():
        raise FileNotFoundError(f"知识库目录不存在：{kb_path}")

    chunks: list[Chunk] = []
    for md_file in sorted(kb_path.glob("*.md")):
        if md_file.is_file():
            chunks.extend(ingest_file(md_file))
    return chunks
