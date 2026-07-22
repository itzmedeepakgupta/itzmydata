"""
SEO Crawler Engine
------------------
Given a single root URL, crawls all internal pages of a website and
detects on-page + technical SEO issues per page.

Design notes:
- Respects robots.txt (does not attempt to bypass blocking mechanisms).
- Uses requests + BeautifulSoup for standard HTML pages (fast).
- Falls back to Playwright (headless Chromium) for pages that look
  JS-rendered (empty body / SPA shells) so client-side rendered sites
  are still analyzable.
- If a page is blocked (403 / Cloudflare challenge / robots disallow),
  it is reported as an issue ("blocked / inaccessible") instead of the
  crawler attempting to circumvent the protection.
"""

import re
import time
import queue
import threading
import urllib.robotparser as robotparser
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse, urldefrag

import requests
from bs4 import BeautifulSoup

USER_AGENT = "SEOAuditBot/1.0 (+https://example.com/bot-info)"
REQUEST_TIMEOUT = 15
MAX_PAGES_DEFAULT = 200
CRAWL_DELAY_DEFAULT = 0.3  # politeness delay between requests (seconds)

TITLE_MIN, TITLE_MAX = 30, 60
META_DESC_MIN, META_DESC_MAX = 70, 160


@dataclass
class PageResult:
    url: str
    status_code: int = 0
    fetch_error: str = ""
    render_mode: str = "static"  # static | js-rendered | blocked
    title: str = ""
    meta_description: str = ""
    h1_count: int = 0
    h1_texts: list = field(default_factory=list)
    word_count: int = 0
    canonical: str = ""
    is_indexable: bool = True
    robots_meta: str = ""
    images_missing_alt: int = 0
    internal_links: int = 0
    external_links: int = 0
    broken_links: list = field(default_factory=list)
    redirect_chain: list = field(default_factory=list)
    load_time_ms: int = 0
    has_schema: bool = False
    is_https: bool = True
    mobile_viewport: bool = True
    issues: list = field(default_factory=list)

    def add_issue(self, category, severity, message):
        self.issues.append({
            "category": category,
            "severity": severity,   # critical | warning | info
            "message": message,
        })


class SEOCrawler:
    def __init__(self, start_url, max_pages=MAX_PAGES_DEFAULT,
                 crawl_delay=CRAWL_DELAY_DEFAULT, progress_cb=None):
        self.start_url = start_url.rstrip("/")
        parsed = urlparse(self.start_url)
        self.domain = parsed.netloc
        self.scheme = parsed.scheme or "https"
        self.max_pages = max_pages
        self.crawl_delay = crawl_delay
        self.progress_cb = progress_cb  # callback(done, total_queued, current_url)

        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

        self.visited = set()
        self.to_visit = queue.Queue()
        self.to_visit.put(self.start_url)
        self.results = []
        self.robots = self._load_robots()
        self._link_cache = {}  # url -> status_code, for broken link checks

    # ---------- robots.txt ----------
    def _load_robots(self):
        rp = robotparser.RobotFileParser()
        robots_url = f"{self.scheme}://{self.domain}/robots.txt"
        try:
            r = self.session.get(robots_url, timeout=REQUEST_TIMEOUT)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            else:
                rp.parse([])  # no robots.txt -> allow all
        except requests.RequestException:
            rp.parse([])
        return rp

    def _allowed(self, url):
        try:
            return self.robots.can_fetch(USER_AGENT, url)
        except Exception:
            return True

    # ---------- helpers ----------
    def _is_internal(self, url):
        return urlparse(url).netloc in ("", self.domain)

    def _normalize(self, base, link):
        if not link:
            return None
        link = link.strip()
        if link.startswith(("mailto:", "tel:", "javascript:", "#")):
            return None
        joined = urljoin(base, link)
        joined, _ = urldefrag(joined)
        return joined

    def _check_link_status(self, url):
        """HEAD (fallback GET) request to check if a link is broken. Cached."""
        if url in self._link_cache:
            return self._link_cache[url]
        try:
            r = self.session.head(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            if r.status_code >= 400:
                r = self.session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            code = r.status_code
        except requests.RequestException:
            code = 0  # unreachable
        self._link_cache[url] = code
        return code

    def _looks_js_rendered(self, soup, html_text):
        body = soup.find("body")
        text_len = len(soup.get_text(strip=True)) if soup else 0
        has_root_div = bool(soup.find(id=re.compile(r"^(root|app|__next)$"))) if soup else False
        return text_len < 200 and has_root_div

    def _render_with_playwright(self, url):
        """Fallback rendering for JS-heavy pages. Imported lazily so the
        core crawler works even if Playwright isn't installed."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return None, "playwright-not-installed"
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page(user_agent=USER_AGENT)
                page.goto(url, timeout=REQUEST_TIMEOUT * 1000, wait_until="networkidle")
                html = page.content()
                browser.close()
                return html, None
        except Exception as e:
            return None, str(e)

    # ---------- page analysis ----------
    def _analyze_page(self, url):
        res = PageResult(url=url)

        if not self._allowed(url):
            res.render_mode = "blocked"
            res.fetch_error = "Disallowed by robots.txt"
            res.add_issue("technical", "warning", "Blocked by robots.txt (crawler respects this and does not bypass it)")
            return res

        start = time.time()
        try:
            r = self.session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            res.status_code = r.status_code
            res.load_time_ms = int((time.time() - start) * 1000)
            if r.history:
                res.redirect_chain = [h.url for h in r.history] + [r.url]
            html_text = r.text
        except requests.RequestException as e:
            res.fetch_error = str(e)
            res.status_code = 0
            res.add_issue("technical", "critical", f"Page could not be fetched: {e}")
            return res

        if res.status_code in (403, 429) or res.status_code >= 500:
            res.render_mode = "blocked"
            res.add_issue("technical", "critical",
                          f"Server returned {res.status_code} — likely blocked or rate-limited by the server/WAF. Manual review needed.")
            return res

        if res.status_code >= 400:
            res.add_issue("technical", "critical", f"Page returns {res.status_code}")
            return res

        soup = BeautifulSoup(html_text, "html.parser")

        # JS-rendered detection + optional re-render
        if self._looks_js_rendered(soup, html_text):
            rendered_html, err = self._render_with_playwright(url)
            if rendered_html:
                soup = BeautifulSoup(rendered_html, "html.parser")
                res.render_mode = "js-rendered"
            else:
                res.render_mode = "js-rendered (playwright unavailable, analyzed raw HTML only)"
                res.add_issue("technical", "warning",
                              "Page appears to require JavaScript to render content; install Playwright for full analysis.")

        res.is_https = url.startswith("https://")
        if not res.is_https:
            res.add_issue("technical", "critical", "Page is served over HTTP, not HTTPS")

        # Title
        title_tag = soup.find("title")
        res.title = title_tag.get_text(strip=True) if title_tag else ""
        if not res.title:
            res.add_issue("on-page", "critical", "Missing <title> tag")
        elif len(res.title) < TITLE_MIN:
            res.add_issue("on-page", "warning", f"Title too short ({len(res.title)} chars, recommended {TITLE_MIN}-{TITLE_MAX})")
        elif len(res.title) > TITLE_MAX:
            res.add_issue("on-page", "warning", f"Title too long ({len(res.title)} chars, recommended {TITLE_MIN}-{TITLE_MAX})")

        # Meta description
        meta_desc = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
        res.meta_description = meta_desc.get("content", "").strip() if meta_desc else ""
        if not res.meta_description:
            res.add_issue("on-page", "critical", "Missing meta description")
        elif len(res.meta_description) < META_DESC_MIN:
            res.add_issue("on-page", "warning", f"Meta description too short ({len(res.meta_description)} chars)")
        elif len(res.meta_description) > META_DESC_MAX:
            res.add_issue("on-page", "warning", f"Meta description too long ({len(res.meta_description)} chars)")

        # H1
        h1s = soup.find_all("h1")
        res.h1_count = len(h1s)
        res.h1_texts = [h.get_text(strip=True) for h in h1s]
        if res.h1_count == 0:
            res.add_issue("on-page", "critical", "Missing H1 tag")
        elif res.h1_count > 1:
            res.add_issue("on-page", "warning", f"Multiple H1 tags found ({res.h1_count})")

        # Word count
        res.word_count = len(soup.get_text(separator=" ", strip=True).split())
        if res.word_count < 200:
            res.add_issue("on-page", "info", f"Thin content — only {res.word_count} words")

        # Canonical
        canonical_tag = soup.find("link", attrs={"rel": "canonical"})
        res.canonical = canonical_tag.get("href", "").strip() if canonical_tag else ""
        if not res.canonical:
            res.add_issue("technical", "warning", "Missing canonical tag")

        # Robots meta / indexability
        robots_tag = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
        res.robots_meta = robots_tag.get("content", "").strip() if robots_tag else ""
        if "noindex" in res.robots_meta.lower():
            res.is_indexable = False
            res.add_issue("technical", "warning", "Page is set to noindex")

        # Images missing alt
        imgs = soup.find_all("img")
        res.images_missing_alt = sum(1 for i in imgs if not i.get("alt", "").strip())
        if res.images_missing_alt:
            res.add_issue("on-page", "warning", f"{res.images_missing_alt} image(s) missing alt text")

        # Mobile viewport
        viewport = soup.find("meta", attrs={"name": "viewport"})
        res.mobile_viewport = bool(viewport)
        if not res.mobile_viewport:
            res.add_issue("technical", "warning", "Missing responsive viewport meta tag")

        # Schema markup
        res.has_schema = bool(soup.find("script", attrs={"type": "application/ld+json"})) or bool(soup.find(attrs={"itemtype": True}))
        if not res.has_schema:
            res.add_issue("technical", "info", "No structured data (schema.org) detected")

        # Load time
        if res.load_time_ms > 3000:
            res.add_issue("technical", "warning", f"Slow server response: {res.load_time_ms}ms")

        # Links
        links = soup.find_all("a", href=True)
        internal, external = 0, 0
        for a in links:
            full = self._normalize(url, a["href"])
            if not full:
                continue
            if self._is_internal(full):
                internal += 1
                if full not in self.visited and self._is_internal(full):
                    self.to_visit.put(full)
            else:
                external += 1
        res.internal_links = internal
        res.external_links = external

        return res

    # ---------- crawl loop ----------
    def crawl(self):
        count = 0
        while not self.to_visit.empty() and count < self.max_pages:
            url = self.to_visit.get()
            if url in self.visited:
                continue
            self.visited.add(url)
            count += 1

            if self.progress_cb:
                self.progress_cb(count, self.max_pages, url)

            page_result = self._analyze_page(url)
            self.results.append(page_result)
            time.sleep(self.crawl_delay)

        return self.results


def crawl_site(url, max_pages=MAX_PAGES_DEFAULT, progress_cb=None):
    crawler = SEOCrawler(url, max_pages=max_pages, progress_cb=progress_cb)
    return crawler.crawl()
