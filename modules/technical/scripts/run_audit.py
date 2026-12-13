#!/usr/bin/env python3
"""Bounded, public-readonly technical SEO auditor using the Python standard library."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from collections import Counter, deque
from html.parser import HTMLParser
from pathlib import Path


USER_AGENT = "SEO-Technical-Health-Auditor/1.0"
STATUS_LABELS = {
    "normal": "正常",
    "abnormal": "异常",
    "unknown": "未知",
    "not_applicable": "不适用",
}
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "": 9}


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso_time(value: dt.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def normalize_url(value: str, base: str | None = None) -> str:
    value = urllib.parse.urljoin(base or "", value.strip())
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    host = parsed.hostname.lower() if parsed.hostname else ""
    port = parsed.port
    if port and not ((parsed.scheme.lower() == "http" and port == 80) or (parsed.scheme.lower() == "https" and port == 443)):
        host = f"{host}:{port}"
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    return urllib.parse.urlunsplit((parsed.scheme.lower(), host, path, parsed.query, ""))


def same_site(url: str, site: str) -> bool:
    a = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    b = (urllib.parse.urlsplit(site).hostname or "").lower().removeprefix("www.")
    return a == b


def detect_chrome_path(explicit: str | None = None) -> str:
    if explicit:
        return str(Path(explicit).expanduser().resolve())
    return next((candidate for candidate in [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
    ] if candidate and Path(candidate).exists()), "")


class RedirectRecorder(urllib.request.HTTPRedirectHandler):
    def __init__(self) -> None:
        super().__init__()
        self.chain: list[str] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        self.chain.append(normalize_url(newurl, req.full_url))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, timeout: float, retries: int = 2) -> dict:
    last_result = None
    for attempt in range(retries + 1):
        redirects = RedirectRecorder()
        opener = urllib.request.build_opener(redirects)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xml,text/plain,*/*;q=0.1"},
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read(8_000_000)
                return {
                    "status_code": int(response.status),
                    "final_url": normalize_url(response.geturl()),
                    "redirect_chain": redirects.chain,
                    "headers": {k.lower(): v for k, v in response.headers.items()},
                    "body": body,
                    "error": "",
                }
        except urllib.error.HTTPError as exc:
            headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            try:
                error_body = exc.read(1_000_000)
            except Exception:
                error_body = b""
            last_result = {
                "status_code": int(exc.code),
                "final_url": normalize_url(exc.geturl()),
                "redirect_chain": redirects.chain,
                "headers": headers,
                "body": error_body,
                "error": f"HTTP {exc.code}",
            }
            if exc.code not in {429, 503} or attempt >= retries:
                return last_result
            retry_after = headers.get("retry-after", "")
            wait = float(retry_after) if retry_after.isdigit() else 2.0 * (attempt + 1)
            time.sleep(min(wait, 15.0))
        except Exception as exc:  # network/TLS errors are evidence, not fatal tracebacks
            last_result = {
                "status_code": 0,
                "final_url": url,
                "redirect_chain": redirects.chain,
                "headers": {},
                "body": b"",
                "error": f"{type(exc).__name__}: {exc}",
            }
            if attempt >= retries:
                return last_result
            time.sleep(1.0 * (attempt + 1))
    return last_result


class PageParser(HTMLParser):
    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.title_parts: list[str] = []
        self.h1_parts: list[list[str]] = []
        self.h1_classes: list[str] = []
        self.h1_image_alts: list[list[str]] = []
        self.links: list[str] = []
        self.meta_description = ""
        self.meta_robots: list[str] = []
        self.canonical = ""
        self.lang = ""
        self.viewport = ""
        self.hreflang: list[str] = []
        self.schema_types: list[str] = []
        self.jsonld_count = 0
        self.images = 0
        self.images_missing_alt = 0
        self.images_empty_alt = 0
        self.text_parts: list[str] = []
        self._in_title = False
        self._title_complete = False
        self._h1_index: int | None = None
        self._ignore_depth = 0
        self._jsonld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        tag = tag.lower()
        if self._ignore_depth:
            if tag in {"script", "style", "noscript"}:
                self._ignore_depth += 1
            return
        if tag in {"script", "style", "noscript"}:
            self._ignore_depth += 1
        if tag == "script" and "ld+json" in values.get("type", "").lower():
            self._jsonld = True
            self.jsonld_count += 1
        if tag == "html":
            self.lang = values.get("lang", "").strip()
        elif tag == "title" and not self._title_complete:
            self._in_title = True
        elif tag == "h1":
            self.h1_parts.append([])
            self.h1_classes.append(values.get("class", "").strip())
            self.h1_image_alts.append([])
            self._h1_index = len(self.h1_parts) - 1
        elif tag == "meta":
            name = values.get("name", "").lower()
            if name == "description":
                self.meta_description = values.get("content", "").strip()
            elif name in {"robots", "googlebot"}:
                self.meta_robots.append(values.get("content", "").lower())
            elif name == "viewport":
                self.viewport = values.get("content", "").strip()
        elif tag == "link":
            rel = {item.lower() for item in values.get("rel", "").split()}
            href = normalize_url(values.get("href", ""), self.page_url)
            if "canonical" in rel:
                self.canonical = href
            if "alternate" in rel and values.get("hreflang"):
                self.hreflang.append(values.get("hreflang", ""))
        elif tag == "a":
            href = normalize_url(values.get("href", ""), self.page_url)
            if href:
                self.links.append(href)
        elif tag == "img":
            self.images += 1
            if self._h1_index is not None:
                self.h1_image_alts[self._h1_index].append(values.get("alt", "").strip())
            if "alt" not in values:
                self.images_missing_alt += 1
            elif not values.get("alt", "").strip():
                self.images_empty_alt += 1
            elif self._h1_index is not None:
                # A non-empty image alt is its text equivalent inside a heading.
                self.h1_parts[self._h1_index].append(values["alt"].strip())

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
            if self.title_parts:
                self._title_complete = True
        elif tag == "h1":
            self._h1_index = None
        elif tag in {"script", "style", "noscript"}:
            self._ignore_depth = max(0, self._ignore_depth - 1)
            if tag == "script":
                self._jsonld = False

    def handle_data(self, data: str) -> None:
        clean = re.sub(r"\s+", " ", data).strip()
        if not clean:
            return
        if self._jsonld:
            self.schema_types.extend(re.findall(r'["\']@type["\']\s*:\s*["\']([^"\']+)', data, flags=re.I))
        if self._in_title:
            self.title_parts.append(clean)
        if self._h1_index is not None:
            self.h1_parts[self._h1_index].append(clean)
        if not self._ignore_depth:
            self.text_parts.append(clean)

    def result(self) -> dict:
        return {
            "title": " ".join(self.title_parts).strip(),
            "meta_description": self.meta_description,
            "h1s": [" ".join(parts).strip() for parts in self.h1_parts],
            "h1_classes": self.h1_classes,
            "h1_image_alts": self.h1_image_alts,
            "canonical": self.canonical,
            "meta_robots": ",".join(self.meta_robots),
            "links": sorted(set(self.links)),
            "lang": self.lang,
            "viewport": self.viewport,
            "hreflang": sorted(set(self.hreflang)),
            "jsonld_count": self.jsonld_count,
            "schema_types": sorted(set(self.schema_types)),
            "images": self.images,
            "images_missing_alt": self.images_missing_alt,
            "images_empty_alt": self.images_empty_alt,
            "word_count": len(re.findall(r"\b[\w'-]+\b", " ".join(self.text_parts))),
        }


def decode_body(result: dict) -> str:
    content_type = result.get("headers", {}).get("content-type", "")
    match = re.search(r"charset=([\w-]+)", content_type, flags=re.I)
    encoding = match.group(1) if match else "utf-8"
    try:
        return result.get("body", b"").decode(encoding, errors="replace")
    except LookupError:
        return result.get("body", b"").decode("utf-8", errors="replace")


def parse_html_bytes(body: bytes, page_url: str) -> dict | None:
    if not body:
        return None
    parser_obj = PageParser(page_url)
    try:
        html_text = body.decode("utf-8", errors="replace")
        parser_obj.feed(html_text)
        result = parser_obj.result()
        html_lower = html_text.lower()
        result["platform"] = "shopify" if any(marker in html_lower for marker in ["/cdn/shop/", "cdn.shopify.com", "shopify.theme"]) else "generic"
        return result
    except Exception:
        return None


def blank_html_sample(url: str, provider: str) -> dict:
    return {
        "url": normalize_url(url),
        "final_url": normalize_url(url),
        "provider": provider,
        "source_observed_at": "",
        "body": b"",
        "html_artifact": "",
        "screenshot_artifact": "",
        "error": "",
    }


def load_html_import(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("samples"), list):
        raise ValueError("Expected an HTML browser-evidence object with a samples list.")
    rows = []
    for imported in payload["samples"]:
        if not isinstance(imported, dict):
            continue
        url = normalize_url(str(imported.get("url", "")))
        html_value = str(imported.get("html_path", ""))
        if not url or not html_value:
            raise ValueError("Each HTML sample requires url and html_path.")
        html_path = Path(html_value).expanduser()
        if not html_path.is_absolute():
            html_path = (path.parent / html_path).resolve()
        if not html_path.exists():
            raise ValueError(f"HTML sample file was not found: {html_path}")
        if html_path.stat().st_size > 8_000_000:
            raise ValueError(f"HTML sample exceeds the 8 MB limit: {html_path}")
        body = html_path.read_bytes()
        expected_sha = str(imported.get("sha256", "")).lower()
        actual_sha = hashlib.sha256(body).hexdigest()
        if expected_sha and expected_sha != actual_sha:
            raise ValueError(f"HTML sample checksum mismatch: {html_path}")
        screenshot_value = str(imported.get("screenshot_path", ""))
        screenshot_path = Path(screenshot_value).expanduser() if screenshot_value else None
        if screenshot_path and not screenshot_path.is_absolute():
            screenshot_path = (path.parent / screenshot_path).resolve()
        sample = blank_html_sample(url, str(imported.get("provider") or payload.get("source") or "browser_html_import"))
        sample.update({
            "final_url": normalize_url(str(imported.get("final_url") or url)),
            "source_observed_at": str(imported.get("observed_at") or payload.get("observed_at") or ""),
            "body": body,
            "html_artifact": str(html_path),
            "screenshot_artifact": str(screenshot_path) if screenshot_path and screenshot_path.exists() else "",
        })
        rows.append(sample)
    return rows


def choose_html_import(rows: list[dict], url: str) -> dict | None:
    normalized = normalize_url(url)
    for row in rows:
        if normalize_url(str(row.get("url", ""))) == normalized:
            return dict(row)
    return None


def run_chrome_html(url: str, chrome_path: str, timeout: float, wait_ms: int, artifact_path: Path) -> dict:
    sample = blank_html_sample(url, "local_chrome_render")
    if not chrome_path:
        sample["error"] = "Chrome executable was not found. Provide --html-import browser evidence."
        return sample
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="seo-technical-chrome-") as profile:
        command = [
            chrome_path,
            "--headless=new",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-gpu",
            "--disable-software-rasterizer",
            "--disable-dev-shm-usage",
            "--renderer-process-limit=1",
            f"--user-data-dir={profile}",
            f"--virtual-time-budget={wait_ms}",
            "--dump-dom",
            url,
        ]
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except Exception as exc:
            sample["error"] = f"Local Chrome could not start: {type(exc).__name__}: {exc}"
            return sample
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=5)
            except Exception:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except Exception:
                    process.kill()
                stdout, stderr = process.communicate()
            sample["error"] = f"Local Chrome render timed out after {timeout:.0f}s. Use real-browser DOM import."
            return sample
    body = stdout[:8_000_000]
    if process.returncode or not re.search(br"<html[\s>]", body, flags=re.I):
        detail = stderr.decode("utf-8", errors="replace").strip()[-400:]
        sample["error"] = f"Local Chrome render exit={process.returncode}: {detail or 'no HTML document returned'}"
        return sample
    artifact_path.write_bytes(body)
    sample.update({
        "source_observed_at": iso_time(utc_now()),
        "body": body,
        "html_artifact": str(artifact_path),
    })
    return sample


def persist_html_sample(sample: dict, artifact_dir: Path) -> dict:
    if not sample.get("body"):
        return sample
    artifact_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(sample["url"].encode()).hexdigest()[:12]
    provider = re.sub(r"[^a-z0-9_-]+", "-", str(sample.get("provider", "html")).lower()).strip("-") or "html"
    html_path = artifact_dir / f"{digest}-{provider}.html"
    html_path.write_bytes(sample["body"])
    sample["html_artifact"] = str(html_path)
    screenshot_source = Path(str(sample.get("screenshot_artifact", ""))) if sample.get("screenshot_artifact") else None
    if screenshot_source and screenshot_source.exists():
        suffix = screenshot_source.suffix.lower() or ".png"
        screenshot_path = artifact_dir / f"{digest}-{provider}{suffix}"
        if screenshot_source.resolve() != screenshot_path.resolve():
            shutil.copy2(screenshot_source, screenshot_path)
        sample["screenshot_artifact"] = str(screenshot_path)
    return sample


def html_sample_row(sample: dict, parsed: dict | None, direct_http_status: int) -> dict:
    parsed = parsed or {}
    internal_links = sum(1 for link in parsed.get("links", []) if same_site(link, sample.get("url", "")))
    return {
        "url": sample.get("url", ""),
        "final_url": sample.get("final_url", ""),
        "direct_http_status": direct_http_status or "",
        "provider": sample.get("provider", ""),
        "source_observed_at": sample.get("source_observed_at", ""),
        "html_bytes": len(sample.get("body", b"")),
        "title": parsed.get("title", ""),
        "title_length": len(parsed.get("title", "")),
        "meta_description_length": len(parsed.get("meta_description", "")),
        "h1_elements": len(parsed.get("h1s", [])),
        "h1_non_empty": sum(bool(item) for item in parsed.get("h1s", [])),
        "canonical": parsed.get("canonical", ""),
        "jsonld_count": parsed.get("jsonld_count", ""),
        "internal_link_count": internal_links,
        "image_count": parsed.get("images", ""),
        "html_artifact": sample.get("html_artifact", ""),
        "screenshot_artifact": sample.get("screenshot_artifact", ""),
        "error": sample.get("error", ""),
    }


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_sitemap_xml(body: bytes, url: str) -> tuple[str, list[str]]:
    if body[:2] == b"\x1f\x8b" or url.lower().endswith(".gz"):
        body = gzip.decompress(body)
    root = ET.fromstring(body)
    kind = local_name(root.tag)
    values = []
    for node in root.iter():
        if local_name(node.tag) == "loc" and node.text:
            values.append(node.text.strip())
    return kind, values


def discover_sitemaps(site: str, robots_text: str, timeout: float, max_sitemaps: int, retries: int) -> dict:
    seeds = []
    for line in robots_text.splitlines():
        if line.lower().startswith("sitemap:"):
            value = normalize_url(line.split(":", 1)[1].strip(), site)
            if value:
                seeds.append(value)
    if not seeds:
        seeds = [normalize_url("/sitemap.xml", site)]

    queue = deque(dict.fromkeys(seeds))
    seen_sitemaps: set[str] = set()
    urls: list[str] = []
    errors: list[str] = []
    while queue and len(seen_sitemaps) < max_sitemaps:
        sitemap_url = queue.popleft()
        if sitemap_url in seen_sitemaps:
            continue
        seen_sitemaps.add(sitemap_url)
        result = fetch(sitemap_url, timeout, retries)
        if result["status_code"] != 200 or not result["body"]:
            errors.append(f"{sitemap_url}: {result['error'] or result['status_code']}")
            continue
        try:
            kind, values = parse_sitemap_xml(result["body"], sitemap_url)
        except Exception as exc:
            errors.append(f"{sitemap_url}: {type(exc).__name__}: {exc}")
            continue
        if kind == "sitemapindex":
            for value in values:
                child = normalize_url(value, sitemap_url)
                if child and child not in seen_sitemaps:
                    queue.append(child)
        elif kind == "urlset":
            for value in values:
                page = normalize_url(value, sitemap_url)
                if page and same_site(page, site):
                    urls.append(page)
        else:
            errors.append(f"{sitemap_url}: unsupported root {kind}")
    complete = not queue and not errors
    return {
        "seed_urls": seeds,
        "sitemaps_fetched": len(seen_sitemaps),
        "urls": list(dict.fromkeys(urls)),
        "errors": errors,
        "complete": complete,
    }


def select_urls(site: str, candidates: list[str], limit: int) -> list[str]:
    home = normalize_url(site)
    buckets = {"home": deque(), "collections": deque(), "products": deque(), "pages": deque(), "blogs": deque(), "other": deque()}
    for url in dict.fromkeys([home, *candidates]):
        path = urllib.parse.urlsplit(url).path
        if url == home or path == "/":
            key = "home"
        elif path.startswith("/collections/"):
            key = "collections"
        elif path.startswith("/products/"):
            key = "products"
        elif path.startswith("/pages/"):
            key = "pages"
        elif path.startswith("/blogs/"):
            key = "blogs"
        else:
            key = "other"
        buckets[key].append(url)
    chosen: list[str] = []
    order = ["home", "collections", "products", "pages", "blogs", "other"]
    while len(chosen) < limit and any(buckets[key] for key in order):
        for key in order:
            if buckets[key] and len(chosen) < limit:
                chosen.append(buckets[key].popleft())
    return chosen


def strategic_sample(site, candidates, limit, pages):
    if not pages:
        return select_urls(site, candidates, limit)
    allowed = set(candidates)
    first = [normalize_url(site)]
    for url, info in pages.items():
        if info["tier"] in ("S", "A") and (url in allowed or info["pinned"]) and same_site(url, site):
            if url not in first and (info["tier"] == "S" or len(first) < max(1, limit * 3 // 4)):
                first.append(url)
    return list(dict.fromkeys(first + select_urls(site, candidates, limit)))[:limit]


def finding(check: str, url: str, status: str, priority: str, category: str, evidence: str, recommendation: str, source: str, observed_at: str) -> dict:
    digest = hashlib.sha1(f"{check}|{url}|{source}".encode()).hexdigest()[:12]
    return {
        "finding_id": f"tech-{digest}",
        "status": status,
        "priority": priority if status == "abnormal" else "",
        "category": category,
        "check": check,
        "url": url,
        "evidence": evidence[:600],
        "recommendation": recommendation if status == "abnormal" else "",
        "source": source,
        "observed_at": observed_at,
    }


def evaluate_page(page: dict, in_sitemap: bool, observed_at: str) -> list[dict]:
    url = page["requested_url"]
    result = page["response"]
    parsed = page.get("parsed")
    html_provider = page.get("html_provider", "unavailable")
    effective_final_url = page.get("effective_final_url") or result["final_url"]
    rows: list[dict] = []
    code = result["status_code"]
    if not code:
        rows.append(finding("http_status", url, "unknown", "", "access", result["error"], "", "direct_http", observed_at))
    elif code == 200:
        rows.append(finding("http_status", url, "normal", "", "access", f"HTTP {code}", "", "direct_http", observed_at))
    elif code == 429:
        rows.append(finding("http_status", url, "unknown", "", "access", "HTTP 429 after bounded retries; the audit client was rate limited.", "", "direct_http", observed_at))
    else:
        priority = "P0" if code >= 500 else "P1"
        rows.append(finding("http_status", url, "abnormal", priority, "access", f"HTTP {code}", "Restore a 200 response or remove/redirect the broken discovered URL.", "direct_http", observed_at))

    redirects = result.get("redirect_chain", [])
    redirect_status = "abnormal" if redirects else ("normal" if code == 200 else "unknown")
    rows.append(finding("redirect_chain", url, redirect_status, "P1" if len(redirects) > 1 else "P2", "access", f"{len(redirects)} redirect(s); direct final={result['final_url']}", "Use a direct canonical URL in internal links and sitemaps; collapse redirect chains.", "direct_http", observed_at))

    html_status = "normal" if parsed else "unknown"
    html_evidence = f"provider={html_provider}; bytes={page.get('html_bytes', 0)}; final={effective_final_url}"
    if page.get("html_error"):
        html_evidence += f"; error={page['html_error']}"
    rows.append(finding("html_parse", url, html_status, "", "access", html_evidence, "", html_provider, observed_at))

    if not parsed:
        for check, category in [("indexability", "indexing"), ("title", "on_page"), ("meta_description", "on_page"), ("h1", "on_page"), ("canonical", "canonicalization"), ("structured_data", "structured_data"), ("mobile_viewport", "mobile"), ("image_alt", "accessibility"), ("internal_links", "internal_links")]:
            rows.append(finding(check, url, "unknown", "", category, "HTML was not available for parsing.", "", "html", observed_at))
        return rows

    robot_tokens = {item.strip() for item in parsed["meta_robots"].split(",") if item.strip()}
    noindex = any("noindex" in item for item in robot_tokens)
    if noindex and in_sitemap:
        rows.append(finding("indexability", url, "abnormal", "P0", "indexing", f"meta robots={parsed['meta_robots']}; URL is in sitemap", "Remove noindex from an intended indexable URL or remove the URL from the sitemap after approval.", "html+sitemap", observed_at))
    elif noindex:
        rows.append(finding("indexability", url, "abnormal", "P1", "indexing", f"meta robots={parsed['meta_robots']}", "Confirm the noindex is intentional.", "html", observed_at))
    else:
        rows.append(finding("indexability", url, "normal", "", "indexing", f"meta robots={parsed['meta_robots'] or 'not present'}", "", "html", observed_at))

    title = parsed["title"]
    if not title:
        rows.append(finding("title", url, "abnormal", "P1", "on_page", "Title is missing.", "Write a unique, intent-aligned title.", "html", observed_at))
    elif len(title) < 15 or len(title) > 70:
        rows.append(finding("title", url, "abnormal", "P2", "on_page", f"{len(title)} characters: {title}", "Review the title for clarity and likely search-result truncation; length is a heuristic, not a hard limit.", "html", observed_at))
    else:
        rows.append(finding("title", url, "normal", "", "on_page", f"{len(title)} characters: {title}", "", "html", observed_at))

    meta = parsed["meta_description"]
    if not meta:
        rows.append(finding("meta_description", url, "abnormal", "P2", "on_page", "Meta description is missing.", "Draft a unique description that matches page intent and avoids unsupported claims.", "html", observed_at))
    elif len(meta) < 50 or len(meta) > 180:
        rows.append(finding("meta_description", url, "abnormal", "P3", "on_page", f"{len(meta)} characters", "Review clarity and likely snippet truncation; length is an editorial heuristic.", "html", observed_at))
    else:
        rows.append(finding("meta_description", url, "normal", "", "on_page", f"{len(meta)} characters", "", "html", observed_at))

    raw_h1_count = len(parsed["h1s"])
    h1s = [item for item in parsed["h1s"] if item]
    if len(h1s) == 1:
        rows.append(finding("h1", url, "normal", "", "on_page", h1s[0], "", "html", observed_at))
    else:
        rows.append(finding(
            "h1",
            url,
            "abnormal",
            "P2",
            "on_page",
            f"H1 elements={raw_h1_count}; non-empty={len(h1s)}; values={h1s[:3]}; classes={parsed.get('h1_classes', [])[:3]}; image_alts={parsed.get('h1_image_alts', [])[:3]}",
            "Use one clear primary H1 that reflects page intent.",
            "html",
            observed_at,
        ))

    canonical = parsed["canonical"]
    if not canonical:
        rows.append(finding("canonical", url, "abnormal", "P1", "canonicalization", "Canonical is missing.", "Add a reviewed canonical URL for this indexable page.", "html", observed_at))
    elif canonical != effective_final_url:
        rows.append(finding("canonical", url, "abnormal", "P1", "canonicalization", f"canonical={canonical}; final={effective_final_url}", "Confirm whether cross/self-canonicalization is intentional and align sitemap/internal links after approval.", "html", observed_at))
    else:
        rows.append(finding("canonical", url, "normal", "", "canonicalization", f"canonical={canonical}", "", "html", observed_at))

    needs_schema = urllib.parse.urlsplit(url).path.startswith(("/products/", "/blogs/"))
    if parsed["jsonld_count"]:
        rows.append(finding("structured_data", url, "normal", "", "structured_data", f"JSON-LD blocks={parsed['jsonld_count']}; types={parsed['schema_types'][:6]}", "", "html", observed_at))
    elif needs_schema:
        rows.append(finding("structured_data", url, "abnormal", "P2", "structured_data", "No JSON-LD block detected in server HTML.", "Validate the rendered DOM and add applicable, truthful schema only after review.", "html", observed_at))
    else:
        rows.append(finding("structured_data", url, "not_applicable", "", "structured_data", "No page-type requirement inferred.", "", "html", observed_at))

    rows.append(finding("hreflang", url, "normal" if parsed["hreflang"] else "not_applicable", "", "international", f"hreflang={parsed['hreflang'] or 'not detected'}", "", "html", observed_at))
    rows.append(finding("mobile_viewport", url, "normal" if parsed["viewport"] else "abnormal", "P1", "mobile", f"viewport={parsed['viewport'] or 'missing'}", "Add a responsive viewport declaration.", "html", observed_at))

    if parsed["images"] == 0:
        image_status = "not_applicable"
    elif parsed["images_missing_alt"]:
        image_status = "abnormal"
    else:
        image_status = "normal"
    rows.append(finding("image_alt", url, image_status, "P2", "accessibility", f"images={parsed['images']}; missing_alt_attribute={parsed['images_missing_alt']}; empty_alt={parsed['images_empty_alt']}", "Add concise, useful alt text to meaningful images; keep intentionally decorative images with an empty alt attribute.", "html", observed_at))

    internal_count = sum(1 for link in parsed["links"] if same_site(link, url))
    rows.append(finding("internal_links", url, "normal" if internal_count else "abnormal", "P1", "internal_links", f"internal links found={internal_count}", "Add crawlable contextual or navigational internal links.", "html", observed_at))
    return rows


def metric_status(value: float | None, good: float, poor: float) -> tuple[str, str]:
    if value is None:
        return "unknown", ""
    if value <= good:
        return "normal", ""
    return "abnormal", "P1"


def blank_pagespeed_sample(url: str, strategy: str, provider: str) -> dict:
    return {
        "url": normalize_url(url),
        "strategy": strategy,
        "provider": provider,
        "report_url": "",
        "source_observed_at": "",
        "lighthouse_version": "",
        "chrome_version": "",
        "performance_score": None,
        "seo_score": None,
        "lab_fcp_ms": None,
        "lab_lcp_ms": None,
        "lab_inp_ms": None,
        "lab_tbt_ms": None,
        "lab_cls": None,
        "lab_speed_index_ms": None,
        "field_fcp_ms": None,
        "field_lcp_ms": None,
        "field_inp_ms": None,
        "field_cls": None,
        "field_ttfb_ms": None,
        "field_category": "",
        "render_blocking_savings_ms": None,
        "cache_savings_kib": None,
        "legacy_js_savings_kib": None,
        "unused_js_kib": None,
        "unused_css_kib": None,
        "network_payload_kib": None,
        "js_execution_ms": None,
        "main_thread_ms": None,
        "long_tasks_count": None,
        "fallback_reason": "",
        "error": "",
    }


def score_fraction(value):  # noqa: ANN001
    if not isinstance(value, (int, float)):
        return None
    return value / 100.0 if 1 < value <= 100 else value


def parse_pagespeed_payload(payload: dict, url: str, strategy: str, provider: str, report_url: str = "") -> dict:
    lighthouse = payload.get("lighthouseResult", payload)
    audits = lighthouse.get("audits", {})
    categories = lighthouse.get("categories", {})
    sample = blank_pagespeed_sample(url, strategy, provider)
    sample.update({
        "report_url": report_url,
        "source_observed_at": payload.get("analysisUTCTimestamp") or lighthouse.get("fetchTime", ""),
        "lighthouse_version": lighthouse.get("lighthouseVersion", ""),
        "chrome_version": lighthouse.get("environment", {}).get("hostUserAgent", ""),
        "performance_score": score_fraction(categories.get("performance", {}).get("score")),
        "seo_score": score_fraction(categories.get("seo", {}).get("score")),
        "lab_fcp_ms": audits.get("first-contentful-paint", {}).get("numericValue"),
        "lab_lcp_ms": audits.get("largest-contentful-paint", {}).get("numericValue"),
        "lab_inp_ms": audits.get("interaction-to-next-paint", {}).get("numericValue"),
        "lab_tbt_ms": audits.get("total-blocking-time", {}).get("numericValue"),
        "lab_cls": audits.get("cumulative-layout-shift", {}).get("numericValue"),
        "lab_speed_index_ms": audits.get("speed-index", {}).get("numericValue"),
    })
    field = payload.get("loadingExperience", {}).get("metrics", {})
    sample["field_fcp_ms"] = field.get("FIRST_CONTENTFUL_PAINT_MS", {}).get("percentile")
    sample["field_lcp_ms"] = field.get("LARGEST_CONTENTFUL_PAINT_MS", {}).get("percentile")
    sample["field_inp_ms"] = field.get("INTERACTION_TO_NEXT_PAINT", {}).get("percentile")
    sample["field_ttfb_ms"] = field.get("EXPERIMENTAL_TIME_TO_FIRST_BYTE", {}).get("percentile")
    cls = field.get("CUMULATIVE_LAYOUT_SHIFT_SCORE", {}).get("percentile")
    sample["field_cls"] = (cls / 100.0) if isinstance(cls, (int, float)) and cls > 1 else cls
    sample["field_category"] = payload.get("loadingExperience", {}).get("overall_category", "")
    unused_js_bytes = audits.get("unused-javascript", {}).get("details", {}).get("overallSavingsBytes")
    unused_css_bytes = audits.get("unused-css-rules", {}).get("details", {}).get("overallSavingsBytes")
    cache_bytes = audits.get("uses-long-cache-ttl", {}).get("details", {}).get("overallSavingsBytes")
    legacy_js_bytes = audits.get("legacy-javascript", {}).get("details", {}).get("overallSavingsBytes")
    payload_bytes = audits.get("total-byte-weight", {}).get("numericValue")
    sample.update({
        "render_blocking_savings_ms": audits.get("render-blocking-resources", {}).get("numericValue"),
        "cache_savings_kib": cache_bytes / 1024 if isinstance(cache_bytes, (int, float)) else None,
        "legacy_js_savings_kib": legacy_js_bytes / 1024 if isinstance(legacy_js_bytes, (int, float)) else None,
        "unused_js_kib": unused_js_bytes / 1024 if isinstance(unused_js_bytes, (int, float)) else None,
        "unused_css_kib": unused_css_bytes / 1024 if isinstance(unused_css_bytes, (int, float)) else None,
        "network_payload_kib": payload_bytes / 1024 if isinstance(payload_bytes, (int, float)) else None,
        "js_execution_ms": audits.get("bootup-time", {}).get("numericValue"),
        "main_thread_ms": audits.get("mainthread-work-breakdown", {}).get("numericValue"),
        "long_tasks_count": len(audits.get("long-tasks", {}).get("details", {}).get("items", [])) or None,
    })
    return sample


def pagespeed_api_error(result: dict) -> str:
    try:
        error = json.loads(result.get("body") or b"{}").get("error", {})
    except Exception:
        error = {}
    message = str(error.get("message", "")).strip()
    message = re.sub(r"\s+for consumer\s+'.*?'\.?$", ".", message)
    status = str(error.get("status", "")).strip()
    reason = ""
    quota = ""
    for detail in error.get("details", []):
        if str(detail.get("@type", "")).endswith("ErrorInfo"):
            reason = str(detail.get("reason", ""))
            metadata = detail.get("metadata", {})
            if metadata.get("quota_limit"):
                quota = f"{metadata.get('quota_limit')}={metadata.get('quota_limit_value', 'unknown')}"
            break
    parts = [f"HTTP {result.get('status_code') or 'error'}", status, reason, quota, message]
    return "; ".join(part for part in parts if part)[:600]


def run_pagespeed_api(url: str, strategy: str, timeout: float, api_key: str, _retries: int, raw_path: Path) -> dict:
    params = [("url", url), ("strategy", strategy), ("category", "performance"), ("category", "seo")]
    if api_key:
        params.append(("key", api_key))
    endpoint = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed?" + urllib.parse.urlencode(params)
    # PSI queries consume quota; a quota 429 is deterministic and must not be retried in a loop.
    result = fetch(endpoint, timeout, 0)
    if result["status_code"] != 200:
        sample = blank_pagespeed_sample(url, strategy, "pagespeed_api")
        sample["error"] = pagespeed_api_error(result)
        return sample
    try:
        payload = json.loads(result["body"])
    except Exception as exc:
        sample = blank_pagespeed_sample(url, strategy, "pagespeed_api")
        sample["error"] = f"Invalid JSON: {exc}"
        return sample
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return parse_pagespeed_payload(payload, url, strategy, "pagespeed_api")


def run_local_lighthouse(url: str, strategy: str, lighthouse_bin: str, chrome_path: str, timeout: float, raw_path: Path) -> dict:
    sample = blank_pagespeed_sample(url, strategy, "local_lighthouse")
    if not lighthouse_bin:
        sample["error"] = "Local Lighthouse CLI was not found. Install it separately or provide browser/API evidence."
        return sample
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        lighthouse_bin,
        url,
        "--quiet",
        "--output=json",
        f"--output-path={raw_path}",
        "--only-categories=performance,seo",
        "--chrome-flags=--headless=new",
    ]
    if strategy == "desktop":
        command.append("--preset=desktop")
    if chrome_path:
        command.append(f"--chrome-path={chrome_path}")
    try:
        completed = subprocess.run(command, check=False, capture_output=True, text=True, timeout=max(timeout, 120))
    except Exception as exc:
        sample["error"] = f"Local Lighthouse failed: {type(exc).__name__}: {exc}"
        return sample
    if completed.returncode or not raw_path.exists():
        detail = (completed.stderr or completed.stdout or "no report generated").strip()[-500:]
        sample["error"] = f"Local Lighthouse exit={completed.returncode}: {detail}"
        return sample
    try:
        payload = json.loads(raw_path.read_text(encoding="utf-8"))
    except Exception as exc:
        sample["error"] = f"Invalid Lighthouse JSON: {exc}"
        return sample
    return parse_pagespeed_payload(payload, url, strategy, "local_lighthouse")


def load_pagespeed_import(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and isinstance(payload.get("samples"), list):
        rows = []
        document_defaults = {
            "provider": payload.get("source", "pagespeed_web_browser"),
            "report_url": payload.get("report_url", ""),
            "source_observed_at": payload.get("observed_at", ""),
            "fallback_reason": payload.get("fallback_reason", ""),
        }
        for imported in payload["samples"]:
            if not isinstance(imported, dict):
                continue
            sample = blank_pagespeed_sample(imported.get("url", ""), imported.get("strategy", "mobile"), imported.get("provider") or document_defaults["provider"])
            for key in sample:
                if key in imported:
                    sample[key] = imported[key]
            for key, value in document_defaults.items():
                if not sample.get(key):
                    sample[key] = value
            sample["url"] = normalize_url(str(sample["url"]))
            sample["performance_score"] = score_fraction(sample.get("performance_score"))
            sample["seo_score"] = score_fraction(sample.get("seo_score"))
            rows.append(sample)
        return rows
    if isinstance(payload, dict) and ("lighthouseResult" in payload or {"audits", "categories"}.issubset(payload)):
        lighthouse = payload.get("lighthouseResult", payload)
        url = payload.get("id") or lighthouse.get("finalUrl") or lighthouse.get("requestedUrl")
        strategy = "desktop" if lighthouse.get("configSettings", {}).get("formFactor") == "desktop" else "mobile"
        return [parse_pagespeed_payload(payload, url, strategy, "imported_lighthouse")]
    raise ValueError("Unsupported PageSpeed import JSON. Expected compact samples, PSI API JSON, or Lighthouse JSON.")


def choose_import_sample(rows: list[dict], url: str, strategy: str) -> dict | None:
    normalized = normalize_url(url)
    for row in rows:
        if normalize_url(str(row.get("url", ""))) == normalized and row.get("strategy", strategy) == strategy:
            return dict(row)
    return None


def pagespeed_findings(sample: dict, observed_at: str) -> list[dict]:
    url = sample["url"]
    provider = sample.get("provider", "pagespeed")
    if sample.get("error"):
        return [finding("pagespeed", url, "unknown", "", "performance", sample["error"], "", provider, observed_at)]
    rows: list[dict] = []
    for label, field, good, poor, unit, source in [
        ("lcp", "lab_lcp_ms", 2500, 4000, "ms", "pagespeed_lighthouse_lab"),
        ("inp", "lab_inp_ms", 200, 500, "ms", "pagespeed_lighthouse_lab"),
        ("cls", "lab_cls", 0.1, 0.25, "", "pagespeed_lighthouse_lab"),
        ("fcp", "lab_fcp_ms", 1800, 3000, "ms", "pagespeed_lighthouse_lab"),
        ("tbt", "lab_tbt_ms", 200, 600, "ms", "pagespeed_lighthouse_lab"),
        ("speed_index", "lab_speed_index_ms", 3400, 5800, "ms", "pagespeed_lighthouse_lab"),
        ("lcp", "field_lcp_ms", 2500, 4000, "ms", "pagespeed_crux_field"),
        ("inp", "field_inp_ms", 200, 500, "ms", "pagespeed_crux_field"),
        ("cls", "field_cls", 0.1, 0.25, "", "pagespeed_crux_field"),
    ]:
        value = sample.get(field)
        status, priority = metric_status(value, good, poor)
        evidence = f"{source}; provider={provider}; {label.upper()}={value}{unit}" if value is not None else f"{source}; provider={provider}; metric unavailable"
        rows.append(finding(f"{source}_{label}", url, status, priority, "performance", evidence, f"定位该页面的 {label.upper()} 贡献因素，并用相同设备策略复测。", provider, observed_at))
    for category in ["performance", "seo"]:
        value = sample.get(f"{category}_score")
        status = "unknown" if value is None else ("normal" if value >= 0.9 else "abnormal")
        rows.append(finding(f"lighthouse_{category}_score", url, status, "P1", "performance", f"provider={provider}; Lighthouse {category} score={value}", "检查未通过的 Lighthouse 审核；分数仅作为单页实验室样本。", provider, observed_at))
    return rows


def import_screaming_frog(path: Path, observed_at: str) -> list[dict]:
    rows: list[dict] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for item in reader:
            lower = {str(k).strip().lower(): (v or "").strip() for k, v in item.items()}
            url = lower.get("address") or lower.get("url") or lower.get("original url")
            if not url:
                continue
            code_text = lower.get("status code", "")
            try:
                code = int(float(code_text))
            except ValueError:
                code = 0
            status = "unknown" if not code else ("normal" if code == 200 else "abnormal")
            priority = "P0" if code >= 500 else "P1"
            rows.append(finding("screaming_frog_http_status", normalize_url(url), status, priority, "access", f"exported status={code_text or 'missing'}", "Resolve non-200 internal URLs or update source links.", "screaming_frog_csv", observed_at))
            indexability = lower.get("indexability", "")
            if indexability:
                index_status = "normal" if indexability.lower() == "indexable" else "abnormal"
                rows.append(finding("screaming_frog_indexability", normalize_url(url), index_status, "P1", "indexing", f"indexability={indexability}; status={lower.get('indexability status', '')}", "Confirm intentional exclusions and fix unintended ones.", "screaming_frog_csv", observed_at))
    return rows


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({key: row.get(key, "") for key in columns} for row in rows)


def format_metric(value, scale: float = 1.0, suffix: str = "", digits: int = 2) -> str:  # noqa: ANN001
    if value is None or value == "":
        return "未知"
    return f"{float(value) * scale:.{digits}f}{suffix}"


def format_compact_number(value, suffix: str = "") -> str:  # noqa: ANN001
    if value is None or value == "":
        return ""
    number = float(value)
    return f"{number:,.0f}{suffix}" if number >= 10 else f"{number:g}{suffix}"


def build_action_plan(findings: list[dict], pagespeed_rows: list[dict], site_platform: str = "generic") -> list[dict]:
    abnormal = [row for row in findings if row.get("status") == "abnormal"]
    consumed: set[str] = set()
    actions: list[dict] = []
    sample_by_url = {normalize_url(str(row.get("url", ""))): row for row in pagespeed_rows if row.get("url")}

    performance_checks = {
        "lighthouse_performance_score",
        "pagespeed_lighthouse_lab_fcp",
        "pagespeed_lighthouse_lab_lcp",
        "pagespeed_lighthouse_lab_tbt",
        "pagespeed_lighthouse_lab_cls",
        "pagespeed_lighthouse_lab_speed_index",
    }
    performance_urls = sorted({row["url"] for row in abnormal if row.get("check") in performance_checks})
    for url in performance_urls:
        grouped = [row for row in abnormal if row["url"] == url and row.get("check") in performance_checks]
        consumed.update(row["finding_id"] for row in grouped)
        sample = sample_by_url.get(normalize_url(url), {})
        diagnostics = []
        for key, label, suffix in [
            ("unused_js_kib", "未使用 JS", " KiB"),
            ("unused_css_kib", "未使用 CSS", " KiB"),
            ("render_blocking_savings_ms", "渲染阻塞可节省", " ms"),
            ("js_execution_ms", "JS 执行", " ms"),
            ("main_thread_ms", "主线程工作", " ms"),
            ("network_payload_kib", "网络载荷", " KiB"),
            ("long_tasks_count", "长任务", " 个"),
        ]:
            formatted = format_compact_number(sample.get(key), suffix)
            if formatted:
                diagnostics.append(f"{label} {formatted}")
        platform_step = (
            "1) 在 Shopify 后台进入 Online Store → Themes，复制当前线上主题，只在副本中改动；"
            if site_platform == "shopify"
            else "1) 在 CMS 中复制当前线上主题或创建预发布环境，只在副本中改动；"
        )
        diagnostic_step = f"当前优先证据：{'；'.join(diagnostics)}。" if diagnostics else "先从 Lighthouse 失败审核中确认 LCP 元素、阻塞资源和长任务来源。"
        steps = (
            platform_step
            + "2) 建立首页脚本清单，按主题代码、应用和第三方标签归属；逐项延后非首屏脚本，并在每次改动后回归菜单、搜索、购物车与分析事件；"
            + "3) 在 Lighthouse 中确认真正的 LCP 元素；若为首屏主图，提供匹配展示尺寸的响应式图片，取消该图懒加载，并只对已确认的 LCP 资源设置高优先级；"
            + "4) 处理阻塞首屏的 CSS/JS，删除当前页面不需要的资源，并优化自有静态资源缓存；"
            + f"5) 每轮只改一组资源并记录前后值。{diagnostic_step}"
        )
        metrics = []
        for key, label, suffix in [
            ("performance_score", "Performance", ""),
            ("lab_fcp_ms", "Lab FCP", "ms"),
            ("lab_lcp_ms", "Lab LCP", "ms"),
            ("lab_tbt_ms", "Lab TBT", "ms"),
            ("lab_speed_index_ms", "Speed Index", "ms"),
        ]:
            value = sample.get(key)
            if value is not None:
                shown = float(value) * 100 if key == "performance_score" else float(value)
                metrics.append(f"{label}={format_compact_number(shown, suffix)}")
        actions.append({
            "action_id": f"action-{hashlib.sha1((url + '|page_performance').encode()).hexdigest()[:10]}",
            "priority": "P1",
            "status": "pending_approval",
            "action_type": "page_performance",
            "owner": "前端/CMS 主题开发（主责）；应用与数据负责人（配合）",
            "scope": url,
            "action": "在主题副本中合并处理首页 Lighthouse 实验室性能异常",
            "evidence": f"{len(grouped)} 个性能异常已合并为一个工单；" + ("；".join(metrics) or "详见 technical_findings.csv"),
            "steps": steps,
            "acceptance": "使用同一 URL、mobile 策略连续复测 3 次，取中位数：Lab LCP ≤ 4,000ms、TBT ≤ 600ms、FCP ≤ 3,000ms、Speed Index ≤ 5,800ms；CrUX 状态继续为 PASS；首页视觉、菜单、搜索、购物车和分析事件无回归。",
            "verification": "保留三次 PageSpeed/Lighthouse 原始结果与截图，更新 pagespeed_samples.csv；上线前在主题预览中完成功能回归。",
            "approval_required": "true",
            "approval_action": "批准在主题副本/预发布环境实施；任何发布到线上主题的动作需再次审批。",
        })

    for row in abnormal:
        if row["finding_id"] in consumed or row.get("check") != "h1":
            continue
        consumed.add(row["finding_id"])
        homepage = urllib.parse.urlsplit(row["url"]).path in {"", "/"}
        logo_heading = homepage and any(marker in row["evidence"].lower() for marker in ["header__heading", "logo"])
        platform_step = (
            "1) 在 Shopify 后台进入 Online Store → Themes，复制当前线上主题并打开副本；"
            if site_platform == "shopify"
            else "1) 在 CMS 中复制当前线上主题或创建预发布环境；"
        )
        if logo_heading:
            steps = (
                platform_step
                + "2) 将页头 Logo 的容器从页面主 H1 语义中移出，并给 Logo 图片设置准确品牌替代文本；"
                + "3) 把首页主视觉或首段的核心文案设为唯一、可见的 H1；建议文案草案为“Modern Kitchen & Bathroom Fixtures”，发布前由内容负责人确认；"
                + "4) 检查桌面端与移动端，确保没有重复 H1 且版式不变。"
            )
            action = "修复首页空 H1：让主视觉承担唯一主标题，Logo 不再占用 H1"
            acceptance = "渲染后的 DOM 恰好有 1 个 H1，内容非空且可见；Logo 有准确 alt；页面标题、Canonical、桌面端与移动端版式不受影响。"
        elif homepage:
            steps = platform_step + "2) 定位并移除现有空 H1；3) 把首页主视觉或首段的核心文案设为唯一、可见的 H1；4) 检查桌面端与移动端，确保没有重复 H1 且版式不变。"
            action = "修复首页空 H1，并把主视觉核心文案设为唯一主标题"
            acceptance = "渲染后的 DOM 恰好有 1 个 H1，内容非空且可见；页面标题、Canonical、桌面端与移动端版式不受影响。"
        else:
            steps = platform_step + "2) 为页面添加一个可见且描述页面意图的主 H1；3) 移除重复或空 H1；4) 检查桌面端与移动端版式。"
            action = "补齐页面唯一、可见且非空的 H1"
            acceptance = "渲染后的 DOM 恰好有 1 个 H1，内容非空且可见；页面标题、Canonical、桌面端与移动端版式不受影响。"
        actions.append({
            "action_id": f"action-{hashlib.sha1((row['url'] + '|homepage_h1').encode()).hexdigest()[:10]}",
            "priority": row["priority"] or "P2",
            "status": "pending_approval",
            "action_type": "homepage_h1" if homepage else "page_h1",
            "owner": "内容负责人（文案）；前端/CMS 主题开发（实施）",
            "scope": row["url"],
            "action": action,
            "evidence": row["evidence"],
            "steps": steps,
            "acceptance": acceptance,
            "verification": "重新抓取浏览器 DOM，并在 html_samples.csv 中确认 h1_elements=1、h1_non_empty=1；人工检查桌面端和移动端截图。",
            "approval_required": "true",
            "approval_action": "批准 H1 文案与主题副本修改；任何发布到线上主题的动作需再次审批。",
        })

    for row in abnormal:
        if row["finding_id"] in consumed:
            continue
        actions.append({
            "action_id": f"action-{hashlib.sha1((row['url'] + '|' + row['check']).encode()).hexdigest()[:10]}",
            "priority": row["priority"] or "P3",
            "status": "pending_approval",
            "action_type": row["check"],
            "owner": "SEO 负责人（判断）；前端/CMS 负责人（实施）",
            "scope": row["url"],
            "action": row["recommendation"] or f"处理 {row['check']} 异常",
            "evidence": row["evidence"],
            "steps": "1) 在主题副本或预发布环境定位异常；2) 按建议实施最小改动；3) 复测该检查并回归关联页面。",
            "acceptance": f"technical_findings.csv 中 `{row['check']}` 由 abnormal 变为 normal，且关联页面无功能或视觉回归。",
            "verification": "用相同数据源重新运行技术审计，并保留前后证据。",
            "approval_required": "true",
            "approval_action": "批准在主题副本/预发布环境实施；线上发布需再次审批。",
        })
    return sorted(actions, key=lambda item: (PRIORITY_RANK.get(item["priority"], 9), item["scope"], item["action_id"]))


def group_template_actions(actions):
    groups = {}
    for action in actions:
        url, kind = action["scope"], action["action_type"]
        template = urllib.parse.urlsplit(url).path.strip("/").split("/")[0]
        if template == "blogs" and len(urllib.parse.urlsplit(url).path.strip("/").split("/")) > 2:
            template = "articles"
        if template not in {"products", "articles", "blogs", "collections", "pages"} or kind not in {
            "image_alt", "structured_data", "mobile_viewport", "title", "meta_description", "page_h1"
        }:
            key = (action["action_id"],)
        else:
            evidence = action["evidence"]
            symptom = action["action"]
            if kind == "page_h1":
                symptom = evidence.split("; values=")[0]
            elif re.match(r"^\d+ characters", evidence) and kind in {"title", "meta_description"}:
                symptom = "short" if int(evidence.split()[0]) < (15 if kind == "title" else 50) else "long"
            key = (template, kind, action["priority"], symptom)
        groups.setdefault(key, []).append(action)
    result = []
    for key, items in groups.items():
        urls = list(dict.fromkeys(a["scope"] for a in items))
        item = dict(items[0], affected_urls=json.dumps(urls), affected_count=len(urls))
        if len(urls) > 1:
            item["action_id"] = "group-" + hashlib.sha1(str((key, sorted(urls))).encode()).hexdigest()[:10]
            item["action"] = f"{key[0]} 样本 {len(urls)} 页，先核实是否共用模板，再逐页复查。{item['action']}"
            item["evidence"] = "同类现象，模板原因待验证。首例 " + item["evidence"]
            item["steps"] = "先核对模板与页面字段，原因不同则拆开处理。" + item["steps"]
        result.append(item)
    return result


def build_report(site: str, manifest: dict, findings: list[dict], affected: list[dict], pagespeed_rows: list[dict], actions: list[dict]) -> str:
    abnormal = [row for row in findings if row["status"] == "abnormal"]
    unknown = [row for row in findings if row["status"] == "unknown"]
    top = sorted(abnormal, key=lambda row: (PRIORITY_RANK.get(row["priority"], 9), row["url"], row["check"]))[:30]
    approval_ids = "、".join(f"`{action['action_id']}`" for action in actions)
    lines = [
        f"# {site} 技术 SEO 健康巡检",
        "",
        f"- 运行时间：{manifest['generated_at']}",
        f"- 取证运行状态：{manifest['status']}（来源降级不等于网站故障；以数据源状态为准）",
        f"- 本轮试跑范围：{manifest['coverage']['crawled_urls']} 个页面；Sitemap 共发现 {manifest['coverage']['sitemap_urls_total']} 个 URL，本报告不代表全站完整审计。",
        f"- 异常检查：{len(abnormal)}；未知检查：{len(unknown)}；受影响 URL：{len(affected)}",
        f"- 已生成执行工单：{len(actions)} 个；网站改动：0 个。",
        "- 边界：公开只读；所有工单先在主题副本/预发布环境实施，发布线上需再次审批。",
        "",
        "## 下一步执行清单",
        "",
        "你现在需要做的不是逐条阅读异常，而是决定是否批准下面的工单进入主题副本。建议按 P1 → P2 顺序执行。",
        f"可直接回复：**批准以下工单仅在主题副本/预发布环境实施，不发布线上：{approval_ids or '无待批准工单'}。**",
        "",
        "| 工单 | 优先级 | 负责人 | 要做什么 | 完成标准 | 当前状态 |",
        "|---|---|---|---|---|---|",
    ]
    if not actions:
        lines.append("| - | - | - | 本次有证据的检查未发现需要实施的异常 | - | - |")
    for action in actions:
        lines.append(
            f"| `{action['action_id']}` | {action['priority']} | {action['owner']} | "
            f"{action['action'].replace('|', '/')} | {action['acceptance'].replace('|', '/')} | {action['status']} |"
        )
    for action in actions:
        lines.extend([
            "",
            f"### {action['action_id']} · {action['priority']} · {action['action']}",
            "",
            f"- 负责人：{action['owner']}",
            f"- 改动范围：{action.get('affected_urls', action['scope'])}",
            f"- 为什么做：{action['evidence']}",
            f"- 执行步骤：{action['steps']}",
            f"- 验收标准：{action['acceptance']}",
            f"- 复测方法：{action['verification']}",
            f"- 需要审批：{action['approval_action']}",
        ])
    lines.extend([
        "",
        "## 先不要做的事",
        "",
        "- 不要因为审计客户端收到 HTTP 429 就调整站点、防火墙或 CDN；浏览器 DOM 已成功获取，429 只代表该客户端证据未知。",
        "- 不要把缺失的 CrUX INP、TTFB 或 Lighthouse INP 当作性能故障；它们是本次样本未提供的数据，不生成修复工单。",
        "- 不要直接发布线上主题；先在主题副本完成工单、三次复测和功能回归，再单独审批发布。",
    ])
    if pagespeed_rows:
        lines.extend([
            "",
            "## PageSpeed / Lighthouse 样本",
            "",
            "真实用户数据（CrUX）与实验室数据（Lighthouse）不可混为一个值。分数已转换为 0–100 展示。",
            "",
            "| URL | 设备 | 来源 | Performance | SEO | Lab LCP | Lab TBT | Lab CLS | Field LCP | Field INP | Field CLS |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in pagespeed_rows:
            lines.append(
                f"| {row['url']} | {row['strategy']} | {row.get('provider', '')} | "
                f"{format_metric(row.get('performance_score'), 100)} | {format_metric(row.get('seo_score'), 100)} | "
                f"{format_metric(row.get('lab_lcp_ms'), suffix='ms')} | {format_metric(row.get('lab_tbt_ms'), suffix='ms')} | "
                f"{format_metric(row.get('lab_cls'), digits=3)} | {format_metric(row.get('field_lcp_ms'), suffix='ms')} | "
                f"{format_metric(row.get('field_inp_ms'), suffix='ms')} | {format_metric(row.get('field_cls'))} |"
            )
    lines.extend(["", "## 数据源状态", "", "| 数据源 | 状态 | 证据 |", "|---|---|---|"])
    for name, source in manifest["sources"].items():
        lines.append(f"| {name} | {source['status']} | {str(source.get('evidence', '')).replace('|', '/')} |")
    lines.extend(["", "## 原始异常明细", "", "以下明细用于审计追溯；执行时以合并后的工单为准。", "", "| 优先级 | 检查 | URL | 证据 | 建议 |", "|---|---|---|---|---|"])
    if not top:
        lines.append("| - | - | - | 本次有证据的检查未发现异常 | - |")
    for row in top:
        lines.append(f"| {row['priority']} | {row['check']} | {row['url']} | {row['evidence'].replace('|', '/')} | {row['recommendation'].replace('|', '/')} |")
    if unknown:
        lines.extend(["", "## 证据缺口（不是修复工单）", "", "未知不能视为正常，也不能直接推导为网站故障：", ""])
        for row in unknown[:15]:
            lines.append(f"- `{row['check']}` — {row['url']} — {row['evidence']}")
    lines.extend(["", "## 人工审批边界", "", "Canonical、noindex、robots、301、Sitemap、Schema 与 CMS 写入均未执行；主题副本实施和线上发布是两个独立审批点。", ""])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--strategy")
    parser.add_argument("--max-urls", type=int, default=100)
    parser.add_argument("--max-sitemaps", type=int, default=50)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--html-provider", choices=["auto", "http", "chrome", "import"], default="auto")
    parser.add_argument("--html-import", help="Browser HTML evidence manifest")
    parser.add_argument("--chrome-render-max", type=int, default=1)
    parser.add_argument("--chrome-render-timeout", type=float, default=45.0)
    parser.add_argument("--chrome-render-wait-ms", type=int, default=8000)
    parser.add_argument("--pagespeed-sample", type=int, default=0)
    parser.add_argument("--pagespeed-strategy", choices=["mobile", "desktop"], default="mobile")
    parser.add_argument("--pagespeed-provider", choices=["auto", "api", "lighthouse", "import"], default="auto")
    parser.add_argument("--pagespeed-api-key-env", default="PAGESPEED_API_KEY")
    parser.add_argument("--pagespeed-import", help="Compact browser evidence, PSI API JSON, or Lighthouse JSON")
    parser.add_argument("--lighthouse-bin", help="Path to an already-installed Lighthouse CLI")
    parser.add_argument("--chrome-path", help="Path to Chrome for rendered HTML and local Lighthouse")
    parser.add_argument("--screaming-frog-csv")
    args = parser.parse_args()

    site = normalize_url(args.site)
    if not site:
        parser.error("--site must be an absolute http(s) URL")
    if args.max_urls < 1 or args.max_urls > 5000:
        parser.error("--max-urls must be between 1 and 5000")
    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    html_import_path = Path(args.html_import).expanduser().resolve() if args.html_import else None
    if html_import_path and not html_import_path.exists():
        parser.error(f"--html-import was not found: {html_import_path}")
    if args.html_provider == "import" and not html_import_path:
        parser.error("--html-provider import requires --html-import")
    if args.chrome_render_max < 0 or args.chrome_render_max > 100:
        parser.error("--chrome-render-max must be between 0 and 100")
    if args.chrome_render_timeout < 10 or args.chrome_render_timeout > 120:
        parser.error("--chrome-render-timeout must be between 10 and 120 seconds")
    if args.chrome_render_wait_ms < 0 or args.chrome_render_wait_ms > 60000:
        parser.error("--chrome-render-wait-ms must be between 0 and 60000")
    pagespeed_import_path = Path(args.pagespeed_import).expanduser().resolve() if args.pagespeed_import else None
    if pagespeed_import_path and not pagespeed_import_path.exists():
        parser.error(f"--pagespeed-import was not found: {pagespeed_import_path}")
    if args.pagespeed_provider == "import" and not pagespeed_import_path:
        parser.error("--pagespeed-provider import requires --pagespeed-import")
    try:
        imported_html_rows = load_html_import(html_import_path) if html_import_path else []
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(f"Invalid --html-import: {exc}")
    chrome_path = detect_chrome_path(args.chrome_path)
    started = utc_now()
    observed_at = iso_time(started)
    run_id = started.strftime("%Y%m%dT%H%M%SZ")

    robots_url = normalize_url("/robots.txt", site)
    if args.retries < 0 or args.retries > 5:
        parser.error("--retries must be between 0 and 5")
    robots_result = fetch(robots_url, args.timeout, args.retries)
    robots_text = decode_body(robots_result) if robots_result["status_code"] == 200 else ""
    robot_parser = urllib.robotparser.RobotFileParser()
    robot_parser.set_url(robots_url)
    robot_parser.parse(robots_text.splitlines())

    sitemap = discover_sitemaps(site, robots_text, args.timeout, args.max_sitemaps, args.retries)
    candidates = sitemap["urls"] or [site]
    strategy = json.loads(Path(args.strategy).read_text()) if args.strategy else {}
    if strategy and normalize_url(strategy["site"]) != site:
        parser.error("Strategy site mismatch")
    targets = strategy.get("pages", {})
    selected = strategic_sample(site, candidates, args.max_urls, targets)
    sitemap_set = set(sitemap["urls"])

    pages = []
    html_rows: list[dict] = []
    chrome_render_attempts = 0
    html_artifact_dir = output_dir / "rendered_html"
    if html_import_path:
        html_artifact_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(html_import_path, html_artifact_dir / f"imported-evidence{html_import_path.suffix or '.json'}")
    findings: list[dict] = []
    for index, url in enumerate(selected):
        if robots_text and not robot_parser.can_fetch(USER_AGENT, url):
            findings.append(finding("robots_access", url, "abnormal" if url in sitemap_set else "normal", "P0" if url in sitemap_set else "", "access", f"robots.txt disallows {USER_AGENT}; in_sitemap={url in sitemap_set}", "Allow intended indexable URLs or remove blocked URLs from the sitemap after approval.", "robots", observed_at))
            continue
        findings.append(finding("robots_access", url, "normal", "", "access", "Allowed by robots.txt or no matching disallow rule.", "", "robots", observed_at))
        response = fetch(url, args.timeout, args.retries)
        direct_parsed = None
        content_type = response.get("headers", {}).get("content-type", "").lower()
        if response["status_code"] == 200 and ("html" in content_type or response["body"].lstrip().startswith(b"<")):
            direct_parsed = parse_html_bytes(response["body"], response["final_url"] or url)

        imported_html = choose_html_import(imported_html_rows, url)
        if args.html_provider == "http":
            html_sample = blank_html_sample(url, "direct_http")
            html_sample.update({"final_url": response["final_url"] or url, "source_observed_at": observed_at, "body": response["body"] if direct_parsed else b""})
            if not direct_parsed:
                html_sample["error"] = f"Direct HTTP HTML unavailable; status={response['status_code'] or 'error'}"
        elif args.html_provider == "import":
            html_sample = imported_html or blank_html_sample(url, "browser_html_import")
            if not imported_html:
                html_sample["error"] = "No matching URL was found in --html-import."
        elif args.html_provider == "chrome":
            if chrome_render_attempts < args.chrome_render_max:
                chrome_render_attempts += 1
                digest = hashlib.sha1(url.encode()).hexdigest()[:12]
                html_sample = run_chrome_html(url, chrome_path, args.chrome_render_timeout, args.chrome_render_wait_ms, html_artifact_dir / f"{digest}-local-chrome-render.html")
            else:
                html_sample = blank_html_sample(url, "local_chrome_render")
                html_sample["error"] = f"Chrome render limit reached ({args.chrome_render_max})."
        elif direct_parsed:
            html_sample = blank_html_sample(url, "direct_http")
            html_sample.update({"final_url": response["final_url"] or url, "source_observed_at": observed_at, "body": response["body"]})
        elif imported_html:
            html_sample = imported_html
        elif chrome_render_attempts < args.chrome_render_max:
            chrome_render_attempts += 1
            digest = hashlib.sha1(url.encode()).hexdigest()[:12]
            html_sample = run_chrome_html(url, chrome_path, args.chrome_render_timeout, args.chrome_render_wait_ms, html_artifact_dir / f"{digest}-local-chrome-render.html")
        else:
            html_sample = blank_html_sample(url, "html_unavailable")
            html_sample["error"] = f"Direct HTTP HTML unavailable and Chrome render limit reached ({args.chrome_render_max})."

        html_sample = persist_html_sample(html_sample, html_artifact_dir)
        parsed = parse_html_bytes(html_sample.get("body", b""), html_sample.get("final_url") or url)
        if html_sample.get("body") and not parsed and not html_sample.get("error"):
            html_sample["error"] = "HTML parser did not return a document."
        page = {
            "requested_url": url,
            "response": response,
            "parsed": parsed,
            "html_provider": html_sample.get("provider", "html_unavailable"),
            "html_bytes": len(html_sample.get("body", b"")),
            "html_error": html_sample.get("error", ""),
            "effective_final_url": html_sample.get("final_url") or response["final_url"] or url,
        }
        pages.append(page)
        html_rows.append(html_sample_row(html_sample, parsed, response["status_code"]))
        findings.extend(evaluate_page(page, url in sitemap_set, observed_at))
        if args.delay and index + 1 < len(selected):
            time.sleep(args.delay)

    parsed_pages = [page for page in pages if page.get("parsed")]
    platform_counts = Counter(page["parsed"].get("platform", "generic") for page in parsed_pages)
    site_platform = platform_counts.most_common(1)[0][0] if platform_counts else "generic"
    audited = {page["requested_url"] for page in parsed_pages if page["requested_url"] == page["effective_final_url"]}
    strategic = {u for u, v in targets.items() if v["tier"] in ("S", "A")}
    revenue = sum(v["revenue"] or 0 for v in targets.values())
    covered = sum(targets[u]["revenue"] or 0 for u in audited & targets.keys())
    incoming = Counter()
    crawled_urls = {page.get("effective_final_url") or page["response"]["final_url"] for page in parsed_pages}
    for page in parsed_pages:
        for link in page["parsed"]["links"]:
            if link in crawled_urls:
                incoming[link] += 1
    full_sitemap_coverage = bool(sitemap["urls"]) and sitemap["complete"] and sitemap_set.issubset(crawled_urls)
    for page in parsed_pages:
        url = page.get("effective_final_url") or page["response"]["final_url"]
        if url == normalize_url(site):
            status, evidence = "not_applicable", "Homepage."
        elif not full_sitemap_coverage:
            status, evidence = "unknown", f"Partial crawl; observed inlinks={incoming[url]}."
        elif incoming[url] == 0:
            status, evidence = "abnormal", "No inlink found in the complete bounded sitemap crawl."
        else:
            status, evidence = "normal", f"Observed inlinks={incoming[url]}."
        findings.append(finding("internal_discoverability", url, status, "P1", "internal_links", evidence, "Add a crawlable internal link from a relevant indexable page.", "html+sitemap", observed_at))

    pagespeed_rows: list[dict] = []
    if args.pagespeed_sample > 0:
        key = os.environ.get(args.pagespeed_api_key_env, "")
        try:
            imported_rows = load_pagespeed_import(pagespeed_import_path) if pagespeed_import_path else []
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            parser.error(f"Invalid --pagespeed-import: {exc}")
        raw_dir = output_dir / "pagespeed_raw"
        if pagespeed_import_path:
            raw_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pagespeed_import_path, raw_dir / f"imported-evidence{pagespeed_import_path.suffix or '.json'}")
        lighthouse_bin = str(Path(args.lighthouse_bin).expanduser().resolve()) if args.lighthouse_bin else (shutil.which("lighthouse") or "")
        pagespeed_targets = list(dict.fromkeys([normalize_url(site), *selected]))[: args.pagespeed_sample]
        for target_url in pagespeed_targets:
            imported = choose_import_sample(imported_rows, target_url, args.pagespeed_strategy)
            raw_stem = f"{args.pagespeed_strategy}-{hashlib.sha1(target_url.encode()).hexdigest()[:12]}"
            if args.pagespeed_provider == "import":
                sample = imported or blank_pagespeed_sample(target_url, args.pagespeed_strategy, "pagespeed_import")
                if not imported:
                    sample["error"] = "No matching URL and strategy were found in --pagespeed-import."
            elif args.pagespeed_provider == "api":
                sample = run_pagespeed_api(target_url, args.pagespeed_strategy, max(args.timeout, 60), key, args.retries, raw_dir / f"{raw_stem}-api.json")
            elif args.pagespeed_provider == "lighthouse":
                sample = run_local_lighthouse(target_url, args.pagespeed_strategy, lighthouse_bin, chrome_path, args.timeout, raw_dir / f"{raw_stem}-lighthouse.json")
            elif imported:
                sample = imported
            elif key:
                sample = run_pagespeed_api(target_url, args.pagespeed_strategy, max(args.timeout, 60), key, args.retries, raw_dir / f"{raw_stem}-api.json")
                if sample.get("error") and lighthouse_bin:
                    fallback_reason = sample["error"]
                    sample = run_local_lighthouse(target_url, args.pagespeed_strategy, lighthouse_bin, chrome_path, args.timeout, raw_dir / f"{raw_stem}-lighthouse.json")
                    sample["fallback_reason"] = fallback_reason
            elif lighthouse_bin:
                sample = run_local_lighthouse(target_url, args.pagespeed_strategy, lighthouse_bin, chrome_path, args.timeout, raw_dir / f"{raw_stem}-lighthouse.json")
                if sample.get("error"):
                    fallback_reason = sample["error"]
                    sample = run_pagespeed_api(target_url, args.pagespeed_strategy, max(args.timeout, 60), key, args.retries, raw_dir / f"{raw_stem}-api.json")
                    sample["fallback_reason"] = fallback_reason
            else:
                sample = run_pagespeed_api(target_url, args.pagespeed_strategy, max(args.timeout, 60), key, args.retries, raw_dir / f"{raw_stem}-api.json")
            pagespeed_rows.append(sample)
            findings.extend(pagespeed_findings(sample, observed_at))
    else:
        findings.append(finding("pagespeed", site, "not_applicable", "", "performance", "PageSpeed sampling was not requested.", "", "pagespeed", observed_at))

    if args.screaming_frog_csv:
        sf_path = Path(args.screaming_frog_csv).expanduser().resolve()
        if sf_path.exists():
            findings.extend(import_screaming_frog(sf_path, observed_at))
        else:
            findings.append(finding("screaming_frog_import", site, "unknown", "", "source", f"File not found: {sf_path}", "", "screaming_frog_csv", observed_at))

    findings.sort(key=lambda row: (PRIORITY_RANK.get(row["priority"], 9), row["status"] != "abnormal", row["url"], row["check"]))
    affected_map: dict[str, dict] = {}
    for row in findings:
        if row["status"] not in {"abnormal", "unknown"}:
            continue
        current = affected_map.setdefault(row["url"], {"url": row["url"], "highest_priority": row["priority"], "abnormal_checks": [], "unknown_checks": [], "evidence": []})
        if PRIORITY_RANK.get(row["priority"], 9) < PRIORITY_RANK.get(current["highest_priority"], 9):
            current["highest_priority"] = row["priority"]
        current[f"{row['status']}_checks"].append(row["check"])
        current["evidence"].append(row["evidence"])
    affected = []
    for item in affected_map.values():
        affected.append({
            "url": item["url"],
            "highest_priority": item["highest_priority"],
            "abnormal_checks": "; ".join(sorted(set(item["abnormal_checks"]))),
            "unknown_checks": "; ".join(sorted(set(item["unknown_checks"]))),
            "evidence": " | ".join(item["evidence"][:5]),
        })
    affected.sort(key=lambda row: (PRIORITY_RANK.get(row["highest_priority"], 9), row["url"]))
    actions = group_template_actions(build_action_plan(findings, pagespeed_rows, site_platform))

    successful_pages = sum(1 for page in pages if page["response"]["status_code"] == 200)
    html_unknown_only = bool(pages) and all(page["response"]["status_code"] in {0, 429, 503} for page in pages)
    hard_http_failures = any(page["response"]["status_code"] not in {0, 200, 429, 503} for page in pages)
    html_provider_counts = Counter(row.get("provider", "unknown") for row in html_rows)
    browser_html_pages = sum(row.get("provider") not in {"direct_http", "html_unavailable"} and not row.get("error") for row in html_rows)
    pagespeed_errors = sum(1 for row in pagespeed_rows if row.get("error"))
    pagespeed_providers = sorted({str(row.get("provider", "unknown")) for row in pagespeed_rows})
    degraded = bool(sitemap["errors"] or (args.pagespeed_sample and pagespeed_errors) or successful_pages < len(selected) or len(parsed_pages) < len(selected))
    usable_evidence = bool(parsed_pages or successful_pages or sitemap["urls"] or robots_result["status_code"] in {200, 404} or (pagespeed_rows and not pagespeed_errors))
    overall = "failed" if not usable_evidence else ("degraded" if degraded else "complete")
    source_status = {
        "robots": {
            "status": "normal" if robots_result["status_code"] in {200, 404} else "unknown",
            "evidence": f"HTTP {robots_result['status_code'] or 'error'}; {len(robots_text.splitlines())} lines",
        },
        "sitemap": {
            "status": "normal" if sitemap["urls"] and sitemap["complete"] else ("abnormal" if not sitemap["urls"] else "unknown"),
            "evidence": f"{len(sitemap['urls'])} URLs; {sitemap['sitemaps_fetched']} sitemap files; errors={len(sitemap['errors'])}",
        },
        "direct_http": {
            "status": "normal" if successful_pages == len(selected) else ("abnormal" if hard_http_failures else "unknown"),
            "evidence": f"HTTP 200 for {successful_pages}/{len(selected)} selected URLs; rate-limit/transport-only={html_unknown_only}",
        },
        "html": {
            "status": "normal" if parsed_pages and len(parsed_pages) == len(selected) else "unknown",
            "evidence": f"parsed={len(parsed_pages)}/{len(selected)}; providers={dict(sorted(html_provider_counts.items()))}; browser-rendered={browser_html_pages}",
        },
        "pagespeed": {
            "status": "not_applicable" if not args.pagespeed_sample else ("normal" if pagespeed_rows and not pagespeed_errors else "unknown"),
            "evidence": f"requested={args.pagespeed_sample}; attempted={len(pagespeed_rows)}; returned={len(pagespeed_rows) - pagespeed_errors}; errors={pagespeed_errors}; strategy={args.pagespeed_strategy}; providers={','.join(pagespeed_providers) or 'none'}",
        },
        "screaming_frog": {
            "status": "not_applicable" if not args.screaming_frog_csv else ("normal" if Path(args.screaming_frog_csv).expanduser().exists() else "unknown"),
            "evidence": "not provided" if not args.screaming_frog_csv else str(Path(args.screaming_frog_csv).expanduser().resolve()),
        },
    }

    output_paths = {
        "technical_findings": str(output_dir / "technical_findings.csv"),
        "affected_urls": str(output_dir / "affected_urls.csv"),
        "technical_action_plan": str(output_dir / "technical_action_plan.csv"),
        "pagespeed_samples": str(output_dir / "pagespeed_samples.csv"),
        "pagespeed_raw": str(output_dir / "pagespeed_raw"),
        "html_samples": str(output_dir / "html_samples.csv"),
        "rendered_html": str(output_dir / "rendered_html"),
        "report": str(output_dir / "technical_health_report.md"),
        "manifest": str(output_dir / "technical_run_manifest.json"),
    }
    manifest = {
        "schema_version": "1.0",
        "run_id": run_id,
        "generated_at": iso_time(utc_now()),
        "site": site,
        "site_platform": site_platform,
        "mode": "public-readonly",
        "status": overall,
        "request": {
            "max_urls": args.max_urls,
            "max_sitemaps": args.max_sitemaps,
            "timeout_seconds": args.timeout,
            "delay_seconds": args.delay,
            "retries": args.retries,
            "html_provider": args.html_provider,
            "html_import": str(html_import_path) if html_import_path else "",
            "chrome_render_max": args.chrome_render_max,
            "chrome_render_timeout_seconds": args.chrome_render_timeout,
            "chrome_render_wait_ms": args.chrome_render_wait_ms,
            "chrome_available": bool(chrome_path),
            "pagespeed_sample": args.pagespeed_sample,
            "pagespeed_strategy": args.pagespeed_strategy,
            "pagespeed_provider": args.pagespeed_provider,
            "pagespeed_import": str(pagespeed_import_path) if pagespeed_import_path else "",
            "lighthouse_bin": str(args.lighthouse_bin or ""),
            "screaming_frog_csv": str(Path(args.screaming_frog_csv).expanduser().resolve()) if args.screaming_frog_csv else "",
        },
        "sources": source_status,
        "coverage": {
            "strategic_total": len(strategic), "strategic_audited": len(strategic & audited),
            "strategic_missing": sorted(strategic - audited),
            "eligible_revenue": round(revenue, 2), "covered_revenue": round(covered, 2),
            "revenue_coverage": round(covered / revenue, 5) if revenue else None,
            "sitemap_urls_total": len(sitemap["urls"]),
            "sitemap_complete": sitemap["complete"],
            "selected_urls": len(selected),
            "crawled_urls": len(pages),
            "http_200_urls": successful_pages,
            "parsed_html_urls": len(parsed_pages),
            "browser_rendered_html_urls": browser_html_pages,
            "html_provider_counts": dict(sorted(html_provider_counts.items())),
            "full_sitemap_coverage": full_sitemap_coverage,
        },
        "counts": {
            "findings": len(findings),
            "abnormal": sum(row["status"] == "abnormal" for row in findings),
            "unknown": sum(row["status"] == "unknown" for row in findings),
            "affected_urls": len(affected),
            "action_items": len(actions),
        },
        "sitemap_errors": sitemap["errors"][:20],
        "outputs": output_paths,
    }

    write_csv(Path(output_paths["technical_findings"]), findings, ["finding_id", "status", "priority", "category", "check", "url", "evidence", "recommendation", "source", "observed_at"])
    write_csv(Path(output_paths["affected_urls"]), affected, ["url", "highest_priority", "abnormal_checks", "unknown_checks", "evidence"])
    write_csv(Path(output_paths["technical_action_plan"]), actions, [
        "action_id", "priority", "status", "action_type", "owner", "scope", "action", "evidence", "steps",
        "acceptance", "verification", "approval_required", "approval_action", "affected_count", "affected_urls",
    ])
    write_csv(Path(output_paths["html_samples"]), html_rows, [
        "url", "final_url", "direct_http_status", "provider", "source_observed_at", "html_bytes", "title",
        "title_length", "meta_description_length", "h1_elements", "h1_non_empty", "canonical", "jsonld_count",
        "internal_link_count", "image_count", "html_artifact", "screenshot_artifact", "error",
    ])
    write_csv(Path(output_paths["pagespeed_samples"]), pagespeed_rows, [
        "url", "strategy", "provider", "report_url", "source_observed_at", "lighthouse_version", "chrome_version",
        "performance_score", "seo_score", "lab_fcp_ms", "lab_lcp_ms", "lab_inp_ms", "lab_tbt_ms", "lab_cls",
        "lab_speed_index_ms", "field_fcp_ms", "field_lcp_ms", "field_inp_ms", "field_cls", "field_ttfb_ms",
        "field_category", "render_blocking_savings_ms", "cache_savings_kib", "legacy_js_savings_kib",
        "unused_js_kib", "unused_css_kib", "network_payload_kib", "js_execution_ms", "main_thread_ms",
        "long_tasks_count", "fallback_reason", "error",
    ])
    Path(output_paths["report"]).write_text(build_report(site, manifest, findings, affected, pagespeed_rows, actions), encoding="utf-8")
    Path(output_paths["manifest"]).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": overall, "run_id": run_id, "crawled": len(pages), "abnormal": manifest["counts"]["abnormal"], "unknown": manifest["counts"]["unknown"], "output_dir": str(output_dir)}, ensure_ascii=False))
    return 2 if overall == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
