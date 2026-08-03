# SEO operations contract

## Required module artifacts

Analytics workspace:

- `data/raw/gsc_90d.csv`
- `data/raw/ga4_organic_landing_pages_90d.csv`
- `data/processed/seo_merged_pages_90d.csv`
- `data/processed/gsc_keywords_90d.csv`
- `reports/seo_opportunities.csv`

Technical module:

- `technical_run_manifest.json`
- `technical_findings.csv`

Content module:

- `content_run_manifest.json`
- `content_backlog.csv`
- `seo_experiment_ledger.csv`

## Freshness

Use actual maximum `date` values for GSC and GA4, not file modification time. The default gates are four days for GSC, three days for GA4, and eight days for generated technical/content modules. Change them only with an explicit reason.

Statuses are `normal`, `abnormal`, `unknown`, and `not_applicable`. Overall run status is `complete`, `degraded`, or `failed`. Unknown is not normal.

## Action queue

Required columns:

`task_id,priority,impact_score,task_type,status,approval_required,owner,due_date,url,source,evidence,recommended_action,acceptance_metric,source_run_id`

The generator emits `status=proposed`. Recommended owners are functional roles, not assumed people. P0 is due in one day, P1 in seven days, P2 in fourteen days, and P3 in twenty-eight days.

## Human approval

Approval is mandatory for content publication, CMS writes, new/delete/merge pages, 301, canonical, noindex, robots, sitemap, schema, email sending, paid links, disavow, prices, inventory, promotions, and site configuration.
