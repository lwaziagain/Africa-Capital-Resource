"""Collect publisher-labelled popularity lists, not inferred traffic numbers."""
import argparse
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener

from collect import Client, USER_AGENT, assert_public, canonical_url, read_json, write_json
from claude_editorial import NoRedirect
from editorial_source import same_publisher

# Public list boundaries verified 4 December 2026. If layout/labels change,
# fail closed instead of substituting editorial Top Stories for popularity.
LISTS = {
    "techmoran-com": {"url": "https://techmoran.com/", "container": "wpb_wrapper", "label": "Most Popular"},
    "dailynewsegypt-com": {"url": "https://dailynewsegypt.com/", "container": "elementor-element-5905ac0", "label": "Most Popular in This Month"},
}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class Node:
    def __init__(self, tag="", attrs=None):
        self.tag, self.attrs, self.children, self.parts = tag, dict(attrs or []), [], []

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def text(self):
        return " ".join(" ".join(n.parts) for n in self.walk()).strip()


class ListParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                self.stack = self.stack[:i]
                break

    def handle_data(self, data):
        if not any(n.tag in {"script", "style", "noscript"} for n in self.stack):
            self.stack[-1].parts.append(data)


def parse_list(html, spec):
    parser = ListParser()
    parser.feed(html)
    containers = [n for n in parser.root.walk() if spec["container"] in n.attrs.get("class", "").split()
                  and any(" ".join(x.text().split()).casefold() == spec["label"].casefold()
                          for x in n.walk() if x.tag in {"h2", "h3", "h4", "span", "div"})]
    if len(containers) != 1:
        raise ValueError("Popularity list is missing or ambiguous")
    urls = []
    for node in containers[0].walk():
        if node.tag != "a":
            continue
        url = canonical_url(node.attrs.get("href", ""), spec["url"])
        if (url and same_publisher(url, spec["url"]) and
                re.match(r"/20\d{2}/\d{2}/\d{2}/[^/]+", urlsplit(url).path) and url not in urls):
            urls.append(url)
    if not 1 <= len(urls) <= 20:
        raise ValueError("Popularity list size is unexpected")
    return urls


def fetch_page(url, robots=None, opener=None):
    robots, opener = robots or Client(), opener or build_opener(NoRedirect())
    current = url
    for _ in range(4):
        if urlsplit(current).scheme != "https" or not same_publisher(current, url):
            raise ValueError("Popularity page left its publisher")
        assert_public(current)
        if not robots.allowed(current):
            raise ValueError("Publisher excludes automated access")
        try:
            with opener.open(Request(current, headers={"User-Agent": USER_AGENT, "Accept": "text/html"}), timeout=20) as response:
                if "text/html" not in response.headers.get("Content-Type", "").lower():
                    raise ValueError("Popularity page is not HTML")
                raw = response.read(3_000_001)
                if len(raw) > 3_000_000:
                    raise ValueError("Popularity page is too large")
                return raw.decode(response.headers.get_content_charset() or "utf-8", "replace")
        except HTTPError as error:
            if error.code not in {301, 302, 303, 307, 308}:
                raise
            current = canonical_url(urljoin(current, error.headers.get("Location", "")))
    raise ValueError("Too many popularity page redirects")


def collect_popularity(config, output, now=None, fetch=fetch_page):
    now = now or datetime.now(timezone.utc)
    result = {"version": 1, "checkedAt": now.isoformat(), "sources": [], "articles": {}}
    enabled = {s["id"] for s in config["sources"] if s.get("enabled")}
    for source_id, spec in LISTS.items():
        if source_id not in enabled:
            continue
        status = {"id": source_id, "listUrl": spec["url"], "label": spec["label"]}
        try:
            urls = parse_list(fetch(spec["url"]), spec)
            for url in urls:
                result["articles"][url] = {"sourceId": source_id, "listUrl": spec["url"], "label": spec["label"], "observedAt": now.isoformat()}
            status.update(status="ok", entries=len(urls))
        except Exception as error:
            status.update(status="unavailable", error=str(error)[:180])
        result["sources"].append(status)
    write_json(output / "popularity.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data"))
    args = parser.parse_args()
    result = collect_popularity(read_json(Path("config/sources.json")), args.output)
    print(json.dumps({"checkedAt": result["checkedAt"], "sources": result["sources"]}, indent=2))
