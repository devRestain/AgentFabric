"""Check declarative links and loads in the static Sites tree."""
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import quote, urljoin, urlsplit

from operationkit.sites import static_file

CSS_URL = re.compile(r'''url\(\s*["']?([^"')]+)["']?\s*\)|@import\s*["']([^"']+)["']''', re.I)
LOAD_ATTRIBUTES = {"src", "poster", "background", "xlink:href", "data"}


def check(root: Path) -> list[str]:
    failures = []

    @cache
    def read(path: str):
        return static_file(root, path, sites=True)

    if read("/") is None:
        failures.append("/: cannot serve index.html")

    for file in sorted(root.rglob("*")):
        suffix = file.suffix
        if file.is_symlink():
            failures.append(f"/{file.relative_to(root).as_posix()}: links are not served")
        if suffix not in {".html", ".svg", ".css"}:
            continue
        page = "/" + quote(file.relative_to(root).as_posix())
        asset = read(page)
        if asset is None:
            continue

        def fail(message):
            failures.append(f"{page}: {message}")

        def link(value, *, load=True, api=False):
            url = value.strip().replace("\t", "").replace("\n", "").replace("\r", "")
            try:
                target = urlsplit(url)
            except ValueError:
                fail(f"invalid URL {value!r}")
                return
            if target.scheme == "javascript":
                fail(f"script URL {value!r}")
            elif target.scheme or target.netloc or url.startswith("//"):
                if load and not url.lower().startswith("data:image/"):
                    fail(f"remote load {value!r}")
            elif target.path:
                path = urlsplit(urljoin(page, url)).path
                if api and path.startswith(f"/{page.split('/')[1]}/api/"):
                    return  # routed to the Operation's backend
                if read(path) is None and (path.endswith("/") or read(path + "/") is None):
                    fail(f"missing local target {value!r}")

        def css(text):
            for url, imported in CSS_URL.findall(text):
                link(url or imported)

        class Document(HTMLParser):
            def handle_starttag(self, tag, attrs):
                attrs = {name: value or "" for name, value in attrs}
                if tag == "script" and not attrs.get("src"):
                    fail("inline script")
                if tag == "style" or "style" in attrs:
                    fail("inline style")
                if tag == "base" or "srcdoc" in attrs:
                    fail("embedded document or base URL")
                for name, value in attrs.items():
                    if name.startswith("on"):
                        fail(f"inline event handler {name}")
                    elif name == "href":
                        link(value, load=tag not in {"a", "area"}, api=tag in {"a", "area"})
                    elif name in LOAD_ATTRIBUTES:
                        link(value)
                    elif name in {"action", "formaction"}:
                        link(value, api=True)
                    elif name == "srcset":
                        for candidate in value.split(","):
                            if parts := candidate.split():
                                link(parts[0])

        text = asset[0].decode("utf-8")
        if suffix == ".css":
            css(text)
        else:
            document = Document()
            document.feed(text)
            document.close()
    return failures


if __name__ == "__main__":
    issues = check(Path(__file__).resolve().parent)
    if issues:
        raise SystemExit("\n".join(issues))
    print("OK: local Sites links and assets")
