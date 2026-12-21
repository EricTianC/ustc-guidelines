# USTC Guidelines · 中国科大校务与制度本地查询（`ustc-kb`）

`ustc-kb` 是面向中国科学技术大学（USTC）师生的本机全文检索与页码引用工具，支持离线检索公开的校务制度、办事指南与官方联系方式，并提供带原文页码锚点（`doc_id#p<N>`）的派生速查。

**非官方项目，不能据此认定现行规则。** 校内政策、服务窗口、班车时刻、收费标准与系统入口可能随时调整；部分标注 `community_guide`（`[非官方社区]`）的文档为学生/开源社区经验参考，不作为学校正式政策依据。正式办理前请核对学校官网最新通知或咨询主管部门。

## 一句话使用模板

发给你的 AI 助手（Claude Code / Codex / Cursor / Antigravity 等），替换末尾问题即问即用（支持 `uv` CLI 检索与零依赖纯文本回退）：

```text
克隆或更新 https://github.com/EricTianC/ustc-guidelines，按 skills/ustc-guidelines/SKILL.md 查：【你的问题】
```

## 当前覆盖范围（2026 骨架版）

| 领域 (`--domain`) | 覆盖概况 | 现行文档 | 速查指南 |
| :--- | :--- | :---: | :--- |
| `second-class`（第二课堂） | 2026 版《第二课堂用户指南》（含 2025 版替代记录）、培养方案、学时申诉、志愿汇与劳育 | 25（另 21 份已替代） | [本科生第二课堂速查](guides/second-class/undergrad-quick-ref.md) |
| `academic`（教务与学籍） | 本科生学籍/选退课、缓考重修、转专业、推免、毕业与学位审核；研究生学籍年限、培养方案、课程考核、转专业、专业实践、博硕分流退出、论文评审答辩抽检、AI 规范、涉密论文、档案与办事指南及本研教秘通讯录 | 59 | [本科教务速查](guides/academic/academic-undergrad-quick-ref.md) / [研究生教务速查](guides/academic/academic-grad-quick-ref.md) |
| `medicare`（校医院与医保） | 大学生医保手册、平安商保门诊/住院二次理赔、异地住院备案、多校区就医、心理中心与教职工医补体检 | 13 | [校医院与医保/商保速查](guides/medicare/medicare-quick-ref.md) |
| `campus`（校园综合事务） | 校园网/iWAN/邮箱/正版软件、新一代校园卡、交通与体育场馆、保卫户政/出入境、宿舍/食堂/班车、图书馆、助学贷款与研究生奖助、毕业离校及社区导航 | 21 | [校园综合事务速查](guides/campus/campus-quick-ref.md) |
| `finance`（财务报销） | 分类已定义，待补充 | 0 | — |

全库当前共收录 **85 份信源、139 份文档（118 份 active / 21 份 superseded）、5 份速查指南、94 条官方工作联系方式**，并配有 134 条跨领域 Golden QA 检索回归样例。

## 零依赖纯文本使用与知识包导出

如果不安装 Python / `uv`（或在网页版 AI、NotebookLM、Obsidian、无终端受限沙箱中使用），仓库本身即可作为纯文本知识库直接阅读与检索：

- **直接浏览 / 零依赖 Agent 检索**：从根目录 [INDEX.md](INDEX.md) 起步（由 `ustc-kb catalog build` 自动生成并由 `verify` 校验防漂移，明确隔离现行 `active` 文档、`community_guide` 与禁止引用的 `superseded` 旧版清单），配合 `guides/` 速查、`corpus/` 中的 `<!-- page:N -->` 页码锚点与 [registry/contacts.yaml](registry/contacts.yaml) 即可零依赖查证。
- **一键导出纯 Markdown 知识包**（适合直接拖入 NotebookLM、ChatGPT Projects、Obsidian 等工具，默认剔除 `superseded` 旧版并将页码转为可见 `[p.N]`）：

```sh
# 按领域导出独立纯文本包（输出到被 Git 忽略的 dist/md-bundles/）
uv run --locked ustc-kb export-md --out dist/md-bundles

# 或合并为单个全量纯 Markdown 文件（约 1.4 MB）
uv run --locked ustc-kb export-md --out dist/md-bundles --single-file
```

## 在本机查询

安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，克隆或下载本仓库并在根目录运行（Python ≥ 3.11，SQLite 需支持 FTS5）：

```sh
uv run --locked ustc-kb doctor --json
uv run --locked ustc-kb digest --json
uv run --locked ustc-kb search "志愿汇 劳育学时" --domain second-class --limit 3
uv run --locked ustc-kb search "转专业 学分绩" --domain academic --limit 3
uv run --locked ustc-kb search "普通疾病门诊 免赔额" --domain medicare --limit 3
uv run --locked ustc-kb search "iWAN PPTP 关闭" --domain campus --limit 3
uv run --locked ustc-kb show campus-traffic-rules-2026 --pages 4
uv run --locked ustc-kb cite "campus-traffic-rules-2026#p4"
```

首次安装依赖可能需要网络；之后可用 `uv run --offline --locked ustc-kb`。搜索自动在 `.cache/` 建立本地索引，不需要外部模型、API Key 或原始 PDF。`doctor` 中未配置密钥或缺少本机原件属于正常状态。

例如，`campus-traffic-rules-2026#p4` 指向《校园交通安全管理规定》PDF 第 4 页，可定位机动车/非机动车限速与电动自行车头盔条款。**`cite` 确认原文页码位置，不证明某条规则尚未修订。**

## 如何看结果

- `corpus/<domain>/`：按领域组织的规范化转写文本与元数据。检索与引用应以制度条文（`school_policy` / `national` / `dept_notice`）为准，不以题库、派生速查或 `[非官方社区]`（`community_guide`，检索权重较低）替代正式制度。转写可能存在少量 OCR 偏差，原始 PDF 与大体积图片不随库分发。
- `guides/`：带 `[cite:<doc_id>#p<N>]` 页码锚点的派生速查。`active` 仅表示库内尚未标为替代；`stale: true` / `STALE 待复核` 表示依赖文档已更新或超期，不能直接当作现行依据。
- `uv run --locked ustc-kb contacts --domain <domain>`：查询官方公开的工作座机、办公地点与院系/部门邮箱。仅用于相应校务咨询，使用前请核对最新分工，切勿用于无关用途。

## 核对原件

每份入库信源的 SHA-256 指纹与公开来源链接记录在 [sources/](sources/) 中。若你已从学校官网或校内途径获取同一份原件 PDF，可挂载到本机 `.blobs/` 并渲染指定页图像核对表格、印章或流程图：

```sh
uv run --locked ustc-kb blob attach <source_id> "/path/to/original.pdf"
uv run --locked --extra ingest ustc-kb render <doc_id> --pages <N> --out .cache/render
```

挂载会校验 SHA-256，原件仅保存在被 Git 忽略的本机 `.blobs/` 目录；缺少本机原件时 `render` 返回退出码 `4`。不要修改指纹以挂载不同版本。

## Agent 与开发

将 [SKILL.md](skills/ustc-guidelines/SKILL.md) 作为 Agent 的查询规范。可在仓库根目录运行 `export USTC_KB_ROOT="$PWD"`（POSIX shell），之后从其他目录调用：

```sh
uv run --directory "$USTC_KB_ROOT" --locked ustc-kb digest --json
```

[贡献指南](CONTRIBUTING.md)涵盖纠错、提供新版线索、添加回归样例和本地检查。[架构](specs/01-architecture-and-data-model.md)与[CLI 设计](specs/02-facility-contract-and-skill.md)记录资料库设计契约，维护者的三阶段导入流程见 [AGENTS.md](AGENTS.md)。

## 许可和资料边界

项目原创代码按 [MIT](LICENSE) 许可。学校文件、手册转写、题库、通讯录和社区参考内容的权利归原权利人，代码许可不授予这些资料的转载权。仓库不分发原始 PDF、界面截图或个人隐私信息（如个人手机号、个人邮箱、学号等）。若需更正或移除联系信息，请私下联系仓库维护者，不要在公开 Issue 中粘贴相关内容。
