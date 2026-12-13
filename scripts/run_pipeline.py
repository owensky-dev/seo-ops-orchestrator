#!/usr/bin/env python3
"""Run analytics refresh, technical audit, content engine, and SEO ops aggregation."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path


def iso_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run(command: list[str], cwd: Path | None = None) -> dict:
    started = iso_now()
    completed = subprocess.run(command, cwd=str(cwd) if cwd else None, check=False)
    result = {"command": [Path(command[0]).name, *command[1:]], "cwd": str(cwd) if cwd else "", "started_at": started, "finished_at": iso_now(), "exit_code": completed.returncode}
    if completed.returncode:
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True)
    parser.add_argument("--site-name", required=True)
    parser.add_argument("--analytics-workspace", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--refresh-analytics", action="store_true")
    parser.add_argument("--max-urls", type=int, default=100)
    parser.add_argument("--crawl-delay", type=float, default=1.0)
    parser.add_argument("--crawl-retries", type=int, default=2)
    parser.add_argument("--html-provider", choices=["auto", "http", "chrome", "import"], default="auto")
    parser.add_argument("--html-import")
    parser.add_argument("--chrome-render-max", type=int, default=1)
    parser.add_argument("--chrome-render-timeout", type=float, default=45.0)
    parser.add_argument("--pagespeed-sample", type=int, default=0)
    parser.add_argument("--pagespeed-strategy", choices=["mobile", "desktop"], default="mobile")
    parser.add_argument("--pagespeed-provider", choices=["auto", "api", "lighthouse", "import"], default="auto")
    parser.add_argument("--pagespeed-import")
    parser.add_argument("--lighthouse-bin")
    parser.add_argument("--chrome-path")
    parser.add_argument("--screaming-frog-csv")
    args = parser.parse_args()

    started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    run_id = started.strftime("%Y%m%dT%H%M%SZ")
    analytics = Path(args.analytics_workspace).expanduser().resolve()
    output_root = Path(args.output_root).expanduser().resolve()
    technical_output = output_root / "technical"
    content_output = output_root / "content"
    ops_output = output_root / "ops"
    output_root.mkdir(parents=True, exist_ok=True)

    skill_root = Path(__file__).resolve().parents[1]
    technical_script = skill_root / "modules/technical/scripts/run_audit.py"
    content_script = skill_root / "modules/content/scripts/build_content_backlog.py"
    ops_script = Path(__file__).resolve().parent / "build_ops_queue.py"
    for required in [technical_script, content_script, ops_script]:
        if not required.exists():
            raise SystemExit(f"Required script not found: {required}")

    steps = []
    try:
        if args.refresh_analytics:
            project_python = analytics / ".venv/bin/python"
            if not project_python.exists():
                raise RuntimeError(f"Analytics refresh requested but project Python is missing: {project_python}")
            commands = [
                [str(project_python), "scripts/fetch_gsc.py", "--days", "90"],
                [str(project_python), "scripts/fetch_ga4.py", "--days", "90"],
                [str(project_python), "scripts/analyze_seo.py"],
                [str(project_python), "scripts/weekly_report.py"],
            ]
            for command in commands:
                steps.append(run(command, cwd=analytics))

        strategy = output_root / "strategic_pages.json"
        steps.append(run([sys.executable, str(skill_root / "modules/analytics/strategic_pages.py"),
                          args.site, str(analytics), str(strategy)]))
        technical_command = [
            sys.executable,
            str(technical_script), "--strategy", str(strategy),
            "--site", args.site,
            "--output-dir", str(technical_output),
            "--max-urls", str(args.max_urls),
            "--delay", str(args.crawl_delay),
            "--retries", str(args.crawl_retries),
            "--html-provider", args.html_provider,
            "--chrome-render-max", str(args.chrome_render_max),
            "--chrome-render-timeout", str(args.chrome_render_timeout),
            "--pagespeed-sample", str(args.pagespeed_sample),
            "--pagespeed-strategy", args.pagespeed_strategy,
            "--pagespeed-provider", args.pagespeed_provider,
        ]
        if args.html_import:
            technical_command.extend(["--html-import", str(Path(args.html_import).expanduser().resolve())])
        if args.pagespeed_import:
            technical_command.extend(["--pagespeed-import", str(Path(args.pagespeed_import).expanduser().resolve())])
        if args.lighthouse_bin:
            technical_command.extend(["--lighthouse-bin", str(Path(args.lighthouse_bin).expanduser().resolve())])
        if args.chrome_path:
            technical_command.extend(["--chrome-path", str(Path(args.chrome_path).expanduser().resolve())])
        if args.screaming_frog_csv:
            technical_command.extend(["--screaming-frog-csv", str(Path(args.screaming_frog_csv).expanduser().resolve())])
        steps.append(run(technical_command))

        content_command = [
            sys.executable,
            str(content_script),
            "--seo-merged-pages", str(analytics / "data/processed/seo_merged_pages_90d.csv"),
            "--gsc-keywords", str(analytics / "data/processed/gsc_keywords_90d.csv"),
            "--seo-opportunities", str(analytics / "reports/seo_opportunities.csv"),
            "--gsc-raw", str(analytics / "data/raw/gsc_90d.csv"),
            "--technical-findings", str(technical_output / "technical_findings.csv"),
            "--site-name", args.site_name,
            "--market", json.loads(strategy.read_text())["profile"].get("market", "US"),
            "--output-dir", str(content_output),
        ]
        steps.append(run(content_command))

        ops_command = [
            sys.executable,
            str(ops_script), "--strategy", str(strategy),
            "--site", args.site,
            "--analytics-workspace", str(analytics),
            "--technical-dir", str(technical_output),
            "--content-dir", str(content_output),
            "--output-dir", str(ops_output),
        ]
        steps.append(run(ops_command))
        technical_manifest = json.loads((technical_output / "technical_run_manifest.json").read_text(encoding="utf-8"))
        content_manifest = json.loads((content_output / "content_run_manifest.json").read_text(encoding="utf-8"))
        pipeline_status = "degraded" if "degraded" in {technical_manifest.get("status"), content_manifest.get("status")} else "complete"
        error = ""
    except RuntimeError as exc:
        pipeline_status = "failed"
        error = str(exc)

    manifest = {
        "schema_version": "1.0",
        "run_id": run_id,
        "generated_at": iso_now(),
        "site": args.site,
        "site_name": args.site_name,
        "mode": "read-only-draft-only",
        "status": pipeline_status,
        "analytics_refreshed": args.refresh_analytics,
        "steps": steps,
        "error": error,
        "outputs": {"technical": str(technical_output), "content": str(content_output), "ops": str(ops_output)},
    }
    manifest_path = output_root / "pipeline_run_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": pipeline_status, "run_id": run_id, "manifest": str(manifest_path)}, ensure_ascii=False))
    return 2 if pipeline_status == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
