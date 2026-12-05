![Banner](https://raw.githubusercontent.com/kishore2797/page_index/main/assets/banner.png)

# Practical PageIndex (Local, End-to-End)

[![CI](https://github.com/kishore2797/page_index/actions/workflows/ci.yml/badge.svg)](https://github.com/kishore2797/page_index/actions/workflows/ci.yml)

Zero-dependency Python 3 implementation of page-boundary-preserving document indexing and TF-IDF retrieval with hierarchical section tracking, atomic Markdown table preservation, and structured page citations.

## Architecture

```mermaid
flowchart LR
  Input["JSON / HTML / Multi-Page Docs"] --> Crawler["crawler.py (load + HTML strip)"]
  Crawler --> Splitter["split_pages (\\f, <!-- page: N -->, pages[])"]
  Splitter --> Parser["Section & Table Parser (# headings, | tables |)"]
  Parser --> Chunker["Page-Scoped Chunker (never crosses pages)"]
  Chunker --> Index["TF-IDF Indexer + JSON Persistence"]
  Index --> Query["query() -> score + page_number + section_path + citation"]
```

## Capabilities

- **Zero external dependencies**: Uses Python 3 standard library only (`dataclasses`, `json`, `math`, `re`, `unittest`).
- **Page-boundary preservation**: Supports explicit `pages: [...]`, `\f` form-feed breaks, `<!-- page: N -->`, `[[page:N]]`, and `--- page N ---` markers so chunks never span across page boundaries.
- **Section hierarchy tracking**: Maintains a Markdown heading stack (`#` -> `##` -> `###`) per page and attaches `section_path` (e.g. `Overview > Pricing Tiers`) to each chunk and citation.
- **Table-aware chunking**: Keeps Markdown pipe tables intact inside chunks (`contains_table: true`) rather than slicing rows mid-table.
- **Persistence & compatibility**: `save()` / `load()` round-trips `chunks.json` and `idf.json` while staying backward-compatible with legacy chunk stores.

## Project Structure

- `pageindex_example/models.py` — `PageDocument` and `IndexedChunk` dataclasses (`page_number`, `section_path`, `contains_table`, `citation`)
- `pageindex_example/crawler.py` — JSON ingestion and sanitized HTML title/text extraction (`<script>`/`<style>` removal)
- `pageindex_example/indexer.py` — `split_pages`, section/table parser, `PageIndexer` TF-IDF build/query/save/load
- `pageindex_example/cli.py` — CLI (`demo`, `build`, `query`)
- `examples/pages.json` — sample dataset
- `tests/test_indexer.py` — deterministic offline `unittest` suite

## Quickstart

### 1. Run offline end-to-end demo

```bash
python3 -m pageindex_example.cli demo --text "enterprise latency SLO" --top-k 2
```

Sample output:

```json
[
  {
    "score": 0.4199,
    "chunk_id": "https://example.com/cloud-reference#p1-chunk-1",
    "title": "Cloud Cost & Latency Reference",
    "url": "https://example.com/cloud-reference",
    "category": "architecture",
    "page_number": 1,
    "section_path": "Overview > Pricing Tiers",
    "contains_table": true,
    "citation": "Cloud Cost & Latency Reference | p.1 | Overview > Pricing Tiers | https://example.com/cloud-reference",
    "text": "| Tier | Latency SLO | Monthly Quota |\n| --- | --- | --- |\n| Starter | 120ms | 100k queries |\n| Enterprise | 45ms | 10M queries |"
  }
]
```

### 2. Build & query your own index

```bash
python3 -m pageindex_example.cli build \
  --input examples/pages.json \
  --output-dir .pageindex_store

python3 -m pageindex_example.cli query \
  --index-dir .pageindex_store \
  --text "crawling sitemap indexing"
```

## Testing

```bash
python3 -m unittest discover -s tests -v
```
