# Technical SEO data contract

## Status values

- `normal`: evidence was collected and passed the check.
- `abnormal`: evidence was collected and failed the check.
- `unknown`: the source was unavailable, incomplete, or insufficient.
- `not_applicable`: the check does not apply or was intentionally not requested.

Unknown must never be converted to normal.

## Priority

- `P0`: a verified issue can block access or indexing of an important discovered URL, or a sampled page is unavailable with a 5xx response.
- `P1`: a verified issue materially harms crawlability, indexability, canonicalization, or user-visible performance.
- `P2`: an on-page or discoverability improvement with lower immediate risk.
- `P3`: informational or maintenance improvement.
- blank: normal, unknown, or not applicable.

## `technical_findings.csv`

Required columns:

`finding_id,status,priority,category,check,url,evidence,recommendation,source,observed_at`

Keep evidence factual and compact. Do not put credentials, response bodies, or unbounded HTML in the file.

## `technical_action_plan.csv`

Required columns:

`action_id,priority,status,action_type,owner,scope,action,evidence,steps,acceptance,verification,approval_required,approval_action`

- `status`: use `pending_approval` for proposed site changes; do not imply implementation.
- Collapse findings that share one remediation path into one action. In particular, combine the Lighthouse performance score, FCP, LCP, TBT, CLS, and Speed Index failures for one sampled URL into a single performance work order.
- `owner` identifies the accountable role and optional supporting role.
- `steps` must be ordered and implementation-specific.
- `acceptance` must contain measurable completion conditions.
- `verification` must name the rerun or manual QA evidence required.
- `approval_required` is `true` for CMS, theme, code, redirect, robots, canonical, schema, sitemap, or production changes.
- Unknown source evidence is not an action item unless another source verifies a defect.

## `html_samples.csv`

Required columns:

`url,final_url,direct_http_status,provider,source_observed_at,html_bytes,title,title_length,meta_description_length,h1_elements,h1_non_empty,canonical,jsonld_count,internal_link_count,image_count,html_artifact,screenshot_artifact,error`

`direct_http_status` and `provider` are independent. A row may have direct status `429`, provider `chrome_extension_browser_dom`, and valid parsed fields. In that case direct access stays unknown while rendered HTML checks use the browser evidence.

### Compact browser HTML import

Store public rendered DOM in files no larger than 8 MB. Resolve relative paths from the manifest directory and include SHA-256 when possible. For browser bridges, capture at most 80,000 characters per chunk, require stable `outerHTML.length` before and after, join the chunks in order, and reject `[Truncated]` markers.

```json
{
  "schema_version": "1.0",
  "source": "chrome_extension_browser_dom",
  "observed_at": "2026-08-02T14:28:44Z",
  "samples": [
    {
      "url": "https://example.com/",
      "final_url": "https://example.com/",
      "html_path": "browser-html/homepage.html",
      "screenshot_path": "browser-html/homepage.jpeg",
      "sha256": "optional-lowercase-sha256"
    }
  ]
}
```

The auditor copies selected DOM/screenshots into `rendered_html/`. Missing paths, oversized DOM, and checksum mismatches are input errors, not unknown site results.

## `pagespeed_samples.csv`

Required columns:

`url,strategy,provider,report_url,source_observed_at,lighthouse_version,chrome_version,performance_score,seo_score,lab_fcp_ms,lab_lcp_ms,lab_inp_ms,lab_tbt_ms,lab_cls,lab_speed_index_ms,field_fcp_ms,field_lcp_ms,field_inp_ms,field_cls,field_ttfb_ms,field_category,render_blocking_savings_ms,cache_savings_kib,legacy_js_savings_kib,unused_js_kib,unused_css_kib,network_payload_kib,js_execution_ms,main_thread_ms,long_tasks_count,fallback_reason,error`

Scores are stored as fractions from `0` to `1`. Time metrics use milliseconds. Missing Lighthouse INP or sparse CrUX metrics stay blank/unknown.

The diagnostic fields are optional and should be populated only when visible in the imported or raw Lighthouse evidence. They prioritize the work order; they are not separate performance findings.

### Compact browser evidence import

Use this only after PageSpeed Web was observed in a real browser. Do not invent unavailable values.

```json
{
  "schema_version": "1.0",
  "source": "pagespeed_web_browser",
  "report_url": "https://pagespeed.web.dev/analysis/...",
  "observed_at": "2026-08-02T14:09:45Z",
  "fallback_reason": "PSI API quota unavailable; browser fallback used.",
  "samples": [
    {
      "url": "https://example.com/",
      "strategy": "mobile",
      "performance_score": 0.75,
      "seo_score": 0.92,
      "lab_fcp_ms": 2100,
      "lab_lcp_ms": 3200,
      "lab_inp_ms": null,
      "lab_tbt_ms": 250,
      "lab_cls": 0.02,
      "lab_speed_index_ms": 4100,
      "field_fcp_ms": 1400,
      "field_lcp_ms": 2200,
      "field_inp_ms": 180,
      "field_cls": 0.04,
      "field_ttfb_ms": 700,
      "field_category": "PASS",
      "unused_js_kib": 480,
      "main_thread_ms": 3200,
      "long_tasks_count": 12,
      "lighthouse_version": "13.4.1",
      "chrome_version": "HeadlessChromium 150"
    }
  ]
}
```

## Manifest

`technical_run_manifest.json` must contain:

- `schema_version`, `run_id`, `generated_at`, `site`, and `mode`;
- the requested limits and optional inputs;
- source-level `status`, `evidence`, and counts;
- sitemap and crawl coverage;
- output paths and finding counts;
- overall `status`: `complete`, `degraded`, or `failed`.

## Heuristics

Title/meta length warnings are editorial heuristics, not Google limits. Sitemap presence does not guarantee indexing. Structured-data presence does not guarantee rich results.

Core Web Vitals thresholds use the current good/needs-improvement boundaries encoded in the script: LCP 2.5/4.0 seconds, INP 200/500 milliseconds, and CLS 0.1/0.25. Preserve the `lab` versus `field` label in evidence.

Supporting Lighthouse lab heuristics are FCP 1.8/3.0 seconds, TBT 200/600 milliseconds, and Speed Index 3.4/5.8 seconds. Performance findings are P1 at most; lab evidence alone is never an indexing/access P0.
