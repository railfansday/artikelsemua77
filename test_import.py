import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# Stub feedparser if not installed locally
if "feedparser" not in sys.modules:
    sys.modules["feedparser"] = types.SimpleNamespace(
        parse=lambda *a, **kw: types.SimpleNamespace(entries=[])
    )

MODULE_PATH = Path(__file__).with_name("import.py")
SPEC = importlib.util.spec_from_file_location("portal_import", MODULE_PATH)
portal = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(portal)


class TestPortalImport(unittest.TestCase):
    def test_sanitize_and_url_helpers(self) -> None:
        raw_html = '<p onclick="alert(1)">Hello</p><script>bad()</script><iframe src="x"></iframe>'
        cleaned = portal.sanitize_html_content(raw_html)
        self.assertIn("<p>Hello</p>", cleaned)
        self.assertNotIn("<script", cleaned)
        self.assertNotIn("<iframe", cleaned)
        self.assertNotIn("onclick", cleaned)

        clean_url = portal.strip_tracking_params(
            "https://example.com/news?id=10&utm_source=x&fbclid=abc"
        )
        self.assertEqual(clean_url, "https://example.com/news?id=10")

        self.assertEqual(
            portal.validate_image_url("javascript:alert(1)"),
            portal.DEFAULT_PLACEHOLDER_IMG,
        )
        self.assertEqual(
            portal.validate_image_url("https://cdn.example.com/a.jpg"),
            "https://cdn.example.com/a.jpg",
        )

    def test_title_dedup_and_seo_helpers(self) -> None:
        self.assertEqual(
            portal.normalize_article_title("  OpenAI\n\tReleases   New Model  "),
            "OpenAI Releases New Model",
        )
        self.assertTrue(
            portal.is_duplicate_by_title_similarity(
                "OpenAI releases new model today",
                ["OpenAI releases new model today!"],
            )
        )
        self.assertFalse(
            portal.is_duplicate_by_title_similarity(
                "Tesla launches affordable electric car",
                ["OpenAI releases new model today"],
            )
        )
        meta_tag = portal.generate_meta_keywords_tag("Nvidia launches fastest gaming processor")
        self.assertIn('<meta name="keywords"', meta_tag)
        self.assertIn("nvidia", meta_tag)

    def test_related_index_and_export_build(self) -> None:
        rows = [
            (
                1,
                "OpenAI releases new Gemini competitor model",
                "<div class='article-body'><p>OpenAI announced a new AI model with major improvements across tasks. Users can test it today in the cloud.</p></div>",
                "https://img.example.com/1.jpg",
                "2026-11-29T10:00:00",
                "2026-11-29T10:05:00",
                "https://techcrunch.com/1",
            ),
            (
                2,
                "Nvidia unveils faster AI GPU chip",
                "<div class='article-body'><p>Nvidia introduced a faster GPU processor for cloud workloads and gaming laptops.</p></div>",
                "https://img.example.com/2.jpg",
                "2026-11-29T11:00:00",
                "2026-11-29T11:05:00",
                "https://theverge.com/2",
            ),
        ]

        idx = portal.build_related_index(rows)
        rel_html = portal.get_related_articles_links(
            1, rows[0][1], rows, limit=2, is_inside_subdir=True, related_index=idx
        )
        self.assertIn("#2.", rel_html)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            orig_out = portal.OUTPUT_DIR
            orig_db = portal.DB_PATH
            orig_cp = portal.CHECKPOINT_FILE
            try:
                portal.OUTPUT_DIR = str(tmp)
                portal.DB_PATH = str(tmp / "database.sqlite")
                portal.CHECKPOINT_FILE = str(tmp / "rss_checkpoint.json")

                portal.init_db()
                conn = sqlite3.connect(portal.DB_PATH)
                for r in rows:
                    conn.execute(
                        "INSERT INTO artikel (id, link, judul, konten, gambar, tanggal_publish, tanggal_update) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (r[0], r[6], r[1], r[2], r[3], r[4], r[5]),
                    )
                conn.commit()
                conn.close()

                self.assertEqual(portal.count_database_articles(portal.DB_PATH), 2)

                pages, art_urls, cat_urls = portal.export_paginated_files()
                self.assertEqual(pages, 1)
                self.assertEqual(len(art_urls), 2)
                self.assertGreaterEqual(len(cat_urls), 1)

                portal.generate_sitemap_and_robots(2, 0, pages, art_urls, cat_urls)
                health = portal.verify_build_health()
                self.assertTrue(all(info["ok"] for info in health.values()))
                self.assertTrue((tmp / "404.html").is_file())
                self.assertTrue((tmp / "api" / "articles.json").is_file())
            finally:
                portal.OUTPUT_DIR = orig_out
                portal.DB_PATH = orig_db
                portal.CHECKPOINT_FILE = orig_cp

    def test_checkpoint_batch_and_github_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            orig_cp = portal.CHECKPOINT_FILE
            summary_file = tmp / "step_summary.md"
            try:
                portal.CHECKPOINT_FILE = str(tmp / "cp.json")
                urls = [f"https://example.com/rss{i}.xml" for i in range(5)]

                batch, start_i, end_i = portal.get_rss_batch(urls, batch_size=2)
                self.assertEqual((start_i, end_i), (0, 2))
                self.assertEqual(len(batch), 2)

                portal.save_checkpoint(end_i, len(urls))
                self.assertEqual(portal.get_checkpoint_progress_percent(urls), 40.0)

                portal.save_checkpoint(5, len(urls))
                self.assertTrue(portal.reset_checkpoint_if_completed(len(urls)))
                self.assertEqual(portal.load_checkpoint()["last_index"], 0)

                with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary_file)}):
                    self.assertTrue(portal.write_github_step_summary("Build OK"))
                self.assertIn("Build OK", summary_file.read_text(encoding="utf-8"))
            finally:
                portal.CHECKPOINT_FILE = orig_cp


if __name__ == "__main__":
    unittest.main()
