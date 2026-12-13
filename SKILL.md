---
name: seo-ops-orchestrator
description: Run a self-contained, read-only independent-site SEO workflow with embedded GSC/GA4 analytics, technical health, PageSpeed, HTML fallback, content opportunity, and operations queue modules. Use when Codex needs one beginner-friendly Skill to prepare or reuse an analytics workspace, run the modules in order, merge findings into 1-5 prioritized actions, track human approval, or produce daily exceptions, weekly actions, monthly review, and a machine-readable SEO operations status without requiring three additional Skill installations.
---

# SEO Ops Orchestrator

Use this skill as the control plane. Keep external changes disabled; orchestration authorizes data collection and proposal generation only.

## 小白模式：只安装、只调用这一个 Skill

本 Skill 已内置数据分析、技术审计和内容机会三个模块。不要要求用户再安装另外三个 Skill。

推荐用户直接说：

> 使用 `$seo-ops-orchestrator` 帮我对 `https://example.com` 跑一次只读 SEO 工作流。先检查依赖和 GSC/GA4 工作区；缺少普通配置就告诉我，密钥只让我在本地文件填写。准备好后依次运行数据、技术和内容模块，最后只给我 1—5 个优先动作，不要修改网站。

收到这种请求后：

1. 检查本 Skill 的 `modules/analytics`、`modules/technical` 和 `modules/content` 是否完整；不要把外部同名 Skill 当成依赖。
2. 优先复用已有 GSC/GA4 工作区。没有工作区时，用 `scripts/scaffold_analytics.py` 在用户指定目录创建；仅询问缺少的站点 URL、GSC property、GA4 property ID 和本地凭证文件路径。
3. 不要求用户在对话中粘贴密钥。让用户在本地 `.env` 填写配置，完成后再验证。
4. 默认以当天日期创建输出目录，运行数据、技术、内容和总控模块。
5. 最终先报告数据覆盖和阻断项，再给出最多 5 个动作。保留详细 CSV、Markdown 和 manifest 路径供追溯。
6. 任何 CMS 写入、页面发布、重定向、像素或广告修改都停在 `proposed`，等待单独批准。

已经完成首次配置的用户，下次只需要再次调用本 Skill。

如果用户暂时没有 GSC/GA4 权限，可以先运行内置技术模块建立公开网页基线。此时必须把数据与内容状态标为 `unknown/not_configured`，不能输出伪完整的内容增长结论。

## 首次创建数据工作区

```bash
python3 <skill-dir>/scripts/scaffold_analytics.py \
  --target /absolute/path/to/seo-workspace
```

随后把 `.env.example` 复制为本地 `.env` 并填写配置。凭证只保存在本地文件中。

## End-to-end run

Use an existing GSC/GA4 workspace with local `.env` and `.venv`:

```bash
python3 <skill-dir>/scripts/run_pipeline.py \
  --site https://example.com \
  --site-name "Example" \
  --analytics-workspace /absolute/path/to/seo-workspace \
  --output-root /absolute/path/to/seo-run \
  --refresh-analytics \
  --max-urls 100 \
  --pagespeed-sample 3
```

Omit `--refresh-analytics` only when current GSC/GA4 artifacts were already fetched and their actual dates will be validated. If an explicitly requested refresh fails, stop rather than silently using retained raw data.

PageSpeed uses the technical auditor's `auto` provider chain. When PSI API quota is unavailable and browser evidence was captured, pass `--pagespeed-provider import --pagespeed-import /absolute/path/pagespeed-browser-evidence.json`. The pipeline must preserve the PageSpeed provider and field/lab distinction.

HTML uses direct HTTP first, then imported browser evidence or bounded local Chrome. When a direct client is rate-limited, pass `--html-provider import --html-import /absolute/path/browser-html-evidence.json`; keep the direct HTTP status separate from rendered DOM findings.

## Aggregate an existing run

```bash
python3 <skill-dir>/scripts/build_ops_queue.py \
  --site https://example.com \
  --analytics-workspace /path/to/seo-workspace \
  --technical-dir /path/to/technical \
  --content-dir /path/to/content \
  --output-dir /path/to/ops
```

Read [references/data-contract.md](references/data-contract.md) before changing freshness gates, queue fields, or approval semantics.

## Required Outputs

- `seo_ops_status.json`
- `seo_action_queue.csv`
- `seo_daily_exceptions.md`
- `seo_weekly_actions.md`
- `seo_monthly_review.md`
- end-to-end `pipeline_run_manifest.json` when using `run_pipeline.py`.

## Cadence

- Daily: validate source health and surface only P0 or unknown/stale-source exceptions.
- Weekly: refresh GSC/GA4, run a bounded technical crawl, select 1–5 actions, and update experiments.
- Monthly: expand technical coverage, review experiment outcomes, and decide what to stop, continue, or scale.

## Guardrails

- Never expose `.env`, service-account JSON, API keys, client secrets, or tokens.
- Do not edit Shopify/WordPress, publish content, send outreach, change redirects/canonicals/noindex/robots/sitemaps, or purchase/disavow links.
- Every proposed external change must have `approval_required=true` and remain `proposed` until a human records approval and execution.
- Keep third-party estimates separate from GSC/GA4 first-party data. Optional adapters may fail without blocking the core first-party workflow.
- Treat stale, missing, partial, and unknown sources explicitly; do not reuse old data when the user asked for a refresh.

## Business-first sampling and weekly ranking

Read optional `seo_business.json` from the analytics workspace. Reuse confirmed values, never invent margins or priorities. Example:

```json
{"cms":"Shopify","market":"US","goal":"Increase organic orders","priority_urls":["/collections/example"]}
```

Only list public, same-origin, query-free URLs. Use the goal and market when interpreting results. The pipeline builds `strategic_pages.json` from existing page aggregates. Verify the analytics window before reuse. For separate queue runs pass the same file with `--strategy`. Keep this file private.

Report S/A coverage, missing URLs and historical positive landing-page revenue coverage. Preserve the priority gate, then rank by business value (30), search opportunity (25), severity (20), observed reach (15) and estimated ease (10). Scores are heuristics. Review sampled groups before assuming a common cause. Never claim revenue lift from a coverage change.
