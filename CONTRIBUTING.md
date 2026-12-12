# 参与 USTC Guidelines

## 不写代码也能贡献

- **纠错**：在 Issues 选择「纠错」，写明检索词、文档 ID、版本和 PDF 页码。区分「2025 版索引有误」和「新版规则发生变化」。
- **新版或新来源**：选择「提供来源」，提供发布单位、日期、公开链接或校内查找路径。校内材料只说明如何找到，不上传文件、截图或临时授权链接。
- **隐私或权利问题**：请私下联系维护者，不要在 Issue 或 PR 中复述个人信息。提交前检查附件、文件名、日志与提交历史。

## 内容修改

1. 先核对同一版本的原件及页码，注明适用对象。发布日期不一定是生效日；无证据请留空。不要仅为消除告警推迟 `review_by`。
2. `corpus/` 保留原文转写与 `<!-- page:26 -->` 等 PDF 页码锚点，不夹带解释。更正 OCR 后同步更新相应 `toc.json` 字数。新版本单独建来源和文档，不覆盖旧指纹。未确认公开权限前，只提交来源线索。
3. 在 `guides/` 用自己的话解释；每项规则都标 `[cite:sc-transcript-admin-2025#p26]` 这样的引用，并把相应文档加入 frontmatter 的 `depends_on`。明确版本与适用范围。
4. 在 `tests/fixtures/golden_qa/` 添加真实检索词、预期文档 ID 和能区分主题的关键词。以制度或操作指南为目标，不以题库本身为命中依据。检索回归只检查定位能力，不证明答案正确。

## 开发与提交

从公开仓库的 `main` 新建分支。根目录运行：

```sh
uv sync --locked --extra dev --extra ingest
uv run --no-sync pytest tests/test_facility.py
uv run --no-sync ustc-kb doctor --json
uv run --no-sync ustc-kb verify --json
uv run --no-sync ustc-kb check-qa --suite second-class-2025 --json
```

公开 CI 不需要密钥或原件。2025 版超过复核日期的警告会保留；请检查是否引入新的告警。`verify --fail-on-stale` 在存在待复核指南时退出 3；只有本地原件齐全时才使用 `--strict-blobs`。

日常检索不需要 `.env`。只有获准使用远程解析服务时才参考 `.env.example`；原生格式离线导入请明确使用本地适配器及 `--enrich off`。不要提交 `.env`、`.blobs/`、`.staging/`、`.cache/`、PDF、截图或无关个人资料。示例截图仅保留图号和页码，不转录学生记录、私人电话或账号。工作通讯录只保留明确为校务咨询公开的信息并标明出处。**不要把含私有资料的分支直接合并进公开仓库**；只移植经过审查的改动。

一个 PR 解决一件事。写明依据、受影响人群、验证结果及仍不确定的部分。提交原创代码即同意按项目 MIT 许可发布；第三方资料须单独说明权利边界。
