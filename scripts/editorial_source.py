"""Fetch public article evidence conservatively. No paywall or crawler bypass."""
import json
import re
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener

from collect import Client, USER_AGENT, assert_public, canonical_url
from claude_editorial import NoRedirect, EditorialError


def normalise(text):
    return " ".join(text.split())


class ArticleParser(HTMLParser):
    """Only article-body containers/JSON-LD; never treat a whole page as a story."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.parts = []
        self.schemas = []
        self.ld = None
        self.blocked = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        parent = self.stack[-1] if self.stack else ("", False, False)
        classes = attrs.get("class", "") + " " + attrs.get("id", "")
        body = (tag == "article" or attrs.get("itemprop") == "articleBody" or
                bool(re.search(r"\b(entry-content|article-body|article-content|post-content|story-body)\b", classes)))
        skip = parent[2] or tag in {"script", "style", "nav", "aside", "footer", "header", "form"}
        skip = skip or bool(re.search(r"\b(related|advertisement|social-share|newsletter|comments)\b", classes))
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.ld = []
        if tag == "meta" and attrs.get("name", "").lower() in {"robots", "googlebot"}:
            if re.search(r"noai|noimageai|noarchive|nosnippet", attrs.get("content", ""), re.I):
                self.blocked = True
        if tag not in {"meta", "link", "img", "input", "br", "hr", "source", "wbr", "area", "base", "embed", "param", "track"}:
            self.stack.append((tag, body or parent[1], skip))
        if tag in {"p", "div", "li", "h2", "h3", "br"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag == "script" and self.ld is not None:
            try:
                self.schemas.append(json.loads("".join(self.ld)))
            except ValueError:
                pass
            self.ld = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                self.stack = self.stack[:i]
                break
        self.parts.append(" ")

    def handle_data(self, data):
        if self.ld is not None:
            self.ld.append(data)
        elif self.stack and self.stack[-1][1] and not self.stack[-1][2]:
            self.parts.append(data)

    def result(self):
        bodies = []
        def visit(value):
            if isinstance(value, list):
                for item in value:
                    visit(item)
            elif isinstance(value, dict):
                if str(value.get("isAccessibleForFree", "")).lower() == "false":
                    self.blocked = True
                if isinstance(value.get("articleBody"), str):
                    bodies.append(normalise(value["articleBody"]))
                for item in value.values():
                    if isinstance(item, (dict, list)):
                        visit(item)
        for schema in self.schemas:
            visit(schema)
        text = max([normalise("".join(self.parts)), *bodies], key=len)
        if self.blocked or re.search(r"subscribe to (?:continue|read)|sign in to continue|enable javascript and cookies|verify you are human", text, re.I):
            raise EditorialError("Source requires access or excludes automated extraction.")
        # A headline, cookie banner or teaser is not adequate evidence. This is an
        # input sufficiency check, not an editorial article-length target.
        if len(text.split()) < 180:
            raise EditorialError("Accessible source has insufficient article evidence.")
        if len(text) > 24000:
            raise EditorialError("Source exceeds evidence capacity; do not silently omit qualifications.")
        return text


def same_publisher(url, website):
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    base = (urlsplit(website).hostname or "").removeprefix("www.")
    return bool(base) and (host == base or host.endswith("." + base))


def fetch_evidence(url, source, robots=None, opener=None):
    robots = robots or Client()
    opener = opener or build_opener(NoRedirect())
    current = canonical_url(url)
    for _ in range(5):
        parsed = urlsplit(current)
        if parsed.scheme != "https" or parsed.query or not same_publisher(current, source["website"]):
            raise EditorialError("Source URL is outside the configured public publisher.")
        assert_public(current)
        if not robots.allowed(current):
            raise EditorialError("Publisher robots rules exclude this article.")
        try:
            request = Request(current, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
            with opener.open(request, timeout=20) as response:
                if "text/html" not in response.headers.get("Content-Type", "").lower():
                    raise EditorialError("Source did not return an HTML article.")
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise EditorialError("Source response exceeds size limit.")
                parser = ArticleParser()
                parser.feed(raw.decode(response.headers.get_content_charset() or "utf-8", errors="replace"))
                return parser.result(), current
        except HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                # Check the destination's domain, public address AND robots before
                # requesting it. Never forward cookies, credentials or auth.
                current = canonical_url(urljoin(current, exc.headers.get("Location", "")))
                continue
            raise EditorialError("Publisher refused or could not supply the article (HTTP %d)." % exc.code) from None
    raise EditorialError("Too many source redirects.")
