import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pageindex_example.cli import main as cli_main
from pageindex_example.crawler import _extract_title_and_text, load_documents_from_json
from pageindex_example.indexer import PageIndexer, split_pages
from pageindex_example.models import PageDocument


class PageIndexerTests(unittest.TestCase):
    def test_chunking_creates_multiple_chunks_for_long_document(self):
        text = " ".join(["word"] * 260)
        doc = PageDocument(title="Doc", url="https://example.com/doc", content=text)

        indexer = PageIndexer(chunk_size_words=100, overlap_words=20)
        chunks = indexer.chunk_document(doc)

        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(chunks[0].chunk_id.endswith("chunk-0"))
        self.assertEqual(chunks[0].page_number, 1)

    def test_query_returns_relevant_page_first(self):
        docs = [
            PageDocument(
                title="SEO Guide",
                url="https://example.com/seo",
                category="seo",
                content="crawl budget indexing robots sitemap canonical signals",
            ),
            PageDocument(
                title="Cooking Guide",
                url="https://example.com/cooking",
                category="food",
                content="recipes ingredients pan heat oven spices",
            ),
        ]

        indexer = PageIndexer(chunk_size_words=50, overlap_words=10)
        indexer.build(docs)
        results = indexer.query("indexing crawl budget and robots", top_k=2)

        self.assertTrue(results)
        self.assertEqual(results[0]["title"], "SEO Guide")
        self.assertEqual(results[0]["page_number"], 1)
        self.assertIn("SEO Guide | p.1 | https://example.com/seo", results[0]["citation"])

    def test_page_boundaries_and_section_hierarchy_preserved(self):
        content = (
            "# System Architecture\n"
            "## Ingestion\n"
            "Normalize incoming documents and preserve source metadata.\n"
            "<!-- page: 2 -->\n"
            "# Operations\n"
            "## Rate Limits\n"
            "Enforce token bucket quotas per tenant.\n"
            "\f"
            "### Burst Handling\n"
            "Return retry-after backoff guidance when capacity is exhausted."
        )
        doc = PageDocument(title="Platform Spec", url="https://example.com/spec", content=content)

        pages = split_pages(doc)
        self.assertEqual([p[0] for p in pages], [1, 2, 3])

        indexer = PageIndexer(chunk_size_words=120, overlap_words=20)
        indexer.build([doc])

        # Chunks never cross page boundaries and keep hierarchical section_path.
        self.assertEqual(len(indexer.chunks), 3)
        self.assertEqual(indexer.chunks[0].page_number, 1)
        self.assertEqual(indexer.chunks[0].section_path, "System Architecture > Ingestion")
        self.assertEqual(indexer.chunks[1].page_number, 2)
        self.assertEqual(indexer.chunks[1].section_path, "Operations > Rate Limits")
        self.assertEqual(indexer.chunks[2].page_number, 3)
        self.assertEqual(indexer.chunks[2].section_path, "Burst Handling")

        hits = indexer.query("token bucket quotas", top_k=1)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["page_number"], 2)
        self.assertEqual(hits[0]["section_path"], "Operations > Rate Limits")
        self.assertEqual(
            hits[0]["citation"],
            "Platform Spec | p.2 | Operations > Rate Limits | https://example.com/spec",
        )

    def test_explicit_pages_and_atomic_table_citation(self):
        doc = PageDocument(
            title="Cloud Runbook",
            url="https://example.com/runbook",
            content="",
            pages=[
                "# Intro\nBaseline operational checklist for edge nodes.",
                (
                    "# SLA Matrix\n"
                    "Summary of latency targets before table.\n\n"
                    "| Tier | P95 Target | Monthly Quota |\n"
                    "| --- | --- | --- |\n"
                    "| Pro | 90ms | 1M |\n"
                    "| Enterprise | 45ms | 10M |"
                ),
            ],
        )

        indexer = PageIndexer(chunk_size_words=20, overlap_words=4)
        indexer.build([doc])

        table_chunks = [c for c in indexer.chunks if c.contains_table]
        self.assertEqual(len(table_chunks), 1)
        self.assertEqual(table_chunks[0].page_number, 2)
        self.assertEqual(table_chunks[0].section_path, "SLA Matrix")
        self.assertIn("| Enterprise | 45ms | 10M |", table_chunks[0].text)

        hits = indexer.query("Enterprise 45ms P95 Target", top_k=1)
        self.assertEqual(hits[0]["page_number"], 2)
        self.assertTrue(hits[0]["contains_table"])
        self.assertEqual(hits[0]["section_path"], "SLA Matrix")

    def test_save_and_load_roundtrip_and_legacy_chunks_compatibility(self):
        doc = PageDocument(
            title="Storage Guide",
            url="https://example.com/storage",
            content="# Replication\nQuorum writes guarantee durability across availability zones.",
        )
        indexer = PageIndexer(chunk_size_words=40, overlap_words=5)
        indexer.build([doc])

        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "store"
            indexer.save(store_dir)

            reloaded = PageIndexer()
            reloaded.load(store_dir)
            self.assertEqual(reloaded.query("quorum durability"), indexer.query("quorum durability"))

            # Verify backward-compatibility with legacy chunks.json lacking page_number/citation fields.
            legacy_chunks = [
                {
                    "chunk_id": "https://example.com/legacy#chunk-0",
                    "page_title": "Legacy Storage",
                    "page_url": "https://example.com/legacy",
                    "category": "general",
                    "text": "quorum durability replication legacy note",
                }
            ]
            (store_dir / "chunks.json").write_text(json.dumps(legacy_chunks), encoding="utf-8")
            legacy_loader = PageIndexer()
            legacy_loader.load(store_dir)
            legacy_hits = legacy_loader.query("quorum durability")
            self.assertEqual(legacy_hits[0]["page_number"], 1)
            self.assertEqual(legacy_hits[0]["citation"], "Legacy Storage | p.1 | https://example.com/legacy")

    def test_crawler_extracts_title_and_strips_scripts_and_styles(self):
        html = (
            "<html><head><title>Vector &amp; Page Docs</title>"
            "<style>body { color: red; }</style></head>"
            "<body><script>const secret='ignore';</script>"
            "<h1>Indexing</h1><p>Clean paragraph text.</p></body></html>"
        )
        title, text = _extract_title_and_text(html)
        self.assertEqual(title, "Vector & Page Docs")
        self.assertIn("Indexing Clean paragraph text.", text)
        self.assertNotIn("color: red", text)
        self.assertNotIn("const secret", text)

        sample_json = Path(__file__).resolve().parent.parent / "examples" / "pages.json"
        loaded = load_documents_from_json(sample_json)
        self.assertEqual(len(loaded), 3)

    def test_edge_cases_and_offline_cli_build_query(self):
        indexer = PageIndexer()
        with self.assertRaises(ValueError):
            indexer.query("anything")
        with self.assertRaises(ValueError):
            indexer.build([PageDocument(title="Empty", url="https://example.com/empty", content="   ")])
        with self.assertRaises(ValueError):
            PageIndexer(chunk_size_words=10, overlap_words=10)

        indexer.build([PageDocument(title="Valid", url="https://example.com/v", content="alpha beta gamma")])
        self.assertEqual(indexer.query("   "), [])
        self.assertEqual(indexer.query("alpha", top_k=0), [])

        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "cli_store"
            sample_json = Path(__file__).resolve().parent.parent / "examples" / "pages.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                with patch("sys.argv", ["prog", "build", "--input", str(sample_json), "--output-dir", str(store_dir)]):
                    cli_main()
                buf.truncate(0)
                buf.seek(0)
                with patch("sys.argv", ["prog", "query", "--index-dir", str(store_dir), "--text", "crawling sitemap"]):
                    cli_main()
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed)
            self.assertIn("citation", parsed[0])


if __name__ == "__main__":
    unittest.main()
