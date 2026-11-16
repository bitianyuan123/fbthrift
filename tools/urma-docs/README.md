# 当前开发文档的离线渲染

`render.py` 只读取 `docs/urma/` 的八份当前 Markdown 文档，生成一本可浏览的 HTML。
Markdown 是唯一需要提交的文档源；HTML、图形和校验记录默认写到 `/tmp/fbthrift-urma-docs`。

先在构建环境准备 Python `Markdown`、`Playwright` 及其 Chromium 浏览器。
Mermaid 使用已经下载到本地的浏览器 bundle，例如官方 `mermaid` npm 包中的
`dist/mermaid.min.js`；工具本身不安装依赖、不下载脚本，也不访问外部链接。

```bash
python3 -B tools/urma-docs/render.py \
  --mermaid-js /path/to/mermaid.min.js \
  --output /tmp/fbthrift-urma-docs
```

输出包括：

| 产物 | 内容 |
|---|---|
| `index.html` | 合并文档，包含目录与内嵌 SVG |
| `diagrams/*.mmd`、`*.svg` | 从当前 Markdown 提取的图源与渲染结果 |
| `validation.json` | 文档哈希、文件/行号检查、图形和浏览器校验 |
| `preview.png`、`*-diagram.png` | 首页及架构/传输图预览 |
| `sources/*.html` | 带 `#L数字` 定位的源码阅读副本；只为带行号链接生成 |

生成结果目录需要与其中的 `sources/` 一起保留。普通源码链接指向工作副本的绝对
文件地址；本地源码修改后重新渲染。外部库固定版本链接保持原 URL，离线校验不证明其可达。

没有新增/修改 Mermaid 图时，可以不传 `--mermaid-js`，复用同一个输出目录中与图源完全
一致的 SVG。输出目录为空或图源有变更时必须传 bundle，工具不会用旧图掩盖变化。

校验在 Markdown 转换后读取实际 HTML 链接，代码块中的伪代码不会被误识别为文件链接。
跨文档锚点改写到对应章节；源码 `#L12`、`#L12-L20`、`:12` 会校验行号并生成可定位页面。
文件缺失、行号越界、图语法错误、内部锚点丢失、图片或浏览器错误均使进程返回非零。
