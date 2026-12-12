# 02 · `ustc-kb` CLI 契约、检索与跨 Harness Skill 蓝图（v0.1）

> **设计原则**：极薄 CLI（读路径零重库、冷启动 `< 150ms`）、机器干净 `--json` 输出、确定性中文检索、语义退出码 `0..4`、用 Git 原生做版本控制，绝不为“形式合规”堆叠多余抽象。

---

## 1. CLI 命令面与跨目录定位

### 1.1 仓库定位（支持任意工作目录调用）
当其他 Agent 在别的项目目录触发 `SKILL.md` 时，`ustc-kb` 按以下优先级定位语料仓库根目录：
1. `--root <path>` 命令行参数
2. 环境变量 `USTC_KB_ROOT`
3. 向上查找当前目录是否存在 `registry/domains.yaml`
4. 用户配置 `~/.config/ustc-kb/config.toml` 中的 `root`（仓库绝对路径）

### 1.2 读/查命令（消费者 Agent 高频路径，严格只读）

```bash
# 态势与目录（O1）
ustc-kb doctor [--check-mineru] [--json]
ustc-kb digest [--domain <d>] [--json]
ustc-kb list [--domain <d>] [--status active|superseded|all] [--audience <a>] [--json]

# 检索（默认优先 active；若仅命中 superseded 返回 Exit 3）
ustc-kb search "<query>" \
  [--domain <d>] [--audience <a>] [--doc <doc_id>] \
  [--mode fts|literal|regex] [--include-superseded] [--limit 10] [--json]

# 无损下钻与视觉复核（O3 / O4）
ustc-kb toc <doc_id> [--json]
ustc-kb show <doc_id> [--section <sec_id> | --pages <start-end>] [--with-meta] [--json]
ustc-kb cite "<doc_id>#p<page>" [--context 5] [--json]
ustc-kb render <doc_id> --pages <51|50-52> [--dpi 200] --out <dir_or_png> [--json]

# 官方升级联系人
ustc-kb contacts [--domain <d>] [--keyword <college_or_dept>] [--json]
```

### 1.3 维护与校验命令（写入受控，均支持 `--dry-run` 预演）

```bash
# 原件挂载与入库（仅写 .blobs/ 与 .staging/，不动现行 corpus/）
ustc-kb blob attach <source_id> <local_file> [--json]
ustc-kb ingest <pdf_or_file> \
  --source-id <id> --domain <d> \
  [--adapter auto|ustc-mineru|pdf-text|html|markdown] \
  [--ocr-mode auto|ocr|txt] [--tier <tier>] [--chunk-pages 20] [--pages <1-10>] \
  [--resume <job_id>] [--json]
ustc-kb stage inspect <job_id> [--json]

# 合入、废止与校验（写入 corpus/ 并自动重建索引与跑 verify）
ustc-kb promote <job_id> [--split-plan <path>] [--dry-run] [--json]
ustc-kb supersede <old_doc_id> --by <new_doc_id> [--dry-run] [--json]
ustc-kb verify [--strict-blobs] [--fail-on-stale] [--json]
ustc-kb index rebuild [--json]

# 确定性回归验收（首批内置：基于《二课考核题库》的检索覆盖率检验）
ustc-kb check-qa [--suite <name>] [--top-k 5] [--json]
```

---

## 2. 中文确定性检索与输出契约

### 2.1 双通道 SQLite FTS5 索引（`.cache/index.sqlite`）
避免 SQLite 默认 `unicode61` 对中文不分词导致的静默漏检，同时不引入会漂移的分词模型：
- **确定性 CJK 预处理**：连续汉字切分为 **unigram + bigram**，英文/数字/条款号（如 `2025`、`PC端`、`第十三条`）保留完整词元，写入 FTS5 进行 BM25 排序（2 字短词如 `医保`、`报销`、`免修`、`封禁` 与长词如 `劳育学时`、`静态成绩单` 均精准命中）。
- **精确逃生口（`--mode literal|regex`）**：直接扫描 `corpus/` 与 `guides/` 原文，确保数字、百分比、条款编号零漏检。
- **自动新鲜度守卫**：`.cache/index.sqlite` 记录构建时的 `corpus_hash`；读命令发现 `corpus/` 或 `guides/` 变更时自动增量/快速重建（或提示），绝不静默读脏索引。

### 2.2 `ustc-kb search --json` 输出信封示例
```json
{
  "ok": true,
  "corpus_hash": "sha256:9a3f...",
  "query": "志愿服务 劳育学时",
  "active_hits": 2,
  "superseded_hits": 0,
  "warnings": [],
  "hits": [
    {
      "layer": "corpus",
      "doc_id": "sc-volunteer-labor-hours-2025",
      "title": "志愿服务时长转化为第二课堂劳育学时细则（试行）",
      "domain": "second-class",
      "status": "active",
      "authority_level": "school_policy",
      "effective_from": "2025-08-22",
      "audience": ["undergrad"],
      "section_id": "sec-02",
      "section_title": "二、折算标准与上限",
      "pages": [63],
      "cite": "sc-volunteer-labor-hours-2025#p63",
      "has_complex_table": false,
      "snippet": "……每完成 X 小时经认定的志愿服务……",
      "score": 14.82
    }
  ]
}
```
- 所有命令 `--json` 时保证 **stdout 纯 JSON**、进度与诊断日志走 **stderr**；
- `render` 只落盘 PNG 并在 stdout 返回 `{path, page, dpi, source_sha256}`，绝不向 stdout 倾倒 base64。

---

## 3. 语义退出码表（`0..4`）

| Exit Code | 语义类别 | 典型触发场景 | 外部 Agent 标准动作 |
| :---: | :--- | :--- | :--- |
| **`0`** | 成功 | 正常命中现行文档、校验/入库通过 | 继续推进，附带版本与页码引用 |
| **`1`** | 运行/网络/上游错误 | MinerU API 超时、HTTP 5xx、401/403 鉴权失败 | 检查 `doctor` / Key / 网络；`ingest` 可 `--resume` 续传 |
| **`2`** | 参数/契约/校验失败 | 不存在的 `doc_id`、非法页码、`verify` 发现断链引用或大文件入库 | 按错误信息修正参数或修复引用后重试 |
| **`3`** | 政策红线告警 | 检索**仅命中已废止文档**（无现行替代）、或 `verify --fail-on-stale` 命中过期指南 | **禁止当作现行规则直接作答**：向用户明示已过期/缺最新文件，并附 `ustc-kb contacts` 官方咨询渠道 |
| **`4`** | 本地外部依赖缺失 | 轻量克隆缺 `.blobs/` 原 PDF 时调用 `render`；或未设置 `MINERU_API_KEY` | 明示无法渲染原页（或提示 `blob attach` / 配置 `.env`），绝不编造图表内容 |

---

## 4. `verify` 完整性门禁清单

`ustc-kb verify` 执行 7 项确定性检查：
1. **Schema 合法性**：`domains.yaml`、`contacts.yaml`、`sources/*.yaml`、`corpus/*/*/meta.yaml` 完整合法。
2. **血缘一致性**：每个 `corpus/` 文档的 `source_id` 与 `source_sha256` 匹配 `sources/*.yaml`（`--strict-blobs` 时实算 `.blobs/sources/` 哈希）。
3. **页锚点守恒**：`page_range` 在原件页数内，`page_map.json` 指向的章节文件与 `<!-- page:N -->` 实际存在。
4. **废止图无环**：`superseded_by` / `amends` 指向存在文档且无循环依赖。
5. **指南引用强校验**：`guides/**/*.md` 中所有 `[cite:<doc_id>#p<page>]` 与 `depends_on` 不得断链（断链报 `error` / Exit `2`）；上游变为 `superseded` 或内容哈希变动时自动标 `stale`。
6. **轻量化体积守卫**：禁止向 `sources/`、`corpus/`、`guides/` 误入 `.pdf` 或单张 > 150 KB 的图片，保护 Git 仓库轻量。
7. **时效巡检（Advisory）**：对超期未复核（过 `review_by`）的 `active` 文档给出提醒。

---

## 5. 跨 Harness 薄入口蓝图

### 5.1 `skills/ustc-guidelines/SKILL.md`（≤ 85 行，渐进披露）

可直接软链或安装至 Antigravity（`~/.gemini/config/skills/`）、Claude Code、Codex、Gemini CLI、`omp` 等任意 Harness：

```markdown
---
name: ustc-guidelines
description: >-
  Query and verify University of Science and Technology of China (USTC) campus
  policies, regulations, and procedures — including Second Classroom (第二课堂),
  finance/reimbursement (财务报销), medical insurance/hospital (校医院/医保),
  academic rules, and campus services. Use whenever the user asks about USTC
  rules, credit requirements, reimbursement standards, medical referrals, or
  official campus contacts.
---

# USTC Guidelines (`ustc-kb`)

Use the `ustc-kb` CLI to look up primary USTC policy documents. **Never answer
USTC policy questions from memory alone** when the facility can verify them.

## Lookup Workflow

1. **Check available domains & warnings**: `ustc-kb digest --json`
2. **Search**: `ustc-kb search "<keywords>" [--domain second-class|finance|medicare|academic|campus] [--audience undergrad|grad|club] --json`
   - Prefer concise Chinese terms; use `--mode literal` or `--mode regex` for exact clause numbers or rates.
3. **Read primary text (do not rely on snippets alone)**:
   - Outline long docs first: `ustc-kb toc <doc_id> --json`
   - Read exact section/pages: `ustc-kb show <doc_id> --section <sec_id>` or `--pages <a-b>`
4. **Visual verification when needed**:
   - If a hit flags `has_complex_table: true`, references a flowchart/UI screenshot, or has suspicious OCR numbers, render the original PDF page:
     `ustc-kb render <doc_id> --pages <N> --out /tmp/ustc-kb-render --json`
   - If exit code is `4` (local PDF blob absent), note that original scan verification was unavailable.

## Evidence & Escalation Rules

- **Cite primary sources**: Every policy claim MUST include `《文档标题》(doc_id, 版本/生效日期, p.<页码>)`.
- **Primary vs. derived**: Treat `corpus/` as authoritative text and `guides/` as derived summaries (verify against `corpus/` if flagged `stale`).
- **Scope check**: Confirm `audience` / `scope_notes` (e.g., 本科生 vs 研究生、普通参与者 vs 负责人); ask the user if ambiguous.
- **Exit Code `3` / missing or superseded policy**: Do NOT extrapolate or fabricate. State clearly that the repo lacks an active rule or only holds a superseded version, and provide official contacts via `ustc-kb contacts --domain <domain> --json`.
```

### 5.2 `AGENTS.md`（≤ 80 行，位于仓库根目录）
面向维护与开发 Agent，简明给出：`uv run ustc-kb doctor`、标准入库流（`ingest` → 审 `split_plan.yaml` → `promote --dry-run` → `promote` → `verify`）、安全红线（严禁提交 `.env` 与大 PDF）、以及退出码速查。

---

## 6. 分阶段实施路线图（待确认启动）

1. **M1 · `ustc-kb` 核心骨架 + 单元测试**
   - 搭建 Python/uv 包、配置/目录解析、Schema 与 `verify` 7 项门禁、SQLite FTS5 双通道中文检索、`digest/list/search/toc/show/cite/render/contacts/supersede`、薄 `AGENTS.md` 与 `skills/ustc-guidelines/SKILL.md`，补齐退出码 `0..4` 单测。
2. **M2 · 实测 USTC MinerU V1 API + 跑通《第二课堂用户指南（2025版）》**
   - 先用官方示例 PDF 或指南前 5 页做一次小样试跑，**实证观察平台 ZIP 内的确切文件清单**（确认除 `markdown.md` 外是否含 `content_list*.json` 与 `images/`），再确定最优分片编译逻辑；
   - 分片跑完 216 页（断点续传）、去重水印图、对齐 65 条书签、审定 `split_plan.yaml` 并 `promote` 入库；
   - 抽取 2025 各院系二课通联表入 `registry/contacts.yaml`；将文末《二课考核题库》整理为 Golden 回归集，跑通 `ustc-kb check-qa` 量化验证解析与检索准确率。
3. **M3 · 盲测验证与跨 Harness 挂载**
   - 用隔离的陌生 Agent 仅凭 `skills/ustc-guidelines/SKILL.md` 执行真实咨询盲测（常规二课细则、复杂表格/界面 `render` 原页复核、故意触发过期政策 Exit `3` 告警与 `contacts` 路由、缺原件 Exit `4` 降级），确认体验顺滑后按需挂载到本机全局 Skill 目录。
4. **M4 · 拓展财务与医保领域**
   - 接入财务处报销细则与校医院医保通知/比例表，并按需补充确定性核对/计算子命令。
