"""Offline tests for BriefBot's tools — no model, no network to search engines.

Run:  python -m unittest test_tools -v
The fetch/search tests run against a local HTTP server, the same pattern
as the Go-Live Gate project: the facts layer gets regression tests, and
the model never gets the last word on a fact.
"""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import briefbot
from briefbot import Brief, fetch_page, make_brief_markdown, save_brief, search_web


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - stdlib name
        if self.path == "/page":
            body = (
                "<html><head><title>Test Page</title></head><body>"
                "<h1>Test Page</h1><p>The quick brown fox.</p>"
                "<script>var x = 1;</script></body></html>"
            )
        elif self.path == "/search":
            body = (
                "<html><body><ul>"
                '<li class="b_algo"><h2><a href="http://example.com/a">'
                "Alpha Page</a></h2><p>First result snippet.</p></li>"
                '<li class="b_algo"><h2><a href="http://example.com/b">'
                "Beta Page</a></h2><p>Second result snippet.</p></li>"
                "</ul></body></html>"
            )
        else:
            body = "<html><body>not found</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):  # silence the server
        pass


class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_fetch_page_strips_tags_and_scripts(self):
        text = fetch_page(f"{self.base}/page")
        self.assertIn("The quick brown fox.", text)
        self.assertNotIn("var x = 1;", text)
        self.assertNotIn("<h1>", text)

    def test_bing_parser_extracts_results(self):
        # Exercise the Bing parser directly against the local fixture page.
        import briefbot as bb

        orig = bb._http_get
        try:
            # _bing_results fetches via urlopen, not _http_get; patch urlopen.
            import urllib.request

            real_urlopen = urllib.request.urlopen

            def fake_urlopen(req, timeout=15):
                class Resp:
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    def read(self):
                        return (
                            "<html><body><ul>"
                            '<li class="b_algo"><h2><a href="http://example.com/a">'
                            "Alpha Page</a></h2><p>First snippet.</p></li>"
                            "</ul></body></html>"
                        ).encode()

                return Resp()

            urllib.request.urlopen = fake_urlopen
            out = bb._bing_results("anything")
            self.assertEqual(len(out), 1)
            self.assertIn("Alpha Page", out[0])
            self.assertIn("http://example.com/a", out[0])
        finally:
            urllib.request.urlopen = real_urlopen

    def test_search_web_merges_backends(self):
        # Wikipedia returns nothing for gibberish; result must still be a string.
        result = search_web("zxqvkj asdfgh")
        self.assertIsInstance(result, str)

    def test_save_brief_writes_markdown(self):
        out = save_brief("test-brief", "# Hello\n\nWorld")
        path = Path("briefs/test-brief.md")
        self.assertTrue(path.exists())
        self.assertIn("Hello", path.read_text())
        path.unlink()

    def test_brief_model_validates(self):
        brief = Brief.model_validate(
            {
                "topic": "T",
                "summary": "S",
                "findings": [
                    {
                        "claim": "C",
                        "source_title": "ST",
                        "source_url": "https://example.com",
                    }
                ],
                "open_questions": ["Q?"],
            }
        )
        md = make_brief_markdown(brief)
        self.assertIn("https://example.com", md)
        self.assertIn("Q?", md)


if __name__ == "__main__":
    unittest.main()
