# 01 · 精简架构、数据模型与 USTC MinerU 解析管线（v0.1）

> 设计样本为《第二课堂用户指南（2025版）》（216 页，约 50 MB，无可选文本）。公开版提供转写正文及页码，不分发原始 PDF。

---

## 1. 设计取舍：保留什么、刻意裁剪什么

围绕以读查为主、用 Git 维护的本地知识库做取舍：

### 保留的高价值原语（防静默错答、省上下文）
1. **零 LLM 内核（Zero-LLM Facility）**：不内置向量库/黑盒 RAG/LLM 总结；外部任意 Agent（Antigravity、Claude Code、Codex、Gemini CLI、`omp`）通过亚秒级确定性 CLI 查证。
2. **一手真值 ⊥ 二手归纳（`sources/` & `corpus/` ⊥ `guides/`）**：原始 PDF 哈希、可逐页回溯的正文与人工/AI 撰写的速查总结物理隔离；上游政策更新或废止时自动把受影响指南标为 `stale`。
3. **汇编文档的逻辑切片（`SourceBlob` ⊥ `Document`）**：单份 216 页指南按独立政策/章节拆为多个逻辑 `doc_id`，未来某份细则单独修订时可精准 `supersede`，不误伤整本手册。
4. **按需原页视觉复核逃生口（`render`）**：OCR 对复杂表格/流程图/UI 截图天然有损；所有文本保留精确原页锚点 `<!-- page:N -->`，存疑时一键从 `.blobs/` 渲染原页高清 PNG 复核。
5. **可执行完整性校验（`verify`）与题库回归**：用确定性脚本检查断链引用、页锚点、废止图、Git 体积红线，并用《二课考核题库》实测检索覆盖率。

### 刻意裁剪的重型机制（避免造“隐形官僚层”）
- **不自造 `revision` / OCC 锁 / `tx.json` / `changelog.jsonl`**：这里没有实时硬件或并发拖拽 UI，**Git 原生就是版本历史、原子提交、diff 与冲突解决机制**。
- **不常驻后台 Daemon、不自造内部工单队列（`escalations.json`）**：无端口管理负担；缺政策或仅命中过期版本时，CLI 直接返回清晰告警、语义退出码和官方联系人（`contacts.yaml`）。
- **不提前造动态插件注册框架（`eval register`）**：需要某个确定性工具（如题库回归、学分核对、医保计算）时，先直接做成简单可测的内置子命令，真长出多类工具后再抽象。
- **不另造 `doc <topic>` 文档系统**：标准 `ustc-kb --help` / `<subcmd> --help` + 薄 `AGENTS.md` + 薄 `SKILL.md` 足够清晰。

---

## 2. 仓库结构与 Git 轻量化模型

Git 仓库仅存轻量纯文本（Markdown / YAML / JSON / 代码），50 MB 级原始 PDF、740 张提取截图与可重建索引全部放在 `.gitignore` 中：

```text
ustc-guidelines/
├── README.md
├── AGENTS.md                              # 维护与开发薄入口（≤ 80 行）
├── pyproject.toml                        # Python 3.12+ / uv，入口命令 ustc-kb
├── .gitignore                            # 忽略 .env、.blobs/、.staging/、.cache/
│
├── specs/                                # 设计与契约文档
├── skills/
│   └── ustc-guidelines/
│       └── SKILL.md                      # 跨 Harness 薄 Skill（≤ 85 行，不含政策正文）
│
├── registry/
│   ├── domains.yaml                      # 领域与受众词典（second-class/finance/medicare/academic/campus）
│   └── contacts.yaml                     # 官方职能部门与各院系咨询渠道（供升级/核实路由）
│
├── sources/                              # [入 Git] 不可变原件清单（轻量 YAML，不含 PDF 本体）
│   └── <source_id>.yaml                  # sha256、页数、来源说明、预检统计
│
├── corpus/                               # [入 Git] 溯源一手解析语料（Truth 层）
│   └── <domain>/
│       └── <doc_id>/
│           ├── meta.yaml                 # 版本、生效时间、状态、适用人群、原件页区间
│           ├── page_map.json             # 原 PDF 页码 <-> 章节文件与行号映射
│           ├── toc.json                  # 章节目录与字符数预算
│           └── sections/                 # 按章节拆分的 Markdown（含 <!-- page:N --> 锚点）
│               └── 001-....md
│
├── guides/                               # [入 Git] 派生速查/FAQ（Synthesis 层，强制引用校检）
│   └── <domain>/
│       └── <guide_id>.md
│
├── src/ustc_kb/                          # 薄 CLI（读路径零重依赖，冷启动 < 150ms）
│   ├── cli.py                            # 惰性导入，绝不在顶层 import pymupdf / httpx
│   ├── store.py                          # 元数据加载、目录定位（USTC_KB_ROOT / config）
│   ├── search.py                         # SQLite FTS5 中文双通道索引与检索
│   ├── verify.py                         # 完整性门禁校验
│   ├── mineru.py                         # USTC MinerU V1 Tasks API 客户端
│   ├── ingest.py                         # 预检、分片、编译、去重、split_plan 生成与 promote
│   ├── render.py                         # 惰性导入 PyMuPDF 按页渲染 PNG
│   └── qa_check.py                       # 基于题库的确定性检索回归检验
│
├── tests/                                # 单元测试与 Golden 回归夹具
│   └── fixtures/golden_qa/
│
├── .env                                  # [gitignored, 0600] 本机凭据 MINERU_API_KEY
├── .blobs/                               # [gitignored] 内容寻址原件仓与提取图仓
│   ├── sources/<sha256[:2]>/<sha256>.<ext>
│   └── assets/<source_id>/<img_hash>.png
├── .staging/                             # [gitignored] 解析中/待审草稿与分片断点续传
└── .cache/                               # [gitignored] 可确定性重建的 SQLite FTS5 索引
```

### 轻量克隆降级契约
- **无 `.blobs/` 离线克隆**：`digest`、`list`、`search`、`toc`、`show`、`contacts`、`verify` 全部 **100% 正常可用**。
- **需要原件时**：调用 `render` 或 `verify --strict-blobs` 若本地未挂载对应原件，返回 **Exit Code `4`** 并输出缺失 `source_id`、期望 `sha256` 与挂载命令 `ustc-kb blob attach <source_id> <file>`。

---

## 3. 多领域数据模型

### 3.1 初始领域与受众词典（`registry/domains.yaml`）

| `domain` | 中文名 | 典型覆盖内容 | 常见 `audience` |
| :--- | :--- | :--- | :--- |
| `second-class` | 第二课堂 | 培养方案、成绩单管理、学时获取/申诉/免修、项目、社团、志愿服务转劳育、综素评价 | `undergrad`, `leader`, `club`, `admin`, `freshman` |
| `finance` | 财务报销 | 差旅/会议/办公/劳务/科研经费标准、发票审批、学生活动预算与报销 | `undergrad`, `grad`, `faculty`, `club`, `pi` |
| `medicare` | 校医院与医保 | 大学生医保/公费医疗、门诊住院起付线与比例、校外转诊、异地就医、商保衔接 | `undergrad`, `grad`, `faculty`, `all` |
| `academic` | 教务与学籍 | 选退课、缓考、转专业、推免、毕业审核 | `undergrad`, `grad` |
| `campus` | 校园综合事务 | 后勤宿舍、一卡通、网信、场馆预约、奖助学金 | `all`, `undergrad`, `grad` |

### 3.2 `SourceBlob` ⊥ `Document` Schema

**`sources/<source_id>.yaml`**（绑定不可变物理文件）：
```yaml
source_id: src-sc-user-guide-2025
title: 中国科学技术大学“第二课堂”用户指南（2025版）
format: pdf
sha256: "<64-hex>"
bytes: 52428800
pages: 216
issuer: 共青团中国科学技术大学委员会
published_at: "2025-08-22"
origin_url: ""
preflight:
  selectable_text_pages: 0
  vector_outlined_suspected: true
  embedded_images_total: 740
  toc_bookmarks_count: 65
  double_spread_pages: [1, 2]
```

**`corpus/<domain>/<doc_id>/meta.yaml`**（独立参与检索、引用与版本废止的逻辑文档）：
```yaml
doc_id: sc-volunteer-labor-hours-2025
domain: second-class
collection: sc-user-guide-2025         # 可选：大汇编文档的逻辑分组
title: 志愿服务时长转化为第二课堂劳育学时细则（试行）
authority_level: school_policy         # national | school_policy | dept_notice | user_manual | directory | exam_bank
issuer: 共青团中国科学技术大学委员会
version: "2025"
effective_from: "2025-08-22"
review_by: "2026-09-01"                # 建议复核日期（超期在 digest 给提醒）
status: active                         # active | superseded | amended | draft
superseded_by: null                    # 被替代时指向新 doc_id
amends: []                             # 局部修订旧文档时显式声明
audience: [undergrad]
scope_notes: "适用于本科生志愿汇/校内志愿服务时长折算第二课堂劳育学时。"
source:
  source_id: src-sc-user-guide-2025
  source_sha256: "<64-hex>"
  page_range: [62, 65]                 # 原 PDF 1-based 页码区间
provenance:
  adapter: ustc-mineru
  tier: standard                       # 取自 MinerU 返回的 files[].parse.tier
  ocr_mode: ocr
  parsed_at: "2026-12-04T21:00:00+08:00"
  verification_level: auto_checked     # auto_checked | spot_checked | human_verified
```

**`guides/<domain>/<guide_id>.md`**（可变归纳/速查层）：
- Frontmatter 声明 `depends_on: [{doc_id, source_sha256}]`（或 `doc_id` 列表）；
- 正文对具体门槛/数字/条款使用统一引用语法 `[cite:<doc_id>#p<page>]`；
- 当上游 `doc_id` 被标为 `superseded` 或对应内容哈希变动时，`verify` 与 `digest` 自动将其标为 `stale`。

---

## 4. 统一三阶段混合提取管线（`Canonical Element IR`）

经实证对比 TextIn xParse JSON 与校内 `qwen3.8-flash-next` 后，确立**“高半衰期制度/表格/逻辑流程图为核心、跳过易腐 UI 截图、统一元素 IR 分阶段处理”**架构（`src/ustc_kb/pipeline/`）：

1. **Stage 1 · 插件化底座抽取（`pipeline/extractors.py` → `.staging/<job_id>/elements.json`）**
   - 原生数字文件（`html` 网页/公众号、`office` `.docx`/`.xlsx`、`pdf-text` 纯文本 PDF、`markdown`）：本地确定性秒解，零 API 成本；
   - 扫描/转曲/复杂表格 PDF：首选 **`textin-json`**（216 页 ~18 秒、零幻觉、自带 `Header`/`Footer`/`Title`/`Table`/`Image` 分型与多边形坐标，配合 `--source-pdf` 绑定不可变原 PDF）；无 TextIn 时无缝回退校内免费 **`openai-vlm`**（`qwen3.8-flash-next`，18 RPM 断点续传）或 **`ustc-mineru`**。
2. **Stage 2 · 确定性清洗 + 靶向 VLM 增强（`pipeline/enrich.py`）**
   - **2a 零 LLM 确定性清洗**：直接按类型剔除 `Header`/`Footer` 与非中日韩乱码噪点；清理行内中文 `$...$` LaTeX 碎片与小数/斜杠断行空格；对普通 **UI 操作截图**丢弃易腐且高噪的图内 OCR，仅保留正文操作文字与零噪锚点 `<!-- figure: 图X.X (pN) -->`（按需仍可 `ustc-kb render` 看原页）；
   - **2b 靶向 VLM（`--enrich auto`）**：仅对**制度逻辑流程图**（如项目状态/督导/审批/转诊流程图，按 `bbox` 裁剪送 `qwen3.8-flash-next` 精翻为结构化步骤）及**自动检出的极少数异常块**（艺术字封面、破损表格）调 VLM——216 页手册 VLM 调用从 216 次骤降至个位数，算力降 >95%。
3. **Stage 3 · 元素级语义编译（`pipeline/compiler.py` → `corpus/`）**
   - 按元素流识别中文结构标题（`第X章`/`（一）`/`一、`/`附件X`）精准切章，根治页中标题偏移；
   - 简单规范 HTML `<table>` 自动转紧凑 Markdown 表格，含合并单元格（`rowspan`/`colspan`）的复杂表保留干净 HTML `<table>` 并自动标 `has_complex_table: true`。
