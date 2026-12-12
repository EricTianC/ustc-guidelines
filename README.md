# USTC Guidelines · 中国科大第二课堂制度查询

不知道去哪里查学时申诉、志愿汇同步或星级折算？`ustc-kb` 支持在本机全文检索《第二课堂用户指南》（2025 版），按页阅读转写文本并引用 PDF 页码。也可以直接阅读[本科生高频规则速查](guides/second-class/undergrad-quick-ref.md)。

**非官方项目，不能据此认定现行规则。** [学校于 2026 年 8 月公布了平台升级和手册改版的消息](https://news.ustc.edu.cn/info/1055/96045.htm)。本版尚未与新版逐条核对，尤其不要照搬旧界面、申诉期限或推免条件。办理前请查最新版或咨询学校。

## 在本机查询

安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，用 GitHub 的 **Code** 菜单克隆或下载解压本仓库，在仓库根目录运行（Python ≥ 3.11，SQLite 需支持 FTS5）：

```sh
uv run --locked ustc-kb doctor --json
uv run --locked ustc-kb search "志愿汇 劳育学时" --limit 3
uv run --locked ustc-kb search "学时申诉" --domain second-class
uv run --locked ustc-kb show sc-transcript-admin-2025 --pages 25-26
uv run --locked ustc-kb cite "sc-transcript-admin-2025#p26"
```

首次安装依赖可能需要网络；之后可用 `uv run --offline --locked ustc-kb`。搜索自动在 `.cache/` 建立本地索引，不需要模型、API Key 或 PDF。`doctor` 中未配置密钥、没有本地原件是正常状态。

例如，`sc-transcript-admin-2025#p26` 指向手册 PDF 第 26 页，可以在那里查找公示、异议和免修。**`cite` 确认页码位置，不证明某条规则仍有效。**

## 如何看结果

- [第二课堂语料](corpus/second-class/)：一本 216 页手册拆成 23 个逻辑文档，包括制度、操作指南、工作通讯录、题库及参考答案。转写可能存在 OCR 错误，图片未随库分发。咨询以制度条文为依据，不以题库代替制度。其他领域仅有分类定义。
- `guides/`：带页码引用的派生速查。`active` 只表示尚未在库内标为替代；`stale: true` / `STALE 待复核` 表示不能直接当作现行依据。`digest --json` 可查看指南的复核原因。
- `uv run --locked ustc-kb contacts --domain second-class`：查询手册列出的工作联系方式。仅用于相应校务咨询，使用前请核对最新分工，不用于群发或其他无关用途。

## 核对原件

2025 版第 67 页给出的途径是登录青春科大小程序，进入「用户指南」。该入口可能只提供新版。[学院公开页面](https://sme.ustc.edu.cn/2024/1210/c31022a664555/page.htm)提供部分制度及 **2024 版**手册，不能替代 2025 版原件。未找到与[本版指纹](sources/src-sc-user-guide-2025.yaml)匹配的公开下载链接。

若你有权使用同一份 PDF，把下面的路径替换为自己的文件路径：

```sh
uv run --locked ustc-kb blob attach src-sc-user-guide-2025 "/path/to/guide-2025.pdf"
uv run --locked --extra ingest ustc-kb render sc-transcript-admin-2025 --pages 26 --out .cache/render
```

挂载会校验 SHA-256，原件只保存在本机 `.blobs/`；`render` 生成原页图片，便于核对表格、数字和截图。缺少原件时 `render` 返回 4。不要改指纹来挂载不同版本。

## Agent 与开发

将 [SKILL.md](skills/ustc-guidelines/SKILL.md) 作为 Agent 的查询说明。可在仓库根目录运行 `export USTC_KB_ROOT="$PWD"`（POSIX shell），之后从其他目录调用：

```sh
uv run --directory "$USTC_KB_ROOT" --locked ustc-kb digest --json
```

[贡献指南](CONTRIBUTING.md)涵盖纠错、提供新版线索、添加回归样例和本地检查。[架构](specs/01-architecture-and-data-model.md)与[CLI 设计](specs/02-facility-contract-and-skill.md)记录完整资料库的设计，不代表公开版已分发这些资料。维护者的导入流程见 [AGENTS.md](AGENTS.md)。

## 许可和资料边界

项目原创代码按 [MIT](LICENSE) 许可。学校文件、手册转写、题库、通讯录和其他第三方内容的权利归原权利人，代码许可不授予这些资料的转载权。仓库不分发原始 PDF、界面截图或从示例截图识别出的个人资料。若需更正或移除联系信息，请私下联系仓库维护者，不要在公开 Issue 中粘贴相关内容。
