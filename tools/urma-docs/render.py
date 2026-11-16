#!/usr/bin/env python3
"""Render the eight current URMA documents and validate their local links offline."""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
from html.parser import HTMLParser
import json
import mimetypes
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

REPOSITORY = Path(__file__).resolve().parents[2]
DOCS = ('README.md', 'architecture.md', 'transport-design.md',
        'change-analysis.md', 'performance.md', 'developer-guide.md',
        'configuration.md', 'testing.md')
CSS = """
:root{font-family:'Noto Sans CJK SC',system-ui,sans-serif;color:#172b3a;background:#f3f5f7;line-height:1.8}
*{box-sizing:border-box}body{margin:0}a{color:#185ea4;overflow-wrap:anywhere}
aside{position:fixed;width:250px;height:100vh;overflow:auto;padding:24px;background:#122d40;color:white}
aside a{display:block;color:#e1edf5;padding:12px 0;border-top:1px solid #365264;text-decoration:none}
main{margin-left:250px;padding:32px;max-width:1580px}section{background:white;padding:30px;margin-bottom:28px}
h1{font-size:28px;line-height:1.4}h2{font-size:23px;margin-top:38px;border-top:2px solid #e8eef2;padding-top:14px}
table{border-collapse:collapse;width:100%;font-size:14px;margin:20px 0}th,td{border:1px solid #d8e1e7;padding:10px;vertical-align:top;overflow-wrap:anywhere}th{background:#eaf1f6;text-align:left}
pre{background:#edf2f6;padding:16px;overflow:auto;line-height:1.5}code{font-size:.88em;overflow-wrap:anywhere}
img{max-width:100%}.diagram{overflow:auto;margin:24px 0;padding:18px 4px;border:1px solid #dbe5ed}
.diagram svg{display:block;margin:auto;width:auto;height:auto;max-width:none!important}.figure-link{font-size:13px}
@media(max-width:1000px){aside{position:static;width:auto;height:auto}main{margin:0;padding:12px}section{padding:16px}}
@media print{aside{display:none}main{margin:0;padding:0}section{break-before:page;padding:0}pre{white-space:pre-wrap}.diagram{break-inside:avoid}a{color:inherit}}
"""


def chapter(path):
    return 'doc-' + path.stem.lower()


class Links:
    def __init__(self, documents, output, checks):
        self.documents = {path.resolve() for path in documents}
        self.output, self.checks = output, checks

    def source_page(self, path):
        """A line-numbered reading copy makes #L references work in a browser."""
        raw = path.read_bytes()
        key = hashlib.sha256(str(path).encode() + b'\0' + raw).hexdigest()[:16]
        destination = self.output / 'sources' / (key + '.html')
        if not destination.exists():
            destination.parent.mkdir(exist_ok=True)
            rows = ''.join(f'<span id="L{i}"><a href="#L{i}">{i:5}</a> '
                           f'{html.escape(line)}\n</span>'
                           for i, line in enumerate(raw.decode(errors='replace').splitlines(), 1))
            destination.write_text('<!doctype html><meta charset="utf-8">'
                '<style>body{font:14px monospace}a{color:#678;text-decoration:none}'
                'span:target{background:#ffec99}</style><h1>' + html.escape(str(path)) +
                '</h1><pre>' + rows + '</pre>')
        return destination

    def resolve(self, target, document, image=False):
        # urlsplit treats "source.cpp:12" as a URI scheme. Recognize the
        # application's local line suffix before parsing URI components.
        suffix = (re.search(r':(\d+)$', target) if '://' not in target
                  and not target.startswith(('mailto:', 'data:', 'codex:')) else None)
        parsed = urlsplit(target[:suffix.start()] if suffix else target)
        if parsed.scheme or parsed.netloc:
            return target
        if not parsed.path:
            return '#' + chapter(document) + '-' + unquote(parsed.fragment) if parsed.fragment else target
        name, fragment = unquote(parsed.path), unquote(parsed.fragment)
        line = int(suffix.group(1)) if suffix else None
        line_anchor = re.fullmatch(r'L(\d+)(?:-L(\d+))?', fragment)
        last_line = line
        if line_anchor:
            line = int(line_anchor.group(1))
            last_line = int(line_anchor.group(2) or line)
        path = Path(name)
        path = (document.parent / path).resolve() if not path.is_absolute() else path.resolve()
        okay = path.exists()
        if okay and line is not None:
            okay = (path.is_file() and 1 <= line <= (last_line or line)
                    <= len(path.read_text(errors='replace').splitlines()))
        self.checks['local_links'].append({'document': document.name, 'target': str(path),
                                          'line': line, 'last_line': last_line, 'ok': okay})
        if path in self.documents and not image:
            return '#' + chapter(path) + ('-' + fragment if fragment else '')
        if image and path.is_file():
            mime = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
            return 'data:' + mime + ';base64,' + base64.b64encode(path.read_bytes()).decode()
        if okay and line is not None:
            return self.source_page(path).as_uri() + '#L' + str(line)
        return path.as_uri() + ('#' + fragment if fragment else '')


class RewriteHTML(HTMLParser):
    """Inspect actual HTML links; fenced-code examples are escaped text here."""
    def __init__(self, document, links):
        super().__init__(convert_charrefs=False)
        self.document, self.links, self.parts, self.svg_depth = document, links, [], 0

    def handle_starttag(self, tag, attrs):
        original = self.get_starttag_text()
        if tag == 'svg':
            self.svg_depth += 1
        if not self.svg_depth:
            for key, value in attrs:
                if value is None:
                    continue
                replacement = None
                if key == 'id':
                    replacement = chapter(self.document) + '-' + value
                elif tag == 'a' and key == 'href':
                    replacement = self.links.resolve(value, self.document)
                elif tag == 'img' and key == 'src':
                    replacement = self.links.resolve(value, self.document, image=True)
                if replacement is not None:
                    original = re.sub(r'(\b' + key + r'\s*=\s*)([\"\']).*?\2',
                        lambda match: match.group(1) + '"' + html.escape(replacement, quote=True) + '"',
                        original, count=1, flags=re.S)
        self.parts.append(original)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag == 'svg':
            self.svg_depth -= 1

    def handle_endtag(self, tag):
        self.parts.append('</' + tag + '>')
        if tag == 'svg':
            self.svg_depth -= 1

    def handle_data(self, data): self.parts.append(data)
    def handle_entityref(self, name): self.parts.append('&' + name + ';')
    def handle_charref(self, name): self.parts.append('&#' + name + ';')
    def handle_comment(self, data): self.parts.append('<!--' + data + '-->')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('/tmp/fbthrift-urma-docs'))
    parser.add_argument('--mermaid-js', type=Path, default=os.environ.get('MERMAID_JS'),
                        help='Local Mermaid browser bundle; no runtime downloads')
    args = parser.parse_args(argv)
    try:
        import markdown
        from markdown.extensions.toc import slugify_unicode
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        parser.error('Install Markdown, Playwright and its Chromium browser: ' + str(error))
    documents = [REPOSITORY / 'docs/urma' / name for name in DOCS]
    missing = [str(path) for path in documents if not path.is_file()]
    if missing:
        parser.error('Required current documents are missing: ' + ', '.join(missing))
    if args.mermaid_js and not args.mermaid_js.is_file():
        parser.error('--mermaid-js must name a local browser bundle')
    output = args.output.resolve()
    if output == REPOSITORY or (REPOSITORY / 'docs').resolve() in (output, *output.parents):
        parser.error('Output must not overwrite the repository documentation directory')
    output.mkdir(parents=True, exist_ok=True)
    assets = output / 'diagrams'
    assets.mkdir(exist_ok=True)
    checks = {'documents': {}, 'local_links': [], 'diagrams': [], 'browser': {}}
    links = Links(documents, output, checks)
    sections, navigation, errors = [], [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])
        page = browser.new_page(viewport={'width': 1600, 'height': 1100})
        page.route(re.compile(r'^https?://'), lambda route: route.abort())
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.set_content('<!doctype html><meta charset="utf-8"><body></body>')
        if args.mermaid_js:
            page.add_script_tag(path=str(args.mermaid_js.resolve()))
            page.evaluate("""mermaid.initialize({startOnLoad:false,securityLevel:'strict',
                theme:'neutral',fontFamily:'Noto Sans CJK SC, sans-serif',
                flowchart:{htmlLabels:false},sequence:{useMaxWidth:false}})""")
        for document in documents:
            text = document.read_text()
            checks['documents'][document.name] = hashlib.sha256(text.encode()).hexdigest()
            counter = 0

            def diagram(match):
                nonlocal counter
                counter += 1
                ident = chapter(document) + '-diagram-' + str(counter)
                source = match.group(1).rstrip() + '\n'
                source_file, svg_file = assets / (ident + '.mmd'), assets / (ident + '.svg')
                try:
                    if args.mermaid_js:
                        svg = page.evaluate('async ([id,code]) => {await mermaid.parse(code);'
                                            'return (await mermaid.render(id,code)).svg}', [ident, source])
                    else:
                        if not source_file.is_file() or source_file.read_text() != source or not svg_file.is_file():
                            raise ValueError('New or changed diagram needs --mermaid-js; no network download attempted')
                        svg = svg_file.read_text()
                    viewbox = re.search(r'viewBox="[-\d.]+ [-\d.]+ ([\d.]+) ([\d.]+)"', svg)
                    if viewbox:
                        svg = svg.replace('width="100%"', 'width="' + viewbox.group(1) + '"', 1)
                    source_file.write_text(source)
                    svg_file.write_text(svg)
                    checks['diagrams'].append({'document': document.name, 'id': ident, 'ok': True,
                                              'source_sha256': hashlib.sha256(source.encode()).hexdigest()})
                    return '\n<div class="diagram">' + svg + '</div>\n'
                except Exception as error:
                    checks['diagrams'].append({'document': document.name, 'id': ident,
                                              'ok': False, 'error': str(error)})
                    return '\n<pre>' + html.escape(source) + '</pre>\n'

            prepared = re.sub(r'^```mermaid\s*\n(.*?)^```\s*$', diagram, text, flags=re.M | re.S)
            body = markdown.markdown(prepared, extensions=['tables', 'fenced_code', 'toc', 'sane_lists'],
                                     extension_configs={'toc': {'slugify': slugify_unicode}})
            rewritten = RewriteHTML(document, links)
            rewritten.feed(body)
            title = next((line[2:] for line in text.splitlines() if line.startswith('# ')), document.stem)
            navigation.append(f'<a href="#{chapter(document)}">{html.escape(title)}</a>')
            sections.append(f'<section id="{chapter(document)}">' + ''.join(rewritten.parts) + '</section>')
        content = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                   '<meta name="viewport" content="width=device-width,initial-scale=1">'
                   '<title>fbthrift on URMA 开发文档</title><style>' + CSS + '</style></head>'
                   '<body><aside><strong>fbthrift on URMA</strong>' + ''.join(navigation) +
                   '</aside><main>' + ''.join(sections) + '</main></body></html>')
        destination = output / 'index.html'
        destination.write_text(content)
        page.goto(destination.as_uri(), wait_until='load')
        checks['browser'] = page.evaluate("""() => ({
            diagrams:document.querySelectorAll('.diagram svg').length,
            headings:document.querySelectorAll('h1,h2,h3').length,
            documentWidth:document.documentElement.scrollWidth,viewportWidth:innerWidth,
            brokenAnchors:[...document.querySelectorAll('a[href^="#"]')]
                .map(a=>a.getAttribute('href').slice(1))
                .filter(id=>id&&!document.getElementById(decodeURIComponent(id))),
            missingImages:[...document.images].filter(i=>!i.complete||!i.naturalWidth).length
        })""")
        checks['browser']['errors'] = errors
        page.screenshot(path=str(output / 'preview.png'))
        for name in ('architecture', 'transport-design'):
            first = page.locator('#doc-' + name + ' .diagram').first
            if first.count():
                first.screenshot(path=str(output / (name + '-diagram.png')))
        browser.close()
    (output / 'validation.json').write_text(json.dumps(checks, ensure_ascii=False, indent=2) + '\n')
    bad_links = [entry for entry in checks['local_links'] if not entry['ok']]
    bad_diagrams = [entry for entry in checks['diagrams'] if not entry['ok']]
    summary = {'output': str(destination), 'documents': len(documents),
               'local_links_checked': len(checks['local_links']), 'bad_links': bad_links,
               'diagrams': len(checks['diagrams']), 'bad_diagrams': bad_diagrams,
               'browser': checks['browser'], 'network_validation': 'not performed; renderer is offline'}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(bool(bad_links or bad_diagrams or errors or checks['browser']['brokenAnchors']
                    or checks['browser']['missingImages']))


if __name__ == '__main__':
    raise SystemExit(main())
