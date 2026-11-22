"""Static publication checks shared by the Sites build and check commands."""
from __future__ import annotations
import re
from html.parser import HTMLParser

SCHEME = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
REMOTE_CSS = re.compile(r"url\(\s*['\"]?\s*(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)|@import", re.I)
REMOTE_JS = re.compile(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|\bimport\s*\(|importScripts", re.I)
CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\r\n\f]?|(\r\n|[\n\r\f])|(.))", re.S)


def css_loads_remote(text: str) -> bool:
    def decode(match: re.Match[str]) -> str:
        if match[1]:
            codepoint = int(match[1], 16)
            return chr(codepoint) if 0 < codepoint <= 0x10FFFF and not 0xD800 <= codepoint <= 0xDFFF else "\uFFFD"
        return "" if match[2] else match[3]

    text = CSS_ESCAPE.sub(decode, re.sub(r"/\*.*?\*/", "", text, flags=re.S))
    if REMOTE_CSS.search(text):
        return True
    for match in re.finditer(r"(?:-webkit-)?image-set\s*\(", text, re.I):
        depth, i = 1, match.end()
        while depth and i < len(text):
            char = text[i]
            if char in "\"'":
                end = text.find(char, i + 1)
                if end < 0:
                    break
                if SCHEME.match(text[i + 1:end].strip()):
                    return True
                i = end + 1
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            i += 1
    return False


class Parsed(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.duplicate_ids: set[str] = set()
        self.violations: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.loads: list[tuple[str, str]] = []
        self.styles: list[str] = []
        self.scripts: list[str] = []
        self.text: list[str] = []
        self._raw: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "base":
            self.violations.append("<base> is not allowed")
        for name in values:
            if name.startswith("on"):
                self.violations.append(f"event-handler attribute {name} is not allowed")
        if "id" in values:
            if values["id"] in self.ids:
                self.duplicate_ids.add(values["id"])
            self.ids.add(values["id"])
        if tag == "a" and "href" in values:
            if re.sub(r"[\x00-\x20]", "", values["href"]).lower().startswith("javascript:"):
                self.violations.append("javascript: links are not allowed")
            self.links.append((tag, values["href"]))
        elif tag == "link" and "href" in values:
            self.loads.append((tag, values["href"]))
            self.links.append((tag, values["href"]))
        for candidate in values.get("srcset", "").split(","):
            parts = candidate.split()
            if parts:
                self.loads.append((f"{tag} srcset", parts[0]))
        for name in ("src", "xlink:href", "data", "poster", "action"):
            if name in values:
                self.loads.append((tag, values[name]))
                if name == "src":
                    self.links.append((tag, values[name]))
        if tag in {"image", "use", "feimage"} and "href" in values:
            self.loads.append((tag, values["href"]))
        if "style" in values:
            self.styles.append(values["style"])
        if tag in {"style", "script"}:
            self._raw = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._raw:
            self._raw = None

    def handle_data(self, data: str) -> None:
        if self._raw == "style":
            self.styles.append(data)
        elif self._raw == "script":
            self.scripts.append(data)
        else:
            self.text.append(data)


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


