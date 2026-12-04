# -*- coding: utf-8 -*-
"""文件上传 → 清洗 → 去重 → 分块 → 入库。

解析与分块逻辑复用自个人知识库项目（PKA）的 `ingestion.py`，两处改动：
- PDF 解析从 PyMuPDF 换成 pypdf（少一个重依赖，pypdf 已随环境安装）
- 写入目标从 Chroma 换成本项目 MySQL 的 kb_docs / kb_chunks

去重按「整篇文本 sha256」判断：同一份文件再传一次不会重复入库；
同名但内容变了，则把旧文档归档、写入新版本。
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import db

SUPPORTED_EXTS = {".pdf", ".md", ".markdown", ".txt", ".docx"}

# 上传入库的文档会同时写一份到 knowledge_base/，让现有 RAG 检索能立刻读到
# （rag/ingest.py 只扫 knowledge_base/*.md，不递归子目录）。
BASE_DIR = Path(__file__).resolve().parent.parent
KB_DIR = BASE_DIR / "knowledge_base"

CHUNK_SIZE = 700
CHUNK_OVERLAP = 120

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_GARBLED_RE = re.compile(r"[\ufffd\ufeff\u200b-\u200f\ue000-\uf8ff]")

_DAMAGE_CHARS = frozenset("\u00b7\u2022\u2027\u2219\u25cf\u25aa\u25a0\u25a1\u25af\ufffd")
_DAMAGE_MIN_COUNT = 10
_DAMAGE_MIN_RATIO = 0.30


@dataclass
class IngestResult:
    filename: str
    status: str = "ok"          # ok / duplicate / error
    doc_id: int | None = None
    title: str = ""
    chunks: int = 0
    chars: int = 0
    pages: int | None = None
    elapsed_sec: float = 0.0
    message: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def clean_text(text: str) -> str:
    """去乱码、去控制字符、统一换行、压缩空行。"""
    text = text or ""
    text = _GARBLED_RE.sub("", text)
    text = _CONTROL_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = _MULTI_NL_RE.sub("\n\n", text)
    return text.strip()


def detect_text_damage(text: str) -> tuple[int, float]:
    """检测 PDF 字体缺字造成的静默损坏（每字被替换成点号）。"""
    t = text or ""
    non_ascii = [ch for ch in t if ord(ch) > 127 and not ch.isspace()]
    if not non_ascii:
        return 0, 0.0
    bad = sum(1 for ch in non_ascii if ch in _DAMAGE_CHARS)
    return bad, bad / len(non_ascii)


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """按段落边界合并分块，相邻块保留 overlap 字符重叠，避免句子被拦腰截断。"""
    text = clean_text(text)
    if not text:
        return []
    if overlap >= chunk_size:
        overlap = chunk_size // 5

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(para) > chunk_size:
            if buf:
                chunks.append(buf)
                buf = ""
            i = 0
            while i < len(para):
                seg = para[i:i + chunk_size]
                if len(seg) > 40:
                    chunks.append(seg)
                else:
                    buf = seg
                i += chunk_size - overlap
            continue
        if buf and len(buf) + len(para) + 2 > chunk_size:
            chunks.append(buf)
            tail = buf[-overlap:] if overlap else ""
            buf = (tail + "\n\n" + para).strip()
        else:
            buf = f"{buf}\n\n{para}".strip() if buf else para
    if buf and (len(buf) > 40 or not chunks):
        chunks.append(buf)
    return [c for c in (clean_text(c) for c in chunks) if c]


def parse_file(path: Path) -> tuple[str, list[str] | None]:
    """解析为 (全文, 按页文本)；非 PDF 的按页为 None。"""
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception:  # 单页失败不影响整篇
                pages.append("")
        return clean_text("\n\n".join(pages)), [clean_text(p) for p in pages]
    if ext == ".docx":
        from docx import Document as DocxDocument

        doc = DocxDocument(str(path))
        parts = []
        for para in doc.paragraphs:
            t = para.text.strip()
            if not t:
                continue
            style = para.style.name if para.style is not None else ""
            if style.lower().startswith("heading"):
                t = "# " + t
            parts.append(t)
        return clean_text("\n\n".join(parts)), None
    raw = path.read_text(encoding="utf-8", errors="replace")
    return clean_text(raw), None


def slugify(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").strip()
    t = re.sub(r"[^\w\u4e00-\u9fff]+", "_", t, flags=re.UNICODE)
    return t.strip("_")[:40] or "unknown"


_FRONTMATTER_RE = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_FM_TITLE_RE = re.compile(r"^title[ \t]*:[ \t]*(.+)$", re.M)


def split_frontmatter(text: str) -> tuple[str, str]:
    """拆出 YAML frontmatter，返回 (frontmatter 里的 title, 正文)。

    带 frontmatter 的 Markdown 首行是 `---`，不拆的话标题会被解析成「---」，
    正文里也会残留 `title:` / `dept:` 这类元数据，污染检索分块。
    """
    raw = text or ""
    matched = _FRONTMATTER_RE.match(raw)
    if not matched:
        return "", raw
    block = matched.group(1)
    body = raw[matched.end():]
    title_hit = _FM_TITLE_RE.search(block)
    title = title_hit.group(1).strip().strip("\"'").strip() if title_hit else ""
    return title, body


def extract_title(filename: str, text: str) -> str:
    """优先取 frontmatter title、Markdown 标题，回退首行，再回退文件名。"""
    fm_title, body = split_frontmatter(text)
    if 2 <= len(fm_title) <= 80:
        return fm_title

    for line in (body or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            heading = re.sub(r"^#{1,6}\s*", "", line).strip()
            if 2 <= len(heading) <= 80:
                return heading
            continue
        # 非标题行只有「看起来像标题」时才采用：排除分隔线、引用、列表、表格
        if line.startswith((">", "|", "-", "*", "+", "```", "---")):
            break
        if 2 <= len(line) <= 80:
            return line
        break
    return Path(filename).stem


def text_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def ingest_file(file_path: str | Path, filename: str | None = None,
                dept: str = "", uploaded_by: int | None = None) -> IngestResult:
    """完整入库流程。返回 IngestResult，status 为 ok / duplicate / error。"""
    path = Path(file_path)
    name = filename or path.name
    t0 = time.time()
    result = IngestResult(filename=name)

    if path.suffix.lower() not in SUPPORTED_EXTS:
        result.status = "error"
        result.message = f"不支持的文件格式：{path.suffix}（支持 pdf / md / txt / docx）"
        return result

    try:
        full_text, pages = parse_file(path)
    except Exception as exc:  # noqa: BLE001 - 解析失败要如实返回
        result.status = "error"
        result.message = f"解析失败：{type(exc).__name__}: {exc}"
        result.elapsed_sec = time.time() - t0
        return result

    # frontmatter 只用来取标题，正文里不该带着 title/version 这些元数据去分块
    fm_title, full_text = split_frontmatter(full_text)

    if not clean_text(full_text):
        result.status = "error"
        result.message = "解析后没有有效文本（可能是扫描件或空白文档）"
        result.elapsed_sec = time.time() - t0
        return result

    bad, ratio = detect_text_damage(full_text)
    if bad >= _DAMAGE_MIN_COUNT and ratio >= _DAMAGE_MIN_RATIO:
        result.warnings.append(
            f"提取文本疑似损坏：{bad} 个占位字符（占非 ASCII 的 {ratio:.0%}），"
            f"可能是扫描件或字体缺字，检索质量会受影响"
        )

    content_hash = text_hash(full_text)
    dup = db.query_one(
        "SELECT id, title, chunks FROM kb_docs WHERE content_hash = %s", (content_hash,)
    )
    if dup:
        result.status = "duplicate"
        result.doc_id = int(dup["id"])
        result.title = dup["title"]
        result.chunks = int(dup["chunks"])
        result.message = f"内容与已有文档《{dup['title']}》完全相同，未重复入库"
        result.elapsed_sec = time.time() - t0
        return result

    result.title = fm_title if 2 <= len(fm_title) <= 80 else extract_title(name, full_text)

    # 同名旧文档归档，避免同一份指南出现两个「现行」版本
    older = db.query(
        "SELECT id FROM kb_docs WHERE filename = %s AND status = 'active'", (name,)
    )
    for row in older:
        db.execute("UPDATE kb_docs SET status = 'archived' WHERE id = %s", (row["id"],))

    chunk_records: list[dict] = []
    if pages is not None:
        result.pages = len(pages)
        for pno, page_text in enumerate(pages, start=1):
            for c in chunk_text(page_text):
                chunk_records.append({"content": c, "page": pno})
    else:
        for c in chunk_text(full_text):
            chunk_records.append({"content": c, "page": None})

    if not chunk_records:
        result.status = "error"
        result.message = "分块后没有内容"
        result.elapsed_sec = time.time() - t0
        return result

    doc_id = db.execute(
        "INSERT INTO kb_docs (filename, title, dept, content_hash, chars, chunks, uploaded_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (name, result.title, dept or "", content_hash, len(full_text), len(chunk_records), uploaded_by),
    )
    db.execute_many(
        "INSERT INTO kb_chunks (doc_id, idx, content, page) VALUES (%s,%s,%s,%s)",
        [(doc_id, i, r["content"], r["page"]) for i, r in enumerate(chunk_records)],
    )

    # 同步一份给 RAG 目录，上传完立刻可被问答检索到
    rag_file = _write_rag_copy(doc_id, result.title, full_text)
    if rag_file:
        try:
            db.execute("UPDATE kb_docs SET rag_file = %s WHERE id = %s", (rag_file, doc_id))
        except db.DBError:
            pass  # 老库没有该列时不影响主流程

    result.doc_id = doc_id
    result.chunks = len(chunk_records)
    result.chars = len(full_text)
    result.elapsed_sec = time.time() - t0
    result.message = f"已入库 {len(chunk_records)} 段，共 {len(full_text)} 字"
    return result


def _write_rag_copy(doc_id: int, title: str, text: str) -> str:
    """把上传正文写进 knowledge_base/，文件名带 doc_id 防止互相覆盖。"""
    try:
        KB_DIR.mkdir(exist_ok=True)
        filename = f"up_{doc_id}_{slugify(title)}.md"
        body = f"# {title}\n\n{text}\n"
        (KB_DIR / filename).write_text(body, encoding="utf-8")
        return filename
    except Exception:  # noqa: BLE001 - 写不进去只影响检索同步，不阻断入库
        return ""


def sync_kb_dir() -> dict:
    """把 knowledge_base/ 下已有 Markdown 同步进数据库，供后台知识库面板展示。

    只补库里没有的内容（按整篇 sha256 去重），不回写 rag 副本，
    避免内置文件被复制成 up_*.md。同步失败不影响服务启动。
    """
    stats = {"added": 0, "skipped": 0, "failed": 0}
    if not KB_DIR.is_dir():
        return stats
    for path in sorted(KB_DIR.glob("*.md")):
        if not path.is_file():
            continue
        try:
            text = clean_text(path.read_text(encoding="utf-8", errors="replace"))
            chunks = chunk_text(text) if text else []
            if not text or not chunks:
                stats["skipped"] += 1
                continue
            content_hash = text_hash(text)
            # 已经登记过 rag_file 的说明是上传生成的副本，不能再当成新文档入库，
            # 否则每次重启都会多出一份重复记录（副本带「# 标题」前缀，哈希对不上）
            if db.query_one("SELECT id FROM kb_docs WHERE rag_file = %s", (path.name,)):
                stats["skipped"] += 1
                continue
            if db.query_one(
                "SELECT id FROM kb_docs WHERE content_hash = %s", (content_hash,)
            ):
                stats["skipped"] += 1
                continue
            title = extract_title(path.name, text)
            doc_id = db.execute(
                "INSERT INTO kb_docs (filename, title, content_hash, chars, chunks, rag_file) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (path.name, title, content_hash, len(text), len(chunks), path.name),
            )
            db.execute_many(
                "INSERT INTO kb_chunks (doc_id, idx, content, page) VALUES (%s,%s,%s,%s)",
                [(doc_id, i, c, None) for i, c in enumerate(chunks)],
            )
            stats["added"] += 1
        except Exception:  # noqa: BLE001 - 单个文件失败不影响其余同步
            stats["failed"] += 1
    return stats


def list_docs(limit: int = 100, status: str | None = None) -> list[dict]:
    if status:
        return db.query(
            "SELECT d.*, u.username FROM kb_docs d LEFT JOIN users u ON u.id = d.uploaded_by "
            "WHERE d.status = %s ORDER BY d.created_at DESC LIMIT %s",
            (status, limit),
        )
    return db.query(
        "SELECT d.*, u.username FROM kb_docs d LEFT JOIN users u ON u.id = d.uploaded_by "
        "ORDER BY d.created_at DESC LIMIT %s",
        (limit,),
    )


def delete_doc(doc_id: int) -> bool:
    """硬删文档与其分块，并清掉 RAG 目录里的同步副本（后台用）。"""
    row = db.query_one("SELECT id, title, rag_file FROM kb_docs WHERE id = %s", (doc_id,))
    if not row:
        return False
    db.execute("DELETE FROM kb_docs WHERE id = %s", (doc_id,))
    rag_file = row.get("rag_file") if isinstance(row, dict) else None
    if rag_file:
        try:
            (KB_DIR / rag_file).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
    return True


def doc_chunks(doc_id: int, limit: int = 200) -> list[dict]:
    return db.query(
        "SELECT idx, content, page FROM kb_chunks WHERE doc_id = %s ORDER BY idx LIMIT %s",
        (doc_id, limit),
    )
