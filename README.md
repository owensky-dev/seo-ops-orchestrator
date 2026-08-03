# 独立站 SEO 自动化总控 Skill

`seo-ops-orchestrator` 是整套独立站 SEO 工作流的唯一日常入口。

你可以安装四个专业 Skill，但平时只调用这一个。它会检查依赖和数据新鲜度，依次驱动 GSC/GA4 分析、技术巡检、内容任务和统一队列，最后只给出少量可执行动作。

默认只读，不会自动修改网站。

## 小白先看这里

### 第一步：安装四个 Skill

```bash
python3 ~/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py \
  --repo owensky-dev/seo-gsc-ga4-analyst --path . --name seo-gsc-ga4-analyst

python3 ~/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py \
  --repo owensky-dev/seo-technical-health-auditor --path . --name seo-technical-health-auditor

python3 ~/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py \
  --repo owensky-dev/seo-content-opportunity-engine --path . --name seo-content-opportunity-engine

python3 ~/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py \
  --repo owensky-dev/seo-ops-orchestrator --path . --name seo-ops-orchestrator
```

### 第二步：以后只调用总控

在 Codex 中直接说：

> 使用 `$seo-ops-orchestrator` 帮我对 `https://example.com` 跑一次只读 SEO 工作流。先检查依赖和 GSC/GA4 工作区；缺少普通配置就告诉我，密钥只让我在本地文件填写。准备好后依次运行数据、技术和内容模块，最后只给我 1—5 个优先动作，不要修改网站。

第一次使用时，总控会帮助检查 GSC/GA4 工作区。你仍需在本地 `.env` 填写站点、GA4 Property ID 和凭证文件路径，但不需要分别学习另外三个 Skill 的命令。

配置完成以后，每周只需要再次调用总控即可。

## 总控会自动做什么

1. 检查四个 Skill 和 GSC/GA4 工作区；
2. 验证第一方数据日期与覆盖率；
3. 运行技术 SEO 巡检与 PageSpeed 抽样；
4. 把数据与技术结果转成页面任务；
5. 合并重复问题并生成 P0/P1/P2 队列；
6. 每周只选择 1—5 个优先动作；
7. 记录人工审批、执行时间和 14/28 天复测指标。

## 已配置用户的命令行入口

```bash
python3 ~/.codex/skills/seo-ops-orchestrator/scripts/run_pipeline.py \
  --site https://example.com \
  --site-name "Example" \
  --analytics-workspace /absolute/path/to/analytics-workspace \
  --output-root ./seo-runs/weekly \
  --refresh-analytics \
  --max-urls 30 \
  --pagespeed-sample 3
```

## 主要产物

- `pipeline_run_manifest.json`：整条工作流状态；
- `ops/seo_ops_status.json`：数据新鲜度和覆盖率；
- `ops/seo_action_queue.csv`：统一任务队列；
- `ops/seo_daily_exceptions.md`：每日异常；
- `ops/seo_weekly_actions.md`：每周 1—5 个动作；
- `ops/seo_monthly_review.md`：月度实验与资源复盘。

## 自动化边界

可以自动：

- 数据采集、清洗、合并和覆盖校验；
- 技术异常识别、机会评分和任务去重；
- 页面 Brief、内链建议、实验台账和复测报告。

必须人工批准：

- 修改或发布页面；
- 301、Canonical、noindex、robots、Sitemap 和 Schema；
- Shopify、WordPress 或其他 CMS 写入；
- 像素、广告、价格、库存和促销修改；
- 外联邮件、购买外链或 disavow；
- 线上发布与回滚。

## 公众号

如果你想继续学习独立站 SEO、GSC/GA4 数据分析和 AI 自动化，欢迎扫码，或在微信搜索 **「虎皮叔叔聊跨境独立站」**，关注虎皮叔叔的公众号。这里会围绕 **独立站增长与 AI 营销**，持续分享真实试跑、失败恢复和可直接复用的工作流。

![公众号二维码](assets/wechat-qr.png)

## 许可证

MIT License
