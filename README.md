# astroReport

自动化天体物理 arXiv 每日文献简报系统，托管于 GitHub Actions。

## 核心特性

- **公告核验与重试**。周一至周五北京时间 16:00 从 [arXiv 官方公告源](https://info.arxiv.org/help/rss.html) 抓取新发与交叉投稿。RSS 和 Atom 均未取得可收录论文时，逐个核对[分类公告页](https://arxiv.org/list/astro-ph.SR/new)，再通过 API 补全作者、单位和备注。18:00 和 21:00 自动复查未完成的日报。
- **独立去重账本**：使用 `data/seen_papers.json` 独立维护 30 天（可配）历史去重窗口，与 5 天报告文件自动清理互不干扰。
- **两级相关性分级与并发总结**：默认调用 OpenAI `gpt-6.1-terra`，失败时自动尝试 DeepSeek，支持 Strict JSON Schema、有界并发、指数退避重试与二分降批容错。核心 8 大方向输出结构化精读 + 仪器实体标签 + 精选推荐理由，外围文献压缩为一句话速览。
- **三层漏斗「天文观测简报」邮件**：Table 骨架 + 深色模式 + Preheader 预览摘要 + LaTeX/TeX 重音转可读 Unicode + 95 KB 自动安全阀（杜绝 Gmail 102 KB 剪裁），内置空报静默与大面积降级转管理员告警闸门。
- **差异化 GitHub 归档**：生成结构化 `reports/YYYY-MM-DD.md`（完整版）、`reports/YYYY-MM-DD.digest.md`（精简版）与 `data/latest_report.json`（本地预览快照）。

## 目录结构

- `astroreport/`: 核心领域包（模型、配置、文本清洗、arXiv 客户端、存储、LLM 并发客户端、Prompt、渲染器、投递闸门）
- `templates/email_digest.html`: 多客户端兼容 HTML 邮件模板
- `scripts/`: 轻量 CLI 入口（`run_daily.py`、`cleanup_reports.py`、`check_summary.py`、`preview_layout.py`）
- `config/config.json`: 全局配置（抓取类别、去重/清理天数、LLM 参数、发信闸门）
- `config/focus_area.md`: 8 大核心研究方向定义（恒星磁场、磁活动、系外行星与恒星活动、DIB、尘埃与消光、复杂有机分子、脉动变星、双星变星）
- `tests/`: 全量离线单元测试套件（由 `.github/workflows/ci.yml` 自动守护）
- `.github/workflows/`:
  - `daily-report.yml`: 工作日定时抓取、总结与推送
  - `cleanup-report.yml`: 每日过期报告清理
  - `check-summary.yml`: 独立摘要质量诊断（不发邮件、不改日报）
  - `manual-test-report.yml`: 手动邮件连通性测试
  - `ci.yml`: Push / PR 自动运行单元测试

## 1. 配置 GitHub Secrets / Variables

在仓库 `Settings > Secrets and variables > Actions` 中配置：

- **必需 Secrets**：
  - `OPENAI_PLATFORM`: OpenAI Platform（或兼容服务商）API 密钥，工作流将其映射为 `OPENAI_API_KEY`
  - `DEEPSEEK_API_KEY`（启用备用模型时配置）：DeepSeek 平台密钥。OpenAI 额度耗尽后，本次运行的后续批次和全局导读使用 `deepseek-flash`，下次运行重新优先尝试 OpenAI。
  - `RESEND_API_KEY`: Resend 邮件服务密钥
- **推荐隐私配置（可选，优先覆盖 `config/config.json`）**：
  - `REPORT_RECIPIENTS`（Secret）：逗号分隔的收件邮箱列表。配置后可清空 `config/config.json` 中的 `mail_list`，避免在公开仓库暴露邮箱地址。
  - `ADMIN_EMAIL`（Secret/Variable）接收抓取异常和摘要降级告警，未配置时使用 `config/config.json` 的 `email.admin_email`。

本地运行读取 `OPENAI_API_KEY`、`DEEPSEEK_API_KEY` 和 `RESEND_API_KEY`（可用环境变量 `OPENAI_MODEL`、`OPENAI_API_BASE`、`REPORT_RECIPIENTS`、`ADMIN_EMAIL` 覆盖配置）。

## 2. 全局配置（`config/config.json`）

```json
{
  "arxiv": {
    "categories": ["astro-ph.EP", "astro-ph.SR", "astro-ph.GA"],
    "include_replace": false,
    "enrich_metadata": true
  },
  "report": {
    "dedup_lookback_days": 30,
    "retention_days": 5,
    "seen_ledger_days": 45
  },
  "openai": {
    "model": "gpt-6.1-terra",
    "api_base": "https://api.openai.com/v1",
    "batch_size": 12,
    "max_workers": 3
  },
  "email": {
    "from_email": "report@astrocang.com",
    "admin_email": "astrocang@gmail.com",
    "skip_empty": true,
    "max_fallback_ratio": 0.3
  }
}
```

关键说明：
- `arxiv.include_replace`: 设为 `false` 时仅推送当日 `new` 与 `cross`，自动跳过旧文修订（`replace` / `replace-cross`）。
- `arxiv.enrich_metadata`: 开启后批量回查 arXiv API 补齐 `Comments`、第一作者单位与干净作者名；API 临时波动时自动优雅降级。
- `report.dedup_lookback_days` / `seen_ledger_days`: 由 `data/seen_papers.json` 独立维护，不受 `retention_days`（默认 5 天）报告清理影响。
- `email.skip_empty` & `max_fallback_ratio`: 当日 0 篇默认不发信；若 LLM 降级比例超过 30% 或 Phase 2 失败，自动拦截群发并仅向 `admin_email` 发送告警邮件。

## 3. 本地开发、测试与预览

```bash
# 使用 Python 3.11 或更高版本
python3 -m pip install -r requirements.txt

# 运行全量单元测试
python3 -m unittest discover -s tests -v

# 仅检查今日 arXiv 公告、过滤 replace 与元数据补全（不调模型、不发邮件）
python3 -m scripts.run_daily --fetch-only

# 基于最近一次结构化快照生成本地邮件与 Markdown 预览（输出到 tmp/preview/）
python3 -m scripts.preview_layout
# 或回退解析任意历史 Markdown 报告
python3 -m scripts.preview_layout --from-report reports/2026-12-03.md
```

## 4. Actions 手动诊断与邮件排查

定时任务使用纽约当地的公告日期。下表为北京时间的计划触发时间，GitHub Actions 排队可能导致实际执行稍晚。

| 时间 | 处理方式 |
| --- | --- |
| 16:00、18:00 | 若公告仍不可用、仅有修订稿或去重后为空，记录警告并等待下次检查。保留上次日报和去重记录。 |
| 21:00 | 若仍未取得新论文，仅向管理员告警，并将本次任务标为失败。节假日无公告也可能触发此提醒。 |

日志中的 `来源=list` 表示从分类公告页恢复了数据。每一页都必须通过日期、分类和条目数量核验。任何分类缺页或过期都会阻止发布不完整的日报。

定时任务仅在 `data/last_run.json` 记录当日 `email_status=sent` 时跳过。只发出管理员告警或发信失败时，程序保留后续重试机会，群发成功后才将论文写入去重账本。定时邮件按公告日期和邮件类型设置 [Resend 幂等键](https://resend.com/docs/dashboard/emails/idempotency-keys)，防止重复投递。手动关闭 `fetch_only` 会重新生成并尝试发送日报，仅在需要主动重发时使用。

- **检查抓取**：手动触发 `Daily arXiv Report`（默认 `fetch_only=true`），零副作用检查公告与去重。
- **检查文字摘要**：手动触发 `Check Text Summary (No Email)`，使用 `tests/fixtures/summary_papers.json` 或 `recent_arxiv` 样本验证模型输出与邮件渲染，结果上传为 `summary-check` 附件；连通性异常时可勾选 `service_probe`。
- **检查邮件发送**：手动触发 `Manual Email Test`（底层复用 `python -m astroreport.delivery --test`）。若 Resend 域名异常，请检查阿里云 DNS 中的 `resend._domainkey`（TXT）、`rsend`（CNAME）与 `send`（CNAME）记录并在 Resend 后台点击 Restart 验证。
