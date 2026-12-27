from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from check_sites import check


class SitesCheckTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def test_hub_does_not_require_a_private_directory_index(self):
        (self.root / "index.html").write_text("<title>Hub</title>")
        private = self.root / "_drafts"
        private.mkdir()
        (private / "page.html").write_text('<img src="missing.png">')
        self.assertEqual(check(self.root), [])

    def test_child_index_cannot_replace_hub_and_links_are_still_checked(self):
        child = self.root / "demo"
        child.mkdir()
        (child / "index.html").write_text('<img src="missing.png">')
        self.assertCountEqual(check(self.root), [
            "/: cannot serve index.html",
            "/demo/index.html: missing local target 'missing.png'",
        ])
