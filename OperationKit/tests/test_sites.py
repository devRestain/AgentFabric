import http.client
import json
import tempfile
import unittest
from pathlib import Path

from operationkit.exops import ExOpsServer, Router
from operationkit.sites import PublishedSite, static_file


def publish(root: Path, files: dict[str, tuple[str, str]]) -> None:
    hub = {}
    operations = {}
    for name, (owner, content) in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        record = {"owner": owner}
        (hub if owner == "agentfabric" else operations.setdefault(owner, {}))[name] = record
    for owner, records in operations.items():
        (root / owner / "export-manifest.json").write_text(json.dumps({"version": 1, "files": records}))
    (root / "export-manifest.json").write_text(json.dumps({"version": 1, "files": hub, "operations": sorted(operations)}))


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

    def test_exact_emitted_paths_and_owner_scope(self):
        tmp_path = self.make_temp_dir()
        publish(tmp_path, {
            "index.html": ("agentfabric", "hub"),
            "research/index.html": ("research", "landing"),
            "research/wiki/index.html": ("research", "wiki"),
            "research/source/main.py.html": ("research", "<pre>escaped source</pre>"),
            "research/source/src/runtime/worker.py.html": ("research", "<pre>runtime source</pre>"),
            "other/wiki/index.html": ("other", "other owner's wiki"),
        })
        (tmp_path / "research/unpublished.html").write_text("not authorized")
        private = tmp_path / "research/State/credentials.json"
        private.parent.mkdir()
        private.write_text("not exported")
        site = PublishedSite(tmp_path)
        self.assertEqual(site.read("/")[0], b"hub")
        self.assertEqual(site.read("/research/")[0], b"landing")
        self.assertEqual(site.read("/research/wiki/")[0], b"wiki")
        self.assertEqual(site.read("/research/source/main.py.html")[1], "text/html; charset=utf-8")
        self.assertEqual(site.read("/research/source/src/runtime/worker.py.html")[0], b"<pre>runtime source</pre>")
        self.assertIsNone(site.read("/research/State/credentials.json"))
        self.assertIsNone(site.read("/research/unpublished.html"))
        self.assertIsNone(site.read("/research/wiki"))  # no directory listing or implicit route discovery
        self.assertIsNone(site.read("/other/wiki/", owner="research"))
        self.assertIsNone(site.read("/", owner="research"))
        self.assertEqual(site.read("/research/wiki/", owner="research")[0], b"wiki")
        self.assertIsNone(site.read("/research/export-manifest.json"))

    def test_request_paths_cannot_escape(self):
        tmp_path = self.make_temp_dir()
        publish(tmp_path, {"research/wiki/index.html": ("research", "wiki")})
        site = PublishedSite(tmp_path)
        paths = [
            "/../secret",
            "/research/%2e%2e/secret",
            "/research/%252e%252e/secret",
            "/research//wiki/",
            "/research/wiki/../../secret",
            "/research/\\secret",
            "/.git/config",
            "/research/.env",
            "/%00",
        ]
        for request_path in paths:
            with self.subTest(request_path=request_path):
                self.assertIsNone(site.read(request_path))

    def test_exported_file_and_directory_symlinks_are_never_followed(self):
        tmp_path = self.make_temp_dir()
        root, outside = tmp_path / "site", tmp_path / "private"
        outside.mkdir()
        (outside / "index.html").write_text("credential")
        publish(root, {"research/wiki/index.html": ("research", "wiki")})
        site = PublishedSite(root)
        file = root / "research/wiki/index.html"
        file.unlink()
        file.symlink_to(outside / "index.html")
        self.assertIsNone(site.read("/research/wiki/"))
        file.unlink()
        file.parent.rmdir()
        file.parent.symlink_to(outside, target_is_directory=True)
        self.assertIsNone(site.read("/research/wiki/"))
        self.assertIsNone(static_file(root, "/research/wiki/index.html"))

    def test_manifest_cannot_authorize_dotfiles_or_foreign_paths(self):
        cases = [
            ("../secret", "research"),
            ("research/.env", "research"),
            ("foreign/wiki/index.html", "research"),
            ("foreign/wiki/index.html", "agentfabric"),
        ]
        for path, owner in cases:
            with self.subTest(path=path, owner=owner):
                with tempfile.TemporaryDirectory(prefix="operationkit-manifest-") as directory:
                    root = Path(directory)
                    (root / "export-manifest.json").write_text(
                        json.dumps({"version": 1, "files": {path: {"owner": owner}}})
                    )
                    with self.assertRaises(ValueError):
                        PublishedSite(root)

    def test_registered_manifests_are_explicit_and_owner_bounded(self):
        tmp_path = self.make_temp_dir()
        publish(tmp_path, {"index.html": ("agentfabric", "hub"), "research/wiki/index.html": ("research", "wiki")})
        foreign = tmp_path / "foreign"
        foreign.mkdir()
        (foreign / "index.html").write_text("not registered")
        (foreign / "export-manifest.json").write_text(json.dumps({
            "version": 1, "files": {"foreign/index.html": {"owner": "foreign"}},
        }))
        self.assertIsNone(PublishedSite(tmp_path).read("/foreign/"))
        (tmp_path / "research/export-manifest.json").write_text(json.dumps({
            "version": 1, "files": {"foreign/index.html": {"owner": "foreign"}},
        }))
        with self.assertRaisesRegex(ValueError, "another owner's"):
            PublishedSite(tmp_path)

    def test_static_tailnet_pages_ignore_origin_and_head_has_no_body(self):
        tmp_path = self.make_temp_dir()
        publish(tmp_path, {"index.html": ("agentfabric", "hub"), "research/wiki/index.html": ("research", "wiki")})
        server = ExOpsServer(site=PublishedSite(tmp_path)).start()
        self.addCleanup(server.stop)
        for method, expected in (("GET", b"wiki"), ("HEAD", b"")):
            connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            connection.request(method, "/research/wiki/", headers={"Origin": "https://not-an-api-origin.example"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), expected)
            self.assertEqual(response.getheader("Content-Length"), "4")
            connection.close()
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("POST", "/api/change", body=b"{}", headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 404)
        response.read()
        connection.close()

    def test_owner_app_uses_same_root_without_serving_foreign_pages(self):
        tmp_path = self.make_temp_dir()
        publish(tmp_path, {"research/wiki/index.html": ("research", "wiki"), "other/index.html": ("other", "other")})
        effects = []
        router = Router()
        router.add("POST", "/api/change", lambda owner, req: effects.append(owner) or {"owner": owner})
        server = ExOpsServer(
            "research", router=router, owner_operation_id="research", site=PublishedSite(tmp_path)
        ).start()
        self.addCleanup(server.stop)
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/other/")
        response = connection.getresponse()
        self.assertEqual(response.status, 404)
        response.read()
        connection.close()
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("POST", "/api/change", body=b"{}", headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read()), {"owner": "research"})
        connection.close()
        self.assertEqual(effects, ["research"])


if __name__ == "__main__":
    unittest.main()
