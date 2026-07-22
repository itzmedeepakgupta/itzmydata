# SEO Crawler

Enter a single website URL → crawls internal pages → reports on-page and
technical SEO issues per page → export any subset to CSV.

## Setup

```bash
cd crawler
pip install -r ../requirements.txt
playwright install chromium   # only needed for JS-heavy / SPA sites
python app.py
```

Open http://localhost:5000, paste a URL, hit **Start Crawl**.

## What it checks (per page)

**On-page**
- Missing / too short / too long `<title>`
- Missing / too short / too long meta description
- Missing H1, or multiple H1s
- Thin content (word count)
- Images missing `alt` text

**Technical**
- HTTP status codes (4xx / 5xx)
- HTTP vs HTTPS
- Missing canonical tag
- `noindex` / robots meta issues
- Missing responsive viewport tag
- Missing structured data (schema.org)
- Slow server response time
- Redirect chains
- robots.txt disallow (reported as an issue, not bypassed)
- 403 / rate-limit / 5xx responses reported as "blocked — needs manual review"
  rather than the crawler attempting to circumvent server-side protection

## Handling JS-rendered / SPA sites

If a page's initial HTML looks like an empty SPA shell, the crawler
re-renders it with headless Chromium (Playwright) before analysis, so
React/Vue/Next.js sites are still audited properly. If Playwright isn't
installed, the crawler flags this and analyzes the raw HTML instead of
failing.

## A note on "third-party blockage"

This crawler will not attempt to defeat Cloudflare/WAF challenges, IP
bans, CAPTCHAs, or robots.txt disallow rules — that would be circumventing
a site's own security controls, which we don't build regardless of who's
asking. Instead, any such page is clearly reported as **blocked**, so you
know exactly which URLs need manual review or an allow-listing conversation
with the client's dev/infra team (e.g., allow-listing this crawler's IP or
user-agent on their WAF).

## CSV Export

From the results page you can export:
- All issues
- On-page issues only
- Technical issues only
- Critical-severity issues only

Or hit `/export/<job_id>?category=on-page&severity=critical` directly for
custom combinations.

## Roadmap / ideas for extension

- [ ] Sitemap.xml ingestion to discover pages the crawler wouldn't find via links
- [ ] Duplicate title/meta-description detection across the whole site
- [ ] Core Web Vitals via Lighthouse/CrUX API integration
- [ ] Broken internal/external link checker (module already stubbed: `_check_link_status`)
- [ ] Multi-site batch mode (CSV of URLs in, one report per site out)
- [ ] Scheduled re-crawls + historical diff ("what changed since last audit")
- [ ] PDF/branded client report export alongside CSV
