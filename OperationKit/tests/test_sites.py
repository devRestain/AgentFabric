import http.client
import tempfile
import unittest
from pathlib import Path

from operationkit.exops import ExOpsServer
from operationkit.sites import static_file


class SitesTest(unittest.TestCase):
    def make_temp_dir(self) -> Path:
        tempdir = tempfile.TemporaryDirectory(prefix="operationkit-sites-")
        self.addCleanup(tempdir.cleanup)
        return Path(tempdir.name)

    def test_sites_static_root_and_owner_static_root_are_distinct(self):
        root = self.make_temp_dir()
        for name in ("index.html", "sample/index.html", "sample/app.mjs", "sample/_source/private.html",
                     "sample/.hidden/private.html", "sample/_private.html", "sample/source.md", "sample/code.py",
                     "sample/Makefile", "sample/no-index/app.js"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        (root / "alias").symlink_to(root / "sample", target_is_directory=True)
        sites = ExOpsServer(static_root=root, sites=True).start()
        self.addCleanup(sites.stop)
        owner = ExOpsServer(static_root=root).start()
        self.addCleanup(owner.stop)

        def request(server, path, method="GET"):
            connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            try:
                connection.request(method, path)
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()

        csp = "Content-Security-Policy"
        for method in ("GET", "HEAD"):
            status, headers, body = request(sites, "/sample/", method)
            self.assertEqual(status, 200)
            self.assertEqual(body, b"sample/index.html" if method == "GET" else b"")
            self.assertEqual(headers[csp], "default-src 'self'; img-src 'self' data:; object-src 'none'; "
                                           "base-uri 'none'; form-action 'self'")
        status, headers, _ = request(sites, "/sample?view=demo")
        self.assertEqual((status, headers["Location"]), (308, "/sample/?view=demo"))
        self.assertEqual(request(sites, "/")[2], b"index.html")
        self.assertEqual(request(sites, "/sample/app.mjs")[0], 200)
        for path in ("/sample/_source/private.html", "/sample/.hidden/private.html", "/sample/%5fprivate.html",
                     "/sample/source.md", "/sample/code.py", "/sample/Makefile", "/sample/no-index/",
                     "/alias/", "/sample/%2e%2e/index.html"):
            with self.subTest(path=path):
                self.assertEqual(request(sites, path)[0], 404)
        self.assertEqual(request(owner, "/sample/")[0], 404)
        status, headers, _ = request(owner, "/sample/_private.html")
        self.assertEqual(status, 200)
        self.assertNotIn(csp, headers)

    def test_request_paths_cannot_escape(self):
        root = self.make_temp_dir()
        (root / "page.html").write_text("page")
        for path in ("/../secret.html", "/%2e%2e/page.html", "/%252e%252e/page.html", "//page.html", "/\\page.html",
                     "/.git/page.html", "/%00.html"):
            with self.subTest(path=path):
                self.assertIsNone(static_file(root, path, sites=True))

    def test_symlinks_are_never_followed(self):
        base = self.make_temp_dir()
        root, outside = base / "site", base / "private"
        root.mkdir()
        outside.mkdir()
        (outside / "index.html").write_text("credential")
        (root / "file.html").symlink_to(outside / "index.html")
        (root / "folder").symlink_to(outside, target_is_directory=True)
        for sites in (True, False):
            self.assertIsNone(static_file(root, "/file.html", sites=sites))
            self.assertIsNone(static_file(root, "/folder/index.html", sites=sites))

    def test_static_pages_ignore_origin_and_accept_no_writes(self):
        root = self.make_temp_dir()
        (root / "index.html").write_text("hub")
        server = ExOpsServer(static_root=root, sites=True).start()
        self.addCleanup(server.stop)
        for method, path, expected in (("GET", "/", 200), ("POST", "/demo/api/change", 404)):
            connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            connection.request(method, path, body=b"{}" if method == "POST" else None,
                               headers={"Origin": "https://not-an-api-origin.example", "Content-Type": "application/json"})
            self.assertEqual(connection.getresponse().status, expected)
            connection.close()


if __name__ == "__main__":
    unittest.main()
