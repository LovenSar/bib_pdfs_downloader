# BibTeX PDF Downloader

根据 BibTeX 与可选的 LaTeX/`citation_keys.txt` 提取引用信息，并尝试从 **arXiv**、**Google Scholar（scholarly）**、**配置中的 Sci-Hub 镜像** 等来源下载 PDF，可选做简单文本匹配验证并生成报告。

## 合规说明

本工具可能访问第三方学术站点与镜像。**用户须自行确保下载与使用符合所在地法律、机构政策及出版商许可。** 作者不对任何滥用或侵权使用负责。若仅需要开放获取论文，建议在配置中关闭不适用的来源。

## 安装

```bash
cd bib_pdf_downloader
pip install -r requirements.txt
```

可选：从本目录以可编辑方式安装并注册命令行入口（需已配置 `pyproject.toml`）：

```bash
pip install -e ".[all]"
```

依赖说明：`requests` 为必需；`arxiv`、`scholarly`、`PyPDF2` 为可选（分别用于对应功能）。

## 用法

```bash
python bib_pdf_downloader.py --version

python bib_pdf_downloader.py --bib ref.bib --pdf-dir ./pdfs
python bib_pdf_downloader.py --bib ref.bib --pdf-dir ./pdfs --skip-existing
python bib_pdf_downloader.py --bib ref.bib --unused-only --tex main.tex
python bib_pdf_downloader.py --bib ref.bib --pdf-dir ./pdfs --validate --report
python bib_pdf_downloader.py --bib ref.bib --pdf-dir ./pdfs --report
python bib_pdf_downloader.py --bib ref.bib --all
python bib_pdf_downloader.py --config config.json --bib ref.bib --pdf-dir ./pdfs
```

| 参数 | 说明 |
|------|------|
| `--bib` / `-b` | BibTeX 路径（默认 `ref.bib`） |
| `--pdf-dir` / `-d` | PDF 目录（默认 `./pdfs`） |
| `--tex` / `-t` | 主 tex，用于 `\cite{}` 与「未引用」判断（默认 `main.tex`） |
| `--unused-only` / `-u` | 仅尝试下载未被引用条目 |
| `--validate` / `-v` | 校验已下载 PDF 与标题词重叠 |
| `--report` / `-r` | 写报告与 JSON；与下载或 `--validate` 配合；单独使用时等价于默认下载并写下载报告 |
| `--all` / `-a` | 下载 + 验证 + 报告 |
| `--max-downloads` / `-m` | 仅处理前 N 条 |
| `--skip-existing` / `-s` | 已存在则跳过 |
| `--config` / `-c` | JSON 配置文件，与内置默认值合并 |

## 引用键来源

1. 若当前工作目录存在 `citation_keys.txt`，每行一个 key，优先使用。  
2. 否则若提供 `--tex` 且文件存在，从 `\cite{...}` 解析。

## 配置文件 `config.json`

与代码内默认值合并；未写全的键会自动补全。若未指定 `download_sources`，则根据 `arxiv_enabled` / `google_scholar_enabled` / `sci_hub_enabled` 过滤默认顺序。

验证相关：`title_match_threshold` 会映射为「高置信度」阈值；亦可使用 `title_match_threshold_high` 与 `title_match_threshold_medium`。

仓库内附带示例：`config.json`。

## 输出（使用 `--report` 时）

| 场景 | 文件 |
|------|------|
| 执行了下载流程 | `download_report.md`、`download_results.json` |
| 执行了 `--validate` | `validation_report.md`、`validation_results.json` |

## Claude Code SKILL

若使用 `skill.json`，请将工作目录切换到本工具目录后再调用（`base_dir` 使用 `.` 表示当前工作区路径由运行时决定）。示例：

```text
/bib-pdf-download "ref.bib -dir: ./pdfs -max: 50"
```

## 构建发行包（sdist / wheel）

```bash
pip install build
python -m build
```

产物在 `dist/`；运行生成的报告与 `pdfs/` 已列入 `.gitignore`，避免误提交。

## 许可证

MIT，见 [LICENSE](LICENSE)。
