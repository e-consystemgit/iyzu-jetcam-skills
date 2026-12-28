#!/usr/bin/env python3
"""Render README.md to the user manual PDF (maintainers only; tools/ is not shipped).

Needs markdown-it-py and google-chrome. Usage: python3 tools/render_manual.py
Writes <skill-name>-user-guide.pdf next to README.md.
"""
import html, subprocess, tempfile
from pathlib import Path
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent
TITLE = 'IYZU_JetPack_Migration — user guide'
css = """
@page { size: A4; margin: 16mm 15mm 18mm 15mm; }
body { font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 10pt; line-height: 1.45; color: #1d1d1f; }
h1 { font-size: 20pt; border-bottom: 2px solid #2b5797; padding-bottom: 4pt; color: #2b5797; }
h2 { font-size: 14pt; margin-top: 18pt; color: #2b5797; border-bottom: 1px solid #c8d3e6; padding-bottom: 2pt; }
h3 { font-size: 11.5pt; margin-top: 12pt; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: 8.8pt; background: #f2f4f7; padding: 0 2px; border-radius: 2px; }
pre { background: #f2f4f7; border: 1px solid #dde2ea; padding: 7pt; font-size: 8.5pt; white-space: pre-wrap; word-break: break-all; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 9pt; }
th, td { border: 1px solid #c8d3e6; padding: 3pt 5pt; vertical-align: top; text-align: left; }
th { background: #e8eef7; }
tr { page-break-inside: avoid; }
blockquote { border-left: 3px solid #2b5797; margin: 6pt 0; padding: 2pt 10pt; color: #333; background: #f7f9fc; }
hr { border: none; border-top: 1px solid #c8d3e6; margin: 14pt 0; }
"""


def main():
    body = MarkdownIt('commonmark').enable('table').render((ROOT / 'README.md').read_text())
    pdf = ROOT / f'{ROOT.name}-user-guide.pdf'
    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / 'guide.html'
        page.write_text(f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(TITLE)}</title>'
                        f'<style>{css}</style></head><body>{body}</body></html>')
        subprocess.run(['google-chrome', '--headless=new', '--disable-gpu', '--no-sandbox', '--no-pdf-header-footer',
                        f'--print-to-pdf={pdf}', page.as_uri()], check=True, capture_output=True)
    print(pdf)


if __name__ == '__main__':
    main()
