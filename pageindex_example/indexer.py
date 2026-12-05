from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from .models import IndexedChunk, PageDocument

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]{2,}")
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "into", "are", "was", "were", "have",
    "has", "had", "you", "but", "not", "can", "all", "any", "how", "its", "out", "our", "their", "about",
}
_PAGE_MARKER_RE = re.compile(
    r"(?:\f|<!--\s*page:\s*(\d+)\s*-->|\[\[page:\s*(\d+)\]\]|^---\s*page\s+(\d+)\s*---$)",
    flags=re.IGNORECASE | re.MULTILINE,
)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")


def _tokenize(text: str) -> List[str]:
    tokens = [t.lower() for t in _TOKEN_RE.findall(text)]
    return [t for t in tokens if t not in _STOPWORDS]


def split_pages(doc: PageDocument) -> List[Tuple[int, str]]:
    """Split a document into (1-based page_number, page_text) tuples preserving explicit page boundaries."""
    if doc.pages is not None:
        return [(idx + 1, page_text) for idx, page_text in enumerate(doc.pages) if page_text and page_text.strip()]

    content = doc.content or ""
    if not content.strip():
        return []

    matches = list(_PAGE_MARKER_RE.finditer(content))
    if not matches:
        return [(1, content)]

    pages: List[Tuple[int, str]] = []
    # Content before first marker belongs to page 1 if non-empty.
    first_prefix = content[: matches[0].start()].strip()
    if first_prefix:
        pages.append((1, first_prefix))

    next_auto_page = (pages[-1][0] + 1) if pages else 1
    for idx, match in enumerate(matches):
        explicit_num = next((g for g in match.groups() if g is not None), None)
        page_num = int(explicit_num) if explicit_num is not None else next_auto_page
        next_auto_page = page_num + 1

        body_start = match.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        body = content[body_start:body_end].strip()
        if body:
            pages.append((page_num, body))

    return pages


def _parse_page_blocks(page_text: str) -> List[Tuple[str, str, bool]]:
    """Parse a single page into (section_path, block_text, is_table) blocks."""
    heading_stack: List[Tuple[int, str]] = []
    blocks: List[Tuple[str, str, bool]] = []
    lines = page_text.splitlines()
    i = 0

    def current_section() -> str:
        return " > ".join(title for _, title in heading_stack)

    paragraph_lines: List[str] = []

    def flush_paragraph() -> None:
        if paragraph_lines:
            text = "\n".join(paragraph_lines).strip()
            if text:
                blocks.append((current_section(), text, False))
            paragraph_lines.clear()

    while i < len(lines):
        line = lines[i]
        heading_match = _HEADING_RE.match(line.strip())
        if heading_match:
            flush_paragraph()
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            i += 1
            continue

        if _TABLE_ROW_RE.match(line):
            flush_paragraph()
            table_lines = [line.rstrip()]
            i += 1
            while i < len(lines) and _TABLE_ROW_RE.match(lines[i]):
                table_lines.append(lines[i].rstrip())
                i += 1
            blocks.append((current_section(), "\n".join(table_lines), True))
            continue

        if not line.strip():
            flush_paragraph()
            i += 1
            continue

        paragraph_lines.append(line.strip())
        i += 1

    flush_paragraph()
    return blocks


def _format_citation(title: str, url: str, page_number: int, section_path: str) -> str:
    parts = [title, f"p.{page_number}"]
    if section_path:
        parts.append(section_path)
    parts.append(url)
    return " | ".join(parts)


class PageIndexer:
    def __init__(self, chunk_size_words: int = 120, overlap_words: int = 20):
        if chunk_size_words <= 0:
            raise ValueError("chunk_size_words must be > 0")
        if overlap_words < 0:
            raise ValueError("overlap_words must be >= 0")
        if overlap_words >= chunk_size_words:
            raise ValueError("overlap_words must be < chunk_size_words")

        self.chunk_size_words = chunk_size_words
        self.overlap_words = overlap_words
        self.chunks: List[IndexedChunk] = []
        self._idf: Dict[str, float] = {}
        self._chunk_vectors: List[Dict[str, float]] = []

    def _split_long_block(self, text: str) -> List[str]:
        words = text.split()
        if not words:
            return []
        if len(words) <= self.chunk_size_words:
            return [" ".join(words)]

        snippets: List[str] = []
        step = self.chunk_size_words - self.overlap_words
        start = 0
        while start < len(words):
            end = min(start + self.chunk_size_words, len(words))
            snippet = " ".join(words[start:end]).strip()
            if snippet:
                snippets.append(snippet)
            if end >= len(words):
                break
            start += step
        return snippets

    def chunk_document(self, doc: PageDocument) -> List[IndexedChunk]:
        pages = split_pages(doc)
        if not pages:
            return []

        chunks: List[IndexedChunk] = []
        chunk_idx = 0

        for page_number, page_text in pages:
            blocks = _parse_page_blocks(page_text)
            if not blocks:
                continue

            # Group consecutive blocks within the same (page_number, section_path)
            # while keeping Markdown tables atomic and never crossing page boundaries.
            current_section = blocks[0][0]
            buffer_parts: List[str] = []
            buffer_words = 0
            buffer_has_table = False

            def emit_buffer() -> None:
                nonlocal chunk_idx, buffer_parts, buffer_words, buffer_has_table
                if not buffer_parts:
                    return
                combined = "\n\n".join(buffer_parts).strip()
                if combined:
                    chunks.append(
                        IndexedChunk(
                            chunk_id=f"{doc.url}#p{page_number}-chunk-{chunk_idx}",
                            page_title=doc.title,
                            page_url=doc.url,
                            category=doc.category,
                            text=combined,
                            page_number=page_number,
                            section_path=current_section,
                            contains_table=buffer_has_table,
                            citation=_format_citation(doc.title, doc.url, page_number, current_section),
                        )
                    )
                    chunk_idx += 1
                buffer_parts = []
                buffer_words = 0
                buffer_has_table = False

            for section_path, block_text, is_table in blocks:
                if section_path != current_section:
                    emit_buffer()
                    current_section = section_path

                if is_table:
                    table_words = len(block_text.split())
                    if buffer_parts and buffer_words + table_words > self.chunk_size_words:
                        emit_buffer()
                    buffer_parts.append(block_text)
                    buffer_words += table_words
                    buffer_has_table = True
                    if buffer_words >= self.chunk_size_words:
                        emit_buffer()
                    continue

                block_words = len(block_text.split())
                if block_words > self.chunk_size_words:
                    emit_buffer()
                    for snippet in self._split_long_block(block_text):
                        chunks.append(
                            IndexedChunk(
                                chunk_id=f"{doc.url}#p{page_number}-chunk-{chunk_idx}",
                                page_title=doc.title,
                                page_url=doc.url,
                                category=doc.category,
                                text=snippet,
                                page_number=page_number,
                                section_path=current_section,
                                contains_table=False,
                                citation=_format_citation(doc.title, doc.url, page_number, current_section),
                            )
                        )
                        chunk_idx += 1
                    continue

                if buffer_parts and buffer_words + block_words > self.chunk_size_words:
                    emit_buffer()
                buffer_parts.append(block_text)
                buffer_words += block_words

            emit_buffer()

        return chunks

    def _build_idf(self, tokenized_docs: List[List[str]]) -> Dict[str, float]:
        doc_count = len(tokenized_docs)
        df = Counter()
        for tokens in tokenized_docs:
            df.update(set(tokens))

        idf = {}
        for token, freq in df.items():
            idf[token] = math.log((1 + doc_count) / (1 + freq)) + 1.0
        return idf

    def _tfidf_vector(self, tokens: List[str], idf: Dict[str, float]) -> Dict[str, float]:
        if not tokens:
            return {}
        tf = Counter(tokens)
        total = len(tokens)
        vec = {token: (count / total) * idf.get(token, 0.0) for token, count in tf.items()}

        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm == 0:
            return {}
        return {k: v / norm for k, v in vec.items()}

    def _chunk_index_tokens(self, chunk: IndexedChunk) -> List[str]:
        # Include title and section hierarchy alongside chunk body for structural recall.
        combined = " ".join(part for part in (chunk.page_title, chunk.section_path, chunk.text) if part)
        return _tokenize(combined)

    def build(self, docs: Sequence[PageDocument]) -> None:
        self.chunks = []
        for doc in docs:
            self.chunks.extend(self.chunk_document(doc))
        if not self.chunks:
            raise ValueError("No chunks were generated from input documents.")

        tokenized = [self._chunk_index_tokens(chunk) for chunk in self.chunks]
        self._idf = self._build_idf(tokenized)
        self._chunk_vectors = [self._tfidf_vector(tokens, self._idf) for tokens in tokenized]

    def _cosine(self, a: Dict[str, float], b: Dict[str, float]) -> float:
        if not a or not b:
            return 0.0
        smaller, larger = (a, b) if len(a) < len(b) else (b, a)
        return sum(value * larger.get(token, 0.0) for token, value in smaller.items())

    def query(self, text: str, top_k: int = 5) -> List[dict]:
        if top_k <= 0 or not text.strip():
            return []
        if not self._chunk_vectors:
            raise ValueError("Index not built. Call build() or load() first.")

        qvec = self._tfidf_vector(_tokenize(text), self._idf)
        scored = []
        for i, cvec in enumerate(self._chunk_vectors):
            score = self._cosine(qvec, cvec)
            if score > 0:
                scored.append((i, score))
        scored.sort(key=lambda x: x[1], reverse=True)

        results: List[dict] = []
        for idx, score in scored[:top_k]:
            chunk = self.chunks[idx]
            citation = chunk.citation or _format_citation(
                chunk.page_title, chunk.page_url, chunk.page_number, chunk.section_path
            )
            results.append(
                {
                    "score": round(score, 4),
                    "chunk_id": chunk.chunk_id,
                    "title": chunk.page_title,
                    "url": chunk.page_url,
                    "category": chunk.category,
                    "page_number": chunk.page_number,
                    "section_path": chunk.section_path,
                    "contains_table": chunk.contains_table,
                    "citation": citation,
                    "text": chunk.text,
                }
            )
        return results

    def save(self, output_dir: str | Path) -> None:
        if not self._chunk_vectors:
            raise ValueError("Nothing to save: build index first.")
        target = Path(output_dir)
        target.mkdir(parents=True, exist_ok=True)

        (target / "chunks.json").write_text(
            json.dumps([chunk.__dict__ for chunk in self.chunks], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (target / "idf.json").write_text(json.dumps(self._idf, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self, index_dir: str | Path) -> None:
        source = Path(index_dir)
        chunks_payload = json.loads((source / "chunks.json").read_text(encoding="utf-8"))
        self.chunks = [IndexedChunk(**item) for item in chunks_payload]
        self._idf = json.loads((source / "idf.json").read_text(encoding="utf-8"))

        tokenized = [self._chunk_index_tokens(chunk) for chunk in self.chunks]
        self._chunk_vectors = [self._tfidf_vector(tokens, self._idf) for tokens in tokenized]
