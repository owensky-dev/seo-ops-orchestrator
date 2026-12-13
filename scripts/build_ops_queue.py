#!/usr/bin/env python3
"""Validate SEO module freshness and build a deduplicated, read-only action queue."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import re
from collections import Counter
from pathlib import Path


PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "": 9}
DUE_DAYS = {"P0": 1, "P1": 7, "P2": 14, "P3": 28}


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso_time(value: dt.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def parse_date(value: str) -> dt.date | None:
    value = str(value or "").strip()
    if re.fullmatch(r"\d{8}", value):
        value = f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def parse_datetime(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def max_csv_date(rows: list[dict]) -> dt.date | None:
    values = [parse_date(row.get("date", "")) for row in rows]
    valid = [value for value in values if value]
    return max(valid) if valid else None


def dated_source(path: Path, max_age_days: int, today: dt.date) -> dict:
    rows = read_csv(path)
    latest = max_csv_date(rows)
    if not path.exists() or not rows:
        return {"status": "unknown", "path": str(path), "rows": len(rows), "latest_date": "", "age_days": None, "evidence": "missing or empty"}
    if not latest:
        return {"status": "unknown", "path": str(path), "rows": len(rows), "latest_date": "", "age_days": None, "evidence": "no parseable date column"}
    age = (today - latest).days
    status = "normal" if age <= max_age_days else "abnormal"
    return {"status": status, "path": str(path), "rows": len(rows), "latest_date": latest.isoformat(), "age_days": age, "evidence": f"latest={latest.isoformat()}; age_days={age}; max={max_age_days}"}


def module_source(manifest_path: Path, max_age_days: int, now: dt.datetime) -> tuple[dict, dict]:
    manifest = read_json(manifest_path)
    generated = parse_datetime(manifest.get("generated_at", "")) if manifest else None
    if not manifest or not generated:
        return {"status": "unknown", "path": str(manifest_path), "age_days": None, "evidence": "manifest missing or invalid"}, manifest
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=dt.timezone.utc)
    age = (now - generated.astimezone(dt.timezone.utc)).total_seconds() / 86400
    module_status = manifest.get("status", "unknown")
    if age > max_age_days:
        status = "abnormal"
    elif module_status in {"complete"}:
        status = "normal"
    elif module_status in {"degraded"}:
        status = "unknown"
    else:
        status = "abnormal" if module_status == "failed" else "unknown"
    return {"status": status, "path": str(manifest_path), "age_days": round(age, 2), "evidence": f"generated_at={manifest.get('generated_at')}; module_status={module_status}; max_age_days={max_age_days}"}, manifest


def make_id(task_type: str, url: str, key: str) -> str:
    return "ops-" + hashlib.sha1(f"{task_type}|{url}|{key}".encode()).hexdigest()[:12]


def due_date(priority: str, today: dt.date) -> str:
    return (today + dt.timedelta(days=DUE_DAYS.get(priority, 28))).isoformat()


def owner_for(category: str, task_type: str) -> str:
    if task_type == "data_health":
        return "analytics_owner"
    if category in {"access", "indexing", "canonicalization", "performance", "structured_data", "mobile"}:
        return "technical_seo_owner"
    if category in {"internal_links", "on_page", "content"}:
        return "content_owner"
    return "seo_owner"


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({key: row.get(key, "") for key in columns} for row in rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strategy")
    parser.add_argument("--site", required=True)
    parser.add_argument("--analytics-workspace", required=True)
    parser.add_argument("--technical-dir", required=True)
    parser.add_argument("--content-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--gsc-max-age-days", type=int, default=4)
    parser.add_argument("--ga4-max-age-days", type=int, default=3)
    parser.add_argument("--module-max-age-days", type=int, default=8)
    args = parser.parse_args()

    now = utc_now()
    today = now.date()
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    analytics = Path(args.analytics_workspace).expanduser().resolve()
    technical = Path(args.technical_dir).expanduser().resolve()
    content = Path(args.content_dir).expanduser().resolve()
    output = Path(args.output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)

    sources = {
        "gsc": dated_source(analytics / "data/raw/gsc_90d.csv", args.gsc_max_age_days, today),
        "ga4": dated_source(analytics / "data/raw/ga4_organic_landing_pages_90d.csv", args.ga4_max_age_days, today),
    }
    sources["technical"], technical_manifest = module_source(technical / "technical_run_manifest.json", args.module_max_age_days, now)
    sources["content"], content_manifest = module_source(content / "content_run_manifest.json", args.module_max_age_days, now)
    required_outputs = {
        "seo_merged_pages": analytics / "data/processed/seo_merged_pages_90d.csv",
        "gsc_keywords": analytics / "data/processed/gsc_keywords_90d.csv",
        "seo_opportunities": analytics / "reports/seo_opportunities.csv",
        "technical_findings": technical / "technical_findings.csv",
        "content_backlog": content / "content_backlog.csv",
        "experiment_ledger": content / "seo_experiment_ledger.csv",
    }
    for name, path in required_outputs.items():
        rows = read_csv(path)
        sources[name] = {"status": "normal" if path.exists() and rows else "unknown", "path": str(path), "rows": len(rows), "evidence": f"rows={len(rows)}" if rows else "missing or empty"}

    technical_rows = read_csv(required_outputs["technical_findings"])
    content_rows = read_csv(required_outputs["content_backlog"])
    experiment_rows = read_csv(required_outputs["experiment_ledger"])
    queue: list[dict] = []

    for name, source in sources.items():
        if source["status"] not in {"abnormal", "unknown"}:
            continue
        if name == "content" and sources["technical"]["status"] == "unknown" and content_manifest.get("sources", {}).get("technical_findings", {}).get("status") == "unknown":
            continue
        priority = "P0" if name in {"gsc", "ga4", "seo_merged_pages", "gsc_keywords", "technical_findings", "content_backlog"} and source["status"] == "unknown" else "P1"
        queue.append({
            "task_id": make_id("data_health", args.site, name),
            "priority": priority,
            "impact_score": 100 if priority == "P0" else 90,
            "task_type": "data_health",
            "status": "proposed",
            "approval_required": "false",
            "owner": "analytics_owner",
            "due_date": due_date(priority, today),
            "url": args.site,
            "source": name,
            "evidence": source["evidence"],
            "recommended_action": f"Restore or refresh {name}, then rerun dependent modules before making SEO changes.",
            "acceptance_metric": f"{name} status=normal with current coverage",
            "source_run_id": "",
        })

    strategy = json.loads(Path(args.strategy).read_text()) if args.strategy else {}
    if strategy and strategy["site"].rstrip("/") != args.site.rstrip("/"):
        parser.error("Strategy site mismatch")
    pages = strategy.get("pages", {})
    plan = read_csv(technical / "technical_action_plan.csv")
    if plan and len(plan) != technical_manifest.get("counts", {}).get("action_items", len(plan)):
        raise ValueError("Technical action count mismatch")
    if plan:
        technical_rows = [dict(item, url=item["scope"], check=item["action_type"],
            recommendation=item["action"], source="technical_action_plan:" + item["action_id"],
            status="abnormal") for item in plan]
    seen_technical = set()
    for row in technical_rows:
        if row.get("status") != "abnormal":
            continue
        priority = row.get("priority") if row.get("priority") in PRIORITY_RANK else "P2"
        key = (row.get("url", ""), row.get("check", ""))
        if key in seen_technical:
            continue
        seen_technical.add(key)
        queue.append({
            "task_id": make_id("technical", key[0], key[1]),
            "priority": priority or "P2",
            "impact_score": {"P0": 100, "P1": 80, "P2": 50, "P3": 20}.get(priority or "P2", 50),
            "task_type": "technical", "operation": key[1],
            "status": "proposed",
            "approval_required": "true",
            "owner": row.get("owner") or owner_for(row.get("category", ""), "technical"),
            "affected_urls": row.get("affected_urls") or json.dumps([key[0]]),
            "due_date": due_date(priority or "P2", today),
            "url": row.get("url", ""),
            "source": row.get("source", "technical"),
            "evidence": row.get("evidence", ""),
            "recommended_action": row.get("recommendation", "Review and resolve the verified technical issue."),
            "acceptance_metric": row.get("acceptance") or f"{row.get('check', 'technical check')} status=normal on rerun",
            "source_run_id": technical_manifest.get("run_id", ""),
        })

    technical_p0_urls = {row["url"] for row in queue if row["task_type"] == "technical" and row["priority"] == "P0"}
    for row in content_rows:
        decision = row.get("decision", "")
        if decision in {"observe", "keep"}:
            continue
        url = row.get("url", "")
        if decision == "fix_technical_first" and url in technical_p0_urls:
            continue
        priority = row.get("priority") if row.get("priority") in PRIORITY_RANK else "P2"
        queue.append({
            "task_id": make_id("content", url, decision + row.get("target_query", "")),
            "priority": priority or "P2",
            "impact_score": float(row.get("priority_score") or 0),
            "task_type": "content", "operation": decision,
            "status": "proposed",
            "approval_required": "true",
            "owner": "content_owner",
            "due_date": due_date(priority or "P2", today),
            "url": url,
            "source": "content_backlog",
            "evidence": f"decision={decision}; signals={row.get('signals', '')}; target_query={row.get('target_query', '')}",
            "recommended_action": row.get("recommended_action", "Review the page brief and proposed content change."),
            "acceptance_metric": row.get("acceptance_metric", "14/28-day first-party SEO metrics"),
            "source_run_id": content_manifest.get("run_id", ""),
        })

    for row in queue:
        if row["task_type"] == "data_health":
            continue
        urls = json.loads(row.setdefault("affected_urls", json.dumps([row["url"]])))
        row["affected_count"] = len(urls)
        if not pages:
            continue
        signals = [pages[u] for u in urls if u in pages]
        value = max((v["value"] for v in signals), default=.25)
        demand = max((v["opportunity"] for v in signals), default=min(1, row["impact_score"]/100) if row["task_type"] == "content" else 0)
        severity = {"P0":1,"P1":.8,"P2":.5,"P3":.2}.get(row["priority"],0)
        reach = min(1, len(urls)/10)
        # Rough implementation effort by work type, not a measured time estimate.
        ease = .5
        if row["task_type"] == "content":
            ease = .8 if row["operation"] == "update" else .3
        elif row["task_type"] == "technical":
            ease = .8 if row["operation"] in {"title", "meta_description"} else .4
        row["impact_score"] = round(30*value + 25*demand + 20*severity + 15*reach + 10*ease, 2)
        revenue = sum(v["revenue"] or 0 for v in signals)
        row["basis"] = f"历史收入 {revenue:.2f}" if revenue else "未见正收入，按其他信号" if signals else "无匹配页数据"
        row["basis"] += f"，商业权重 {value:.2f}，搜索机会 {demand:.2f}，{len(urls)} 页，易实施度估计 {ease:.1f}"
        row["evidence"] += " | " + row["basis"]

    # Keep the most urgent duplicate for the same task type, URL, and action text.
    deduped = {}
    for row in queue:
        key = (row["task_type"], row["url"], row["recommended_action"])
        current = deduped.get(key)
        if current is None or (PRIORITY_RANK[row["priority"]], -row["impact_score"]) < (PRIORITY_RANK[current["priority"]], -current["impact_score"]):
            deduped[key] = row
    queue = sorted(deduped.values(), key=lambda row: (PRIORITY_RANK[row["priority"]], -row["impact_score"], row["task_type"], row["url"]))
    priority_counts = Counter(row["priority"] for row in queue)
    source_problem = any(source["status"] in {"abnormal", "unknown"} for source in sources.values())
    verified_p0 = any(row["priority"] == "P0" and row["task_type"] != "data_health" for row in queue)
    overall_status = "abnormal" if verified_p0 or source_problem else ("abnormal" if queue else "normal")

    columns = ["task_id", "priority", "impact_score", "task_type", "status", "approval_required", "owner", "due_date", "url", "source", "evidence", "recommended_action", "acceptance_metric", "source_run_id", "affected_count", "affected_urls", "basis"]
    write_csv(output / "seo_action_queue.csv", queue, columns)

    daily_items = [row for row in queue if row["priority"] == "P0" or row["task_type"] == "data_health"]
    daily = [
        f"# {args.site} SEO 日异常",
        "",
        f"- 生成时间：{iso_time(now)}",
        f"- 状态：{overall_status}",
        f"- P0：{priority_counts.get('P0', 0)}；数据异常/未知：{sum(row['task_type'] == 'data_health' for row in queue)}",
        "",
    ]
    if not daily_items:
        daily.append("本次没有 P0 或数据源异常；其余事项进入周行动。")
    else:
        daily.extend(["| 优先级 | 类型 | URL | 证据 | 动作 |", "|---|---|---|---|---|"])
        for row in daily_items:
            daily.append(f"| {row['priority']} | {row['task_type']} | {row['url']} | {row['evidence'].replace('|', '/')} | {row['recommended_action'].replace('|', '/')} |")
    (output / "seo_daily_exceptions.md").write_text("\n".join(daily) + "\n", encoding="utf-8")

    weekly = [
        f"# {args.site} SEO 周行动",
        "",
        f"- 生成时间：{iso_time(now)}",
        "- 选择规则：先数据完整，再 P0/P1；本周最多 5 个动作。",
        "- 所有外部修改仍为 proposed，等待人工审批。",
        "",
        "| 优先级 | 负责人 | URL | 建议动作 | 验收指标 |",
        "|---|---|---|---|---|",
    ]
    coverage = technical_manifest.get("coverage", {})
    if "strategic_total" in coverage and pages:
        ratio = coverage["revenue_coverage"]
        display = f"{ratio:.1%}" if ratio is not None else "未知"
        weekly.insert(3, f"- 战略页已核验 {coverage['strategic_audited']}/{coverage['strategic_total']}，公开落地页历史正收入覆盖 {display}，未核验清单见技术清单 strategic_missing。")
    weekly_actions = [row for row in queue if row["task_type"] != "data_health"][:5]
    if weekly_actions:
        for row in weekly_actions:
            weekly.append(f"| {row['priority']} | {row['owner']} | {row['url']} | {row['recommended_action'].replace('|', '/')} {row.get('basis', '')} | {row['acceptance_metric'].replace('|', '/')} |")
    else:
        weekly.append("| - | - | - | 先恢复数据源或本周无新增动作 | - |")
    (output / "seo_weekly_actions.md").write_text("\n".join(weekly) + "\n", encoding="utf-8")

    experiment_counts = Counter(row.get("status", "unknown") for row in experiment_rows)
    monthly = [
        f"# {args.site} SEO 月度复盘底稿",
        "",
        f"- 生成时间：{iso_time(now)}",
        f"- 队列：P0={priority_counts.get('P0', 0)}, P1={priority_counts.get('P1', 0)}, P2={priority_counts.get('P2', 0)}, P3={priority_counts.get('P3', 0)}",
        f"- 实验：{dict(experiment_counts)}",
        "",
        "## 数据源",
        "",
        "| 来源 | 状态 | 证据 |",
        "|---|---|---|",
    ]
    for name, source in sources.items():
        monthly.append(f"| {name} | {source['status']} | {source['evidence'].replace('|', '/')} |")
    monthly.extend([
        "",
        "## 决策提示",
        "",
        "- 只有记录 implementation_date 的实验才能进入 14/28 天胜负判断。",
        "- 根据第一方点击、排名、自然流量与转化决定停止、继续或扩大；第三方估算单独标注。",
        "- 页面合并、删除、301、Canonical、noindex、robots、Sitemap 与 CMS 发布均需人工批准。",
        "",
    ])
    (output / "seo_monthly_review.md").write_text("\n".join(monthly), encoding="utf-8")

    status_payload = {
        "schema_version": "1.0",
        "run_id": run_id,
        "generated_at": iso_time(now),
        "site": args.site,
        "mode": "read-only",
        "status": overall_status,
        "sources": sources,
        "queue": {
            "total": len(queue),
            "priority_counts": dict(priority_counts),
            "approval_pending": sum(row["approval_required"] == "true" for row in queue),
            "weekly_selected": len(weekly_actions),
        },
        "outputs": {
            "action_queue": str(output / "seo_action_queue.csv"),
            "daily_exceptions": str(output / "seo_daily_exceptions.md"),
            "weekly_actions": str(output / "seo_weekly_actions.md"),
            "monthly_review": str(output / "seo_monthly_review.md"),
            "status": str(output / "seo_ops_status.json"),
        },
    }
    (output / "seo_ops_status.json").write_text(json.dumps(status_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": overall_status, "run_id": run_id, "queue": len(queue), "p0": priority_counts.get("P0", 0), "output_dir": str(output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
