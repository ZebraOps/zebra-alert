# Contributing

贡献总纲（行为准则、PR 流程、提交规范、多仓协作约定、许可）见：

- https://github.com/ZebraOps/zebraops/blob/main/CONTRIBUTING.md
- 行为准则：https://github.com/ZebraOps/zebraops/blob/main/CODE_OF_CONDUCT.md

## 本仓库约定

- 从最新 `main` 开分支；提交信息用 Conventional Commits：`type(scope): 简述`
- 提交前必须通过：`uv sync && uv run pytest`
- 改了用户可感知的行为，在 `CHANGELOG.md` 的 `[Unreleased]` 加一条
- 本仓库是微服务/前端之一，改接口/配置/权限点请遵守平台的多仓协作约定（见总纲）

参与即表示遵守平台的 Code of Conduct。
