#!/usr/bin/env python3
"""
BibTeX PDF Downloader - 智能参考文献PDF下载器

主要功能：
1. 解析BibTeX文件，提取论文信息
2. 多源搜索下载PDF（arXiv、Google Scholar、Sci-Hub）
3. 验证PDF质量和标题匹配度
4. 生成下载报告和验证结果
5. 专门处理未被引用的参考文献

使用示例：
  python bib_pdf_downloader.py --bib ref.bib --pdf-dir ./pdfs --all
  python bib_pdf_downloader.py --bib ref.bib --unused-only
  python bib_pdf_downloader.py --bib ref.bib --validate --report
"""

__version__ = "1.0.0"

import os
import sys
import json
import re
import time
import copy
import shutil
import argparse
import hashlib
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Set
import warnings
warnings.filterwarnings('ignore')

# 尝试导入相关库
try:
    import arxiv
    ARXIV_AVAILABLE = True
except ImportError:
    ARXIV_AVAILABLE = False
    print("警告: 未安装arxiv库，将无法从arXiv下载。使用: pip install arxiv")

try:
    from scholarly import scholarly
    SCHOLARLY_AVAILABLE = True
except ImportError:
    SCHOLARLY_AVAILABLE = False
    print("警告: 未安装scholarly库，将无法从Google Scholar下载。使用: pip install scholarly")

try:
    import PyPDF2
    PDF_AVAILABLE = True
except ImportError:
    PDF_AVAILABLE = False
    print("警告: 未安装PyPDF2库，PDF验证功能受限。使用: pip install PyPDF2")

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False
    print("错误: 未安装requests库，无法下载PDF。使用: pip install requests")
    sys.exit(1)


def _default_download_config() -> Dict:
    return {
        'max_retries': 3,
        'retry_delay': 2,
        'request_timeout': 30,
        'min_file_size_kb': 10,
        'download_sources': ['arxiv', 'google_scholar', 'sci_hub'],
        'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'sci_hub_domains': [
            'https://sci-hub.ren/',
            'https://sci-hub.se/',
            'https://sci-hub.st/'
        ],
        'arxiv_enabled': True,
        'google_scholar_enabled': True,
        'sci_hub_enabled': True,
        'title_match_threshold_high': 0.6,
        'title_match_threshold_medium': 0.3,
    }


def merge_download_config(user: Optional[Dict]) -> Dict:
    """合并用户配置与默认值；未指定 download_sources 时按各源开关过滤。"""
    base = copy.deepcopy(_default_download_config())
    if not user:
        return base
    merged = copy.deepcopy(base)
    merged.update(user)
    if user and user.get('title_match_threshold') is not None and user.get('title_match_threshold_high') is None:
        merged['title_match_threshold_high'] = float(user['title_match_threshold'])
    if 'download_sources' not in user:
        sources = list(base['download_sources'])
        if merged.get('arxiv_enabled') is False:
            sources = [s for s in sources if s != 'arxiv']
        if merged.get('google_scholar_enabled') is False:
            sources = [s for s in sources if s != 'google_scholar']
        if merged.get('sci_hub_enabled') is False:
            sources = [s for s in sources if s != 'sci_hub']
        merged['download_sources'] = sources if sources else ['arxiv']
    return merged


def _validation_thresholds(cfg: Dict) -> Tuple[float, float]:
    """返回 (高置信度阈值, 中置信度下限)。"""
    high = float(cfg.get('title_match_threshold_high', cfg.get('title_match_threshold', 0.6)))
    med = float(cfg.get('title_match_threshold_medium', 0.3))
    return high, med


class BibTeXParser:
    """BibTeX文件解析器"""

    def __init__(self, bib_file: str):
        self.bib_file = bib_file
        self.entries = {}

    def parse(self) -> Dict:
        """解析BibTeX文件，返回键到条目的映射"""
        with open(self.bib_file, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        entries_text = self._split_entries(content)

        for entry_text in entries_text:
            entry = self._parse_entry(entry_text)
            if entry:
                self.entries[entry['key']] = entry

        return self.entries

    def _split_entries(self, content: str) -> List[str]:
        """将BibTeX内容分割成单独的条目"""
        entries = []
        current_entry = []
        in_entry = False
        brace_level = 0

        for line in content.split('\n'):
            line_stripped = line.strip()
            if line_stripped.startswith('@'):
                if current_entry and in_entry and brace_level == 0:
                    entries.append('\n'.join(current_entry))
                    current_entry = []
                current_entry.append(line)
                in_entry = True
                brace_level += line.count('{') - line.count('}')
            elif in_entry:
                current_entry.append(line)
                brace_level += line.count('{') - line.count('}')
                if brace_level <= 0:
                    in_entry = False
                    if current_entry:
                        entries.append('\n'.join(current_entry))
                        current_entry = []

        if current_entry:
            entries.append('\n'.join(current_entry))

        return entries

    def _parse_entry(self, entry_text: str) -> Optional[Dict]:
        """解析单个BibTeX条目"""
        # 提取键
        key_match = re.search(r'@\w+\{([^,]+),', entry_text)
        if not key_match:
            return None

        key = key_match.group(1).strip()

        # 提取标题
        title_match = re.search(r'title\s*=\s*\{([^}]+)\}', entry_text, re.IGNORECASE)
        title = title_match.group(1) if title_match else ''

        # 提取作者
        author_match = re.search(r'author\s*=\s*\{([^}]+)\}', entry_text, re.IGNORECASE)
        author = author_match.group(1) if author_match else ''

        # 提取年份
        year_match = re.search(r'year\s*=\s*\{?(\d{4})\}?', entry_text)
        year = year_match.group(1) if year_match else ''

        # 提取DOI
        doi_match = re.search(r'doi\s*=\s*\{([^}]+)\}', entry_text, re.IGNORECASE)
        doi = doi_match.group(1) if doi_match else ''

        # 提取期刊/会议
        journal_match = re.search(r'journal\s*=\s*\{([^}]+)\}', entry_text, re.IGNORECASE)
        if journal_match:
            venue = journal_match.group(1)
        else:
            booktitle_match = re.search(r'booktitle\s*=\s*\{([^}]+)\}', entry_text, re.IGNORECASE)
            venue = booktitle_match.group(1) if booktitle_match else ''

        # 清理标题（用于搜索）
        clean_title = self._clean_text(title)

        return {
            'key': key,
            'title': title,
            'clean_title': clean_title,
            'author': author,
            'year': year,
            'doi': doi,
            'venue': venue,
            'full_text': entry_text
        }

    def _clean_text(self, text: str) -> str:
        """清理文本：移除特殊字符，转为小写"""
        if not text:
            return ''

        # 移除LaTeX命令
        text = re.sub(r'\\[a-zA-Z]+\{', '', text)
        text = re.sub(r'[{}]', '', text)

        # 移除特殊字符
        text = re.sub(r'[^\w\s]', ' ', text)

        # 合并多个空格，转为小写
        text = re.sub(r'\s+', ' ', text).strip().lower()

        return text

    def get_citation_keys(self, tex_file: Optional[str] = None) -> Set[str]:
        """获取被引用的键（从LaTeX文件或citation_keys.txt）"""
        cited_keys = set()

        # 首先尝试citation_keys.txt
        citation_keys_file = 'citation_keys.txt'
        if os.path.exists(citation_keys_file):
            with open(citation_keys_file, 'r') as f:
                cited_keys = {line.strip() for line in f if line.strip()}

        # 如果为空且提供了tex文件，从tex文件中提取
        if not cited_keys and tex_file and os.path.exists(tex_file):
            with open(tex_file, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()

            # 提取\cite{}中的键
            matches = re.findall(r'\\cite\{([^}]+)\}', content)
            for match in matches:
                keys = {k.strip() for k in match.split(',')}
                cited_keys.update(keys)

        return cited_keys


class PDFDownloader:
    """PDF下载器"""

    def __init__(self, bib_file: str, pdf_dir: str, config: Optional[Dict] = None):
        self.bib_file = bib_file
        self.pdf_dir = Path(pdf_dir)
        self.pdf_dir.mkdir(parents=True, exist_ok=True)

        self.config = merge_download_config(config)
        self.parser = BibTeXParser(bib_file)
        self.entries = self.parser.parse()

        # 下载统计
        self.stats = {
            'total': len(self.entries),
            'success': 0,
            'failed': 0,
            'skipped': 0,
            'existing': 0
        }

    def download_all(self, skip_existing: bool = True, max_downloads: Optional[int] = None) -> Dict:
        """下载所有参考文献PDF"""
        print(f"[INFO] 解析BibTeX文件: {self.bib_file} ({len(self.entries)}条目)")

        keys_to_download = list(self.entries.keys())
        if max_downloads:
            keys_to_download = keys_to_download[:max_downloads]

        print(f"[DOWNLOAD] 开始下载{len(keys_to_download)}个PDF...")

        for i, key in enumerate(keys_to_download, 1):
            entry = self.entries[key]
            print(f"\n[{i}/{len(keys_to_download)}] {key}")

            # 检查文件是否已存在
            pdf_path = self._find_existing_pdf(key)
            if pdf_path and skip_existing:
                print(f"  已存在: {pdf_path.name}")
                self.stats['existing'] += 1
                self.stats['skipped'] += 1
                continue

            # 下载PDF
            success = self._download_entry(entry, key)
            if success:
                self.stats['success'] += 1
            else:
                self.stats['failed'] += 1

            # 避免请求过快
            if i < len(keys_to_download):
                time.sleep(self.config['retry_delay'])

        return self.stats

    def download_unused(self, tex_file: Optional[str] = None, skip_existing: bool = True) -> Dict:
        """下载未被引用的参考文献PDF"""
        cited_keys = self.parser.get_citation_keys(tex_file)
        all_keys = set(self.entries.keys())
        unused_keys = all_keys - cited_keys

        print(f"[INFO] 总参考文献: {len(all_keys)}")
        print(f"[CITE] 被引用: {len(cited_keys)}")
        print(f"[UNUSED] 未被引用: {len(unused_keys)}")

        if not unused_keys:
            print("[OK] 所有参考文献都已被引用")
            return self.stats

        print(f"[DOWNLOAD] 开始下载{len(unused_keys)}个未被引用PDF...")

        for i, key in enumerate(unused_keys, 1):
            entry = self.entries[key]
            print(f"\n[{i}/{len(unused_keys)}] {key} (未被引用)")

            # 检查文件是否已存在
            pdf_path = self._find_existing_pdf(key)
            if pdf_path and skip_existing:
                print(f"  已存在: {pdf_path.name}")
                self.stats['existing'] += 1
                self.stats['skipped'] += 1
                continue

            # 下载PDF
            success = self._download_entry(entry, key)
            if success:
                self.stats['success'] += 1
            else:
                self.stats['failed'] += 1

            # 避免请求过快
            if i < len(unused_keys):
                time.sleep(self.config['retry_delay'])

        return self.stats

    def _find_existing_pdf(self, key: str) -> Optional[Path]:
        """查找已存在的PDF文件"""
        key_lower = key.lower()
        key_clean = key_lower.replace('_', '').replace('-', '')

        # 直接匹配
        for ext in ['.pdf', '.PDF']:
            pdf_path = self.pdf_dir / f"{key}{ext}"
            if pdf_path.exists():
                return pdf_path

        # 模糊匹配（在文件名中包含key）
        for pdf_file in self.pdf_dir.glob('*.pdf'):
            pdf_name = pdf_file.stem.lower()
            pdf_clean = pdf_name.replace('_', '').replace('-', '')

            if key_clean in pdf_clean or pdf_clean in key_clean:
                return pdf_file

        return None

    def _download_entry(self, entry: Dict, key: str) -> bool:
        """下载单个条目的PDF"""
        title = entry['title']
        clean_title = entry['clean_title']
        year = entry['year']
        doi = entry['doi']

        print(f"  标题: {title[:80]}..." if len(title) > 80 else f"  标题: {title}")

        # 尝试各个下载源
        sources = self.config['download_sources']

        for source in sources:
            if source == 'arxiv' and ARXIV_AVAILABLE:
                pdf_url = self._try_arxiv(clean_title, year)
            elif source == 'google_scholar' and SCHOLARLY_AVAILABLE:
                pdf_url = self._try_google_scholar(clean_title, entry['author'], year)
            elif source == 'sci_hub' and REQUESTS_AVAILABLE:
                pdf_url = self._try_sci_hub(doi, clean_title)
            else:
                continue

            if pdf_url:
                # 确定保存路径
                save_path = self.pdf_dir / f"{key}.pdf"

                # 下载PDF
                if self._download_pdf(pdf_url, save_path, key):
                    return True

        print(f"  [ERROR] 所有源都失败")
        return False

    def _try_arxiv(self, title: str, year: str) -> Optional[str]:
        """尝试从arXiv下载"""
        if not ARXIV_AVAILABLE:
            return None

        try:
            # 在标题中搜索arXiv ID
            arxiv_id_match = re.search(r'(\d{4}\.\d{4,5})', title)
            if arxiv_id_match:
                arxiv_id = arxiv_id_match.group(1)
                return f"https://arxiv.org/pdf/{arxiv_id}.pdf"

            # 搜索arXiv
            search = arxiv.Search(
                query=title,
                max_results=1,
                sort_by=arxiv.SortCriterion.Relevance
            )

            for result in search.results():
                return result.pdf_url

        except Exception as e:
            print(f"  arXiv搜索错误: {e}")

        return None

    def _try_google_scholar(self, title: str, author: str, year: str) -> Optional[str]:
        """尝试从Google Scholar获取PDF链接"""
        if not SCHOLARLY_AVAILABLE:
            return None

        try:
            search_query = f"{title} {author} {year}"
            search_results = scholarly.search_pubs(search_query)

            first_result = next(search_results, None)
            if first_result:
                filled_result = scholarly.fill(first_result)
                if 'eprint_url' in filled_result and filled_result['eprint_url']:
                    url = filled_result['eprint_url']
                    if '.pdf' in url.lower():
                        return url

        except Exception as e:
            print(f"  Google Scholar搜索错误: {e}")

        return None

    def _try_sci_hub(self, doi: str, title: str) -> Optional[str]:
        """尝试从Sci-Hub获取PDF"""
        if not REQUESTS_AVAILABLE:
            return None

        import requests

        # 如果没有DOI，使用标题搜索
        search_term = doi if doi else title

        headers = {
            'User-Agent': self.config['user_agent']
        }

        for domain in self.config['sci_hub_domains']:
            try:
                url = domain + search_term
                response = requests.get(url, headers=headers, timeout=self.config['request_timeout'], allow_redirects=True)

                if response.status_code == 200:
                    content = response.text

                    # 查找PDF链接
                    pdf_patterns = [
                        r'src=["\']([^"\']+\.pdf)["\']',
                        r'href=["\']([^"\']+\.pdf)["\']',
                        r'location\.href=["\']([^"\']+\.pdf)["\']',
                    ]

                    for pattern in pdf_patterns:
                        matches = re.findall(pattern, content, re.IGNORECASE)
                        for match in matches:
                            if match.startswith('//'):
                                return 'https:' + match
                            elif match.startswith('/'):
                                return domain.rstrip('/') + match
                            elif match.startswith('http'):
                                return match

            except Exception as e:
                print(f"  Sci-Hub请求错误 ({domain}): {e}")
                continue

        return None

    def _download_pdf(self, url: str, save_path: Path, key: str) -> bool:
        """下载PDF文件"""
        import requests

        headers = {
            'User-Agent': self.config['user_agent'],
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        }

        try:
            print(f"  下载: {url[:80]}..." if len(url) > 80 else f"  下载: {url}")

            response = requests.get(url, headers=headers, timeout=self.config['request_timeout'], allow_redirects=True)

            if response.status_code == 200:
                content_type = response.headers.get('content-type', '').lower()
                content_length = len(response.content)

                if 'application/pdf' in content_type or url.lower().endswith('.pdf'):
                    if content_length > self.config['min_file_size_kb'] * 1024:
                        with open(save_path, 'wb') as f:
                            f.write(response.content)

                        file_size_kb = content_length // 1024
                        print(f"  [OK] 下载成功: {file_size_kb} KB")
                        return True
                    else:
                        print(f"  [ERROR] 文件太小，可能是错误页面: {content_length} bytes")
                        if save_path.exists():
                            save_path.unlink()
                else:
                    print(f"  [ERROR] 不是PDF文件: {content_type}")
            else:
                print(f"  [ERROR] HTTP错误: {response.status_code}")

        except Exception as e:
            print(f"  [ERROR] 下载错误: {e}")

        return False


class PDFValidator:
    """PDF验证器"""

    def __init__(self, bib_file: str, pdf_dir: str, config: Optional[Dict] = None):
        self.bib_file = bib_file
        self.pdf_dir = Path(pdf_dir)
        self.config = merge_download_config(config)
        self.parser = BibTeXParser(bib_file)
        self.entries = self.parser.parse()

    def validate_all(self, tex_file: Optional[str] = None) -> Dict:
        """验证所有PDF文件"""
        print("[CHECK] 验证PDF文件...")

        cited_keys = self.parser.get_citation_keys(tex_file)
        all_keys = set(self.entries.keys())

        results = {
            'total': len(all_keys),
            'cited': len(cited_keys),
            'unused': len(all_keys - cited_keys),
            'found': 0,
            'missing': 0,
            'high_confidence': 0,
            'medium_confidence': 0,
            'low_confidence': 0,
            'details': []
        }

        print(f"[INFO] 总参考文献: {results['total']}")
        print(f"[CITE] 被引用: {results['cited']}")
        print(f"[UNUSED] 未被引用: {results['unused']}")

        for key in all_keys:
            entry = self.entries[key]
            is_cited = key in cited_keys

            # 查找PDF文件
            pdf_path = self._find_pdf_file(key)

            if pdf_path and pdf_path.exists():
                # 验证PDF
                validation = self._validate_pdf(pdf_path, entry)
                validation['key'] = key
                validation['cited'] = is_cited
                validation['pdf_path'] = str(pdf_path)

                results['details'].append(validation)
                results['found'] += 1

                # 统计置信度
                if validation['confidence'] == 'high':
                    results['high_confidence'] += 1
                elif validation['confidence'] == 'medium':
                    results['medium_confidence'] += 1
                else:
                    results['low_confidence'] += 1

                status = "[OK]" if validation['confidence'] == 'high' else "[WARN]"
                print(f"{status} {key}: {validation['title_match']}, {validation['confidence']}置信度")
            else:
                results['missing'] += 1
                print(f"[ERROR] {key}: 未找到PDF文件")

        return results

    def _find_pdf_file(self, key: str) -> Optional[Path]:
        """查找PDF文件"""
        key_lower = key.lower()
        key_clean = key_lower.replace('_', '').replace('-', '')

        # 直接匹配
        pdf_path = self.pdf_dir / f"{key}.pdf"
        if pdf_path.exists():
            return pdf_path

        # 模糊匹配
        for pdf_file in self.pdf_dir.glob('*.pdf'):
            pdf_name = pdf_file.stem.lower()
            pdf_clean = pdf_name.replace('_', '').replace('-', '')

            if key_clean in pdf_clean or pdf_clean in key_clean:
                return pdf_file

        return None

    def _validate_pdf(self, pdf_path: Path, entry: Dict) -> Dict:
        """验证单个PDF文件"""
        result = {
            'file_size_kb': pdf_path.stat().st_size // 1024,
            'valid_pdf': False,
            'title_match': False,
            'confidence': 'low',
            'pages': 0
        }

        # 检查PDF是否有效
        if PDF_AVAILABLE:
            try:
                with open(pdf_path, 'rb') as f:
                    reader = PyPDF2.PdfReader(f)
                    result['pages'] = len(reader.pages)
                    result['valid_pdf'] = True

                    # 提取文本检查标题匹配
                    if result['pages'] > 0:
                        text = ''
                        for i in range(min(3, result['pages'])):
                            page = reader.pages[i]
                            text += page.extract_text() + '\n'

                        text_lower = text.lower()
                        title_lower = entry['clean_title']

                        # 检查标题关键词匹配
                        title_words = [w for w in title_lower.split() if len(w) > 3]
                        if title_words:
                            matched_words = [w for w in title_words if w in text_lower]
                            match_ratio = len(matched_words) / len(title_words)

                            th_high, th_med = _validation_thresholds(self.config)
                            result['title_match'] = match_ratio >= th_med

                            if match_ratio >= th_high:
                                result['confidence'] = 'high'
                            elif match_ratio >= th_med:
                                result['confidence'] = 'medium'
                            else:
                                result['confidence'] = 'low'

            except Exception as e:
                result['error'] = str(e)

        return result


class ReportGenerator:
    """报告生成器"""

    @staticmethod
    def generate_download_report(stats: Dict, bib_file: str, pdf_dir: str) -> str:
        """生成下载报告"""
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")

        report = f"""# PDF下载报告

## 基本信息
- **BibTeX文件**: {bib_file}
- **PDF目录**: {pdf_dir}
- **生成时间**: {timestamp}

## 下载统计
- **总参考文献**: {stats.get('total', 0)}
- **下载成功**: {stats.get('success', 0)}
- **下载失败**: {stats.get('failed', 0)}
- **已存在跳过**: {stats.get('existing', 0)}
- **总计跳过**: {stats.get('skipped', 0)}

## 成功率
成功率: {(stats.get('success', 0) / max(1, stats.get('total', 1)) * 100):.1f}%

## 建议
"""

        if stats.get('failed', 0) > 0:
            report += "- 部分PDF下载失败，请检查网络连接或手动下载\n"

        if stats.get('success', 0) == stats.get('total', 0):
            report += "- [OK] 所有参考文献PDF都已成功下载或已存在\n"

        return report

    @staticmethod
    def generate_validation_report(validation_results: Dict, bib_file: str, pdf_dir: str) -> str:
        """生成验证报告"""
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")

        total = validation_results.get('total', 0)
        found = validation_results.get('found', 0)
        missing = validation_results.get('missing', 0)
        high = validation_results.get('high_confidence', 0)
        medium = validation_results.get('medium_confidence', 0)
        low = validation_results.get('low_confidence', 0)

        report = f"""# PDF验证报告

## 基本信息
- **BibTeX文件**: {bib_file}
- **PDF目录**: {pdf_dir}
- **生成时间**: {timestamp}

## 总体统计
- **总参考文献**: {total}
- **被引用文献**: {validation_results.get('cited', 0)}
- **未被引用文献**: {validation_results.get('unused', 0)}
- **找到PDF**: {found}
- **缺失PDF**: {missing}

## 匹配质量
- **高置信度匹配**: {high} ({(high/max(1, found)*100):.1f}%)
- **中置信度匹配**: {medium} ({(medium/max(1, found)*100):.1f}%)
- **低置信度匹配**: {low} ({(low/max(1, found)*100):.1f}%)

## 详细结果
| 键 | 是否被引用 | PDF文件 | 文件大小 | 页数 | 标题匹配 | 置信度 |
|----|------------|---------|----------|------|----------|--------|
"""

        for detail in validation_results.get('details', []):
            key = detail.get('key', '')
            cited = "是" if detail.get('cited') else "否"
            pdf_path = Path(detail.get('pdf_path', '')).name
            file_size = f"{detail.get('file_size_kb', 0)} KB"
            pages = detail.get('pages', 0)
            title_match = "匹配" if detail.get('title_match') else "不匹配"
            confidence_map = {'high': '高', 'medium': '中', 'low': '低'}
            confidence = confidence_map.get(detail.get('confidence', 'low'), '低')

            report += f"| `{key}` | {cited} | {pdf_path} | {file_size} | {pages} | {title_match} | {confidence} |\n"

        # 缺失的参考文献
        if missing > 0:
            report += f"\n## 缺失的PDF文件\n"
            report += f"共有 {missing} 个参考文献缺少PDF文件。\n"

        # 建议
        report += f"\n## 建议\n"

        if missing > 0:
            report += f"- [WARN] 有 {missing} 个参考文献缺少PDF文件，建议手动下载\n"

        if low > 0:
            report += f"- [WARN] 有 {low} 个PDF匹配置信度低，建议检查文件是否正确\n"

        if medium > 0:
            report += f"- [NOTE] 有 {medium} 个PDF匹配置信度中等，建议人工确认\n"

        if high == found and missing == 0:
            report += f"- [OK] 所有PDF文件都已找到且匹配质量高\n"

        return report

    @staticmethod
    def save_report(report: str, filename: str):
        """保存报告到文件"""
        with open(filename, 'w', encoding='utf-8') as f:
            f.write(report)
        print(f"[FILE] 报告已保存: {filename}")


def main():
    parser = argparse.ArgumentParser(
        description='BibTeX PDF下载器 - 智能参考文献PDF下载工具',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python bib_pdf_downloader.py --bib ref.bib --pdf-dir ./pdfs --all
  python bib_pdf_downloader.py --bib ref.bib --unused-only
  python bib_pdf_downloader.py --bib ref.bib --validate --report
  python bib_pdf_downloader.py --bib ref.bib --max-downloads 20 --skip-existing
        """
    )

    # 主要参数
    parser.add_argument('--bib', '-b', default='ref.bib', help='BibTeX文件路径 (默认: ref.bib)')
    parser.add_argument('--pdf-dir', '-d', default='./pdfs', help='PDF存储目录 (默认: ./pdfs)')
    parser.add_argument('--tex', '-t', default='main.tex', help='LaTeX主文件路径 (默认: main.tex)')

    # 功能选择
    parser.add_argument('--all', '-a', action='store_true', help='执行完整流程 (下载+验证+报告)')
    parser.add_argument('--download', action='store_true', help='下载参考文献PDF')
    parser.add_argument('--unused-only', '-u', action='store_true', help='只下载未被引用的参考文献')
    parser.add_argument('--validate', '-v', action='store_true', help='验证PDF质量')
    parser.add_argument('--report', '-r', action='store_true', help='生成报告')

    # 下载选项
    parser.add_argument('--max-downloads', '-m', type=int, help='最大下载数量')
    parser.add_argument('--skip-existing', '-s', action='store_true', help='跳过已存在的PDF文件')

    # 其他选项
    parser.add_argument('--config', '-c', help='配置文件路径')
    parser.add_argument('--verbose', action='store_true', help='详细输出模式')
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')

    args = parser.parse_args()

    # 打印标题
    print("=" * 60)
    print("BibTeX PDF下载器")
    print("=" * 60)

    # 检查必要库
    if not REQUESTS_AVAILABLE:
        print("错误: 需要requests库。使用: pip install requests")
        sys.exit(1)

    # 如果指定了--all，执行完整流程
    if args.all:
        args.download = True
        args.validate = True
        args.report = True

    # 未指定下载/未引用/验证时默认下载；单独使用 --report 仍会先执行默认下载并写下载报告
    if not (args.download or args.unused_only or args.validate):
        args.download = True

    # 加载配置（不完整或错误的键由 merge_download_config 补全）
    config = None
    if args.config and os.path.exists(args.config):
        try:
            with open(args.config, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
            config = loaded if isinstance(loaded, dict) else None
            print(f"[CONFIG] 加载配置文件: {args.config}")
        except Exception as e:
            print(f"[WARN] 配置文件错误: {e}")
            config = None

    # 执行下载
    download_stats = {}
    if args.download or args.unused_only:
        downloader = PDFDownloader(args.bib, args.pdf_dir, config)

        if args.unused_only:
            print("\n[UNUSED] 下载未被引用的参考文献PDF...")
            download_stats = downloader.download_unused(args.tex, args.skip_existing)
        else:
            print("\n[DOWNLOAD] 下载所有参考文献PDF...")
            download_stats = downloader.download_all(args.skip_existing, args.max_downloads)

        # 打印下载统计
        print("\n" + "=" * 40)
        print("下载统计:")
        print(f"  总参考文献: {download_stats.get('total', 0)}")
        print(f"  下载成功: {download_stats.get('success', 0)}")
        print(f"  下载失败: {download_stats.get('failed', 0)}")
        print(f"  已存在跳过: {download_stats.get('existing', 0)}")
        print(f"  总计跳过: {download_stats.get('skipped', 0)}")

        # 生成下载报告
        if args.report:
            report = ReportGenerator.generate_download_report(download_stats, args.bib, args.pdf_dir)
            ReportGenerator.save_report(report, 'download_report.md')
            try:
                with open('download_results.json', 'w', encoding='utf-8') as jf:
                    json.dump(download_stats, jf, ensure_ascii=False, indent=2)
                print("[FILE] 结果已保存: download_results.json")
            except OSError as e:
                print(f"[WARN] 无法写入 download_results.json: {e}")

    # 执行验证
    validation_results = {}
    if args.validate:
        print("\n[CHECK] 验证PDF质量...")
        validator = PDFValidator(args.bib, args.pdf_dir, config)
        validation_results = validator.validate_all(args.tex)

        # 打印验证统计
        print("\n" + "=" * 40)
        print("验证统计:")
        print(f"  总参考文献: {validation_results.get('total', 0)}")
        print(f"  找到PDF: {validation_results.get('found', 0)}")
        print(f"  缺失PDF: {validation_results.get('missing', 0)}")
        print(f"  高置信度: {validation_results.get('high_confidence', 0)}")
        print(f"  中置信度: {validation_results.get('medium_confidence', 0)}")
        print(f"  低置信度: {validation_results.get('low_confidence', 0)}")

        # 生成验证报告
        if args.report:
            report = ReportGenerator.generate_validation_report(validation_results, args.bib, args.pdf_dir)
            ReportGenerator.save_report(report, 'validation_report.md')
            try:
                with open('validation_results.json', 'w', encoding='utf-8') as jf:
                    json.dump(validation_results, jf, ensure_ascii=False, indent=2)
                print("[FILE] 结果已保存: validation_results.json")
            except OSError as e:
                print(f"[WARN] 无法写入 validation_results.json: {e}")

    print("\n" + "=" * 60)
    print("[OK] 操作完成!")
    print("=" * 60)


if __name__ == '__main__':
    main()