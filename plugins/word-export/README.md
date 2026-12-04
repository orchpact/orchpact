# Word 导出插件

这个独立的 Python 发行包提供 `document.word.render@1`。调用时传入非空文本 `title` 与 `body`，得到一个 `Docx` 文件。插件将标题放在首段，正文按行分段。画布预览解析同一份已保存的 DOCX。

`pyproject.toml` 在 `orchpact.plugins` 组注册 `word-export`。工厂 `provide()` 声明接口、输入输出类型、影响、执行函数及可选的预览函数。该实现完全在本地运行，使用 Python 标准库生成 Office Open XML 包。

在项目根目录可单独构建 wheel：

```sh
uv build --wheel plugins/word-export --out-dir artifacts/wheels
```

将 wheel 安装到运行 Orchpact 的 Python 环境后，在报告助手所在的工作空间把资源名 `word` 绑定到 `word-export`。宿主和其他工作空间可以各自选择是否使用它。
