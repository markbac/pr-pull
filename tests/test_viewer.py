import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pr_pull import viewer

DATA = {"pr": {"id": 1, "title": "t", "status": "active", "author": "a", "created": "", "source": "s",
               "target": "m", "description": "", "repo": "P/R", "reviewers": []},
        "iterations": [], "files": [], "threads": []}


class Page(unittest.TestCase):
    def test_assembled_from_parts_with_no_markers_left(self):
        page = viewer.render_page(DATA)
        for marker in ("__CSS__", "__DATA__", "__JS__"):
            self.assertNotIn(marker, page)
        self.assertIn("<style>", page)
        self.assertIn("function render()", page)

    def test_data_that_looks_like_a_marker_or_a_closing_tag_is_harmless(self):
        data = json.loads(json.dumps(DATA))
        data["pr"]["description"] = "__JS__ </script><script>alert(1)</script> __CSS__"
        page = viewer.render_page(data)
        self.assertEqual(page.count("</script>"), 2)  # the data block and the script block only
        blob = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(json.loads(blob)["pr"]["description"], data["pr"]["description"])

    def test_scripts_are_picked_up_in_numbered_order(self):
        names = [p.name for p in sorted(viewer.VIEWER_DIR.glob("[0-9]*.js"))]
        self.assertEqual(names, sorted(names))
        self.assertGreaterEqual(len(names), 8)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_javascript_parses(self):
        page = viewer.render_page(DATA)
        js = re.search(r"<script>\n(.*?)</script></body>", page, re.S).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "viewer.js"
            path.write_text(js, encoding="utf-8")
            result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
