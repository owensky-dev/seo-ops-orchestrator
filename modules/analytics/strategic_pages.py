"""Rank public landing pages from the existing page-level analysis."""
import csv
import hashlib
import io
import json
import math
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit


def rank_pages(site, rows, profile):
    origin = urlsplit(site)
    def public(url):
        p = urlsplit(url)
        return (p.scheme, p.netloc) == (origin.scheme, origin.netloc) and not (
            p.query or p.fragment or p.path.strip('/').split('/')[0].lower() in
            {'orders','order','checkouts','checkout','account','cart','search','apps','policies','admin'})
    pinned = set()
    for path in profile.get('priority_urls', []):
        url = urljoin(site, path)
        pinned.add(url.rstrip('/') if urlsplit(url).path.strip('/') else url.rstrip('/') + '/')
    if not all(public(u) for u in pinned):
        raise ValueError('priority_urls must be public same-origin pages')
    pages = {}
    for row in rows:
        url = row['page_url']
        if not public(url):
            continue
        def metric(key):
            return max(0, float(row.get(key) or 0))
        rev, cart, checkout, imp, pos = map(metric, ('totalRevenue','add_to_cart','begin_checkout','impressions','position'))
        value = 1 if rev or url in pinned else .8 if checkout else .6 if cart else .35 if '/products/' in url or '/collections/' in url else .2
        opportunity = min(1, math.log1p(imp)/math.log(10001)) * (1 if 4 <= pos <= 20 else .6)
        tier = 'S' if value == 1 else 'A' if checkout or cart or opportunity >= .5 else 'B'
        pages[url] = dict(tier=tier, revenue=rev, cart=cart, checkout=checkout, impressions=imp,
                          value=value, opportunity=round(opportunity,4), pinned=url in pinned)
    for url in pinned:
        pages.setdefault(url, dict(tier='S', revenue=None, cart=None, checkout=None, impressions=None,
                                   value=1, opportunity=0, pinned=True))
    return dict(sorted(pages.items(), key=lambda pair: (
        {'S':0, 'A':1, 'B':2}[pair[1]['tier']], not pair[1]['pinned'],
        -(pair[1]['revenue'] or 0), -pair[1]['value'], -pair[1]['opportunity'], pair[0])))


if __name__ == '__main__':
    site, workspace, output = sys.argv[1:]
    root = Path(workspace)
    profile = root / 'seo_business.json'
    profile = json.loads(profile.read_text()) if profile.exists() else {}
    folder = root / 'data/processed'
    data = (folder / 'seo_merged_pages_90d.csv').read_bytes()
    manifest = folder / 'seo_analysis_manifest.json'
    info = json.loads(manifest.read_text()) if manifest.exists() else {}
    if info and (info['status'] != 'complete' or info['artifacts']['seo_merged_pages']['sha256'] != hashlib.sha256(data).hexdigest()):
        raise ValueError('Stale or invalid merged page data')
    pages = rank_pages(site, csv.DictReader(io.StringIO(data.decode('utf-8-sig'))), profile)
    Path(output).write_text(json.dumps(dict(site=site, profile=profile, window=info.get('expected_window'),
        pages=pages), ensure_ascii=False, indent=2))
