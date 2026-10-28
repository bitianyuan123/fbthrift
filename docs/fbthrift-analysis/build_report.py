#!/usr/bin/env python3
"""Build a self-contained reading copy and validate local evidence links."""
from pathlib import Path
import argparse
import base64
import hashlib
import html
import json
import mimetypes
import os
import re
import sys
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT.parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--mermaid-js", type=Path,
                    default=os.environ.get("MERMAID_JS"),
                    help="Local Mermaid browser bundle; otherwise reuse unchanged checked-in SVGs")
args = parser.parse_args()
try:
    import markdown
    from playwright.sync_api import sync_playwright
except ImportError as exc:
    parser.error(f"Report rendering requires Markdown, Playwright and its Chromium browser: {exc}")
MERMAID = args.mermaid_js
if MERMAID is not None and not MERMAID.is_file():
    parser.error("--mermaid-js must name an existing local JavaScript bundle")
DOCS = [
    "README.md",
    "01-architecture-and-scenarios.md",
    "02-internal-performance.md",
    "03-fbthrift-vs-brpc.md",
    "04-history-and-urma.md",
    "05-kunpeng-optimizations.md",
    "06-urma-transport-design.md",
    "07-os-load-and-measurement.md",
    "08-folly-boundary-and-wakeup.md",
    "09-profiling-and-benchmark-readiness.md",
    "10-engineering-and-experiments.md",
    "11-local-tcp-results.md",
    "12-v2-performance-design.md",
    "13-serialization-and-registered-memory.md",
    "14-v2-transport-and-validation.md",
    "15-process-pool-and-short-connections.md",
    "16-two-host-workflow.md",
    "16-two-host-reference.md",
    "16-two-host-troubleshooting.md",
    "17-memory-allocation.md",
    "18-two-host-results-20261021.md",
    "19-performance-diagnostics-workflow.md",
    "20-performance-diagnostics-reference.md",
    "21-performance-panorama.md",
    "22-panorama-results-and-optimization.md",
    "23-profile-coverage-and-recovery-20261022.md",
    "24-20261022-performance-analysis.md",
    "25-20261022-os-record-analysis.md",
    "26-current-flow-and-load-model.md",
    "27-reusable-urma-adapter-design.md",
    "28-app-on-urma-performance-method.md",
    "29-20261023-performance-analysis.md",
    "30-20261023-focused-performance-analysis.md",
    "31-20261023-poll-wire-retirement-analysis.md",
    "32-independent-urma-sdk.md",
    "33-generic-sdk-redis-review.md",
    "34-20261023-f2-performance-and-next.md",
    "35-20261023-g-retirement-and-timer.md",
    "36-20261023-h-retirement-and-idle-cap.md",
    "37-20261023-i-retirement-and-timer-profile.md",
    "38-20261023-shared-timer-results.md",
    "39-20261026-j-review-and-timer-continuation.md",
    "40-cornflakes-scatter-gather-probes.md",
    "41-rpc-evolution-on-fbthrift.md",
    "42-20261026-k-results-and-baseline.md",
    "43-urma-performance-baseline.md",
    "44-20261026-l-baseline-results.md",
    "45-20261026-m-analysis-and-optimizations.md",
    "46-20261026-m-results-and-order.md",
    "47-20261026-n-baseline-and-readout.md",
    "48-20261026-baseline-v1-and-bottlenecks.md",
    "49-performance-baseline-acceptance.md",
    "50-20261026-p-results-and-convergence.md",
    "51-20261026-q-profile-and-candidate.md",
    "52-20261026-r-candidate-costs-and-reply-handoff.md",
    "53-20261026-s-spin-window-and-write-handoff.md",
    "54-20261026-t-turn-budget-and-write-stages.md",
    "55-20261026-u-selected-turn-and-cost-attribution.md",
    "56-20261026-v-current-profile-and-timer-cost.md",
    "57-20261027-w-timer-results-and-baseline-gaps.md",
    "58-20261027-x-capacity-bottlenecks-and-acceptance.md",
    "59-20261027-y-dispatch-and-transport-cost.md",
    "60-20261027-z-evb-and-print-completeness.md",
    "61-20261027-aa-baseline-closeout.md",
    "62-20261027-ab-final-baseline.md",
    "63-baseline-performance-and-document-map.md",
    "64-urma-sdk-application-integration.md",
    "65-developer-performance-manual.md",
    "66-developer-handoff-and-open-work.md",
    "67-connection-pooling-and-event-loop.md",
    "68-native-redis-sdk-migration.md",
    "69-sdk-functional-stability-test-plan.md",
    "70-shared-registered-memory-model.md",
    "CURRENT_STATE.md",
]
assets = ROOT / "diagrams"
assets.mkdir(exist_ok=True)
checks = {"local_links": [], "external_workspace_references": [],
          "diagrams": [], "browser": {}}
sections = []
navigation = []
document_ids = {str(ROOT / n): f"chapter-{i}" for i, n in enumerate(DOCS)}

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
    page = browser.new_page(viewport={"width": 1600, "height": 1100})
    page.set_content("<html><body></body></html>")
    if MERMAID is not None:
        page.add_script_tag(path=str(MERMAID))
        page.evaluate("""mermaid.initialize({
      startOnLoad:false, securityLevel:"strict", theme:"neutral",
      fontFamily:"Noto Sans CJK SC, sans-serif",
      flowchart:{htmlLabels:false}, sequence:{useMaxWidth:false}
    })""")
    for index, name in enumerate(DOCS):
        path = ROOT / name
        text = path.read_text()
        # Validate file existence and the exact one-based line, if specified.
        targets = re.findall(r"\]\(([^)]+)\)", text)
        targets += re.findall(r"^\[[^\]]+\]:\s+(\S+)", text, flags=re.M)
        for value in targets:
            target = value.strip("<>")
            if target.startswith(("https:", "http:", "codex:", "#", "mailto:")):
                continue
            line_match = re.search(r"(?:#L|:)([0-9]+)$", target)
            line = int(line_match.group(1)) if line_match else None
            target = target[:line_match.start()] if line_match else target
            target = unquote(target.split("#", 1)[0])
            dest = Path(target)
            if not dest.is_absolute():
                dest = (path.parent / dest).resolve()
            okay = dest.exists()
            if okay and line and dest.is_file():
                okay = 1 <= line <= len(dest.read_text(errors="replace").splitlines())
            category = ("local_links" if dest.is_relative_to(REPOSITORY)
                        else "external_workspace_references")
            checks[category].append({
                "document": name, "target": str(dest), "line": line, "ok": okay
            })
        number = 0

        def diagram(match):
            global number
            number += 1
            ident = f"diagram-{index}-{number}"
            source = match.group(1)
            try:
                if MERMAID is not None:
                    svg = page.evaluate(
                        "async ([id,code]) => {await mermaid.parse(code);"
                        "return (await mermaid.render(id,code)).svg}",
                        [ident, source],
                    )
                else:
                    saved_source = assets / f"{ident}.mmd"
                    saved_svg = assets / f"{ident}.svg"
                    if (not saved_source.is_file() or not saved_svg.is_file()
                            or saved_source.read_text().rstrip("\n") != source.rstrip("\n")):
                        raise RuntimeError("New or changed diagram requires --mermaid-js")
                    svg = saved_svg.read_text()
                viewbox = re.search(r'viewBox="[-\d.]+ [-\d.]+ ([\d.]+) ([\d.]+)"', svg)
                if viewbox:
                    svg = svg.replace('width="100%"', f'width="{viewbox.group(1)}"', 1)
                (assets / f"{ident}.svg").write_text(svg)
                (assets / f"{ident}.mmd").write_text(source + "\n")
                checks["diagrams"].append({
                    "document": name, "id": ident, "ok": True,
                    "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "renderer": "mermaid" if MERMAID is not None else "unchanged_checked_in_svg",
                })
                return (
                    f'\n<div class="diagram">{svg}</div>'
                    f'<p class="figure-link"><a href="diagrams/{ident}.svg" '
                    'target="_blank">查看完整图</a> · 宽图可横向滚动</p>\n'
                )
            except Exception as exc:
                checks["diagrams"].append({
                    "document": name, "id": ident, "ok": False, "error": str(exc)
                })
                return "\n<pre>" + html.escape(source) + "</pre>\n"

        prepared = re.sub(r"```mermaid\n(.*?)\n```", diagram, text, flags=re.S)

        def referenced_diagram(match):
            # Standalone .mmd is the only editable source for these figures.
            # A hash in the SVG prevents silently reusing a stale rendering.
            relative = match.group(2)
            svg_path = (ROOT / relative).resolve()
            source_path = svg_path.with_suffix(".mmd")
            if not svg_path.is_relative_to(assets) or not source_path.is_file():
                return match.group(0)
            source = source_path.read_text()
            digest = hashlib.sha256(source.encode()).hexdigest()
            marker = f"<!-- mermaid-source-sha256:{digest} -->"
            ident = "doc-" + source_path.stem
            try:
                if MERMAID is not None:
                    svg = page.evaluate(
                        "async ([id,code]) => {await mermaid.parse(code);"
                        "return (await mermaid.render(id,code)).svg}",
                        [ident, source],
                    )
                    viewbox = re.search(r'viewBox="[-\d.]+ [-\d.]+ ([\d.]+) ([\d.]+)"', svg)
                    if viewbox:
                        svg = svg.replace('width="100%"', f'width="{viewbox.group(1)}"', 1)
                    svg = marker + "\n" + svg
                    svg_path.write_text(svg)
                else:
                    svg = svg_path.read_text()
                    if not svg.startswith(marker + "\n"):
                        raise RuntimeError("New or changed diagram requires --mermaid-js")
                checks["diagrams"].append({
                    "document": name, "id": ident, "ok": True,
                    "source": str(source_path.relative_to(ROOT)),
                    "source_sha256": digest,
                    "renderer": "mermaid" if MERMAID is not None else "unchanged_checked_in_svg",
                })
                return (f'\n<div class="diagram">{svg}</div>\n'
                        f'<p class="figure-link"><a href="{relative}" target="_blank">'
                        f'{html.escape(match.group(1))}：查看完整图</a> · 宽图可横向滚动</p>\n')
            except Exception as exc:
                checks["diagrams"].append({
                    "document": name, "id": ident, "ok": False, "error": str(exc)
                })
                return "\n<pre>" + html.escape(source) + "</pre>\n"

        prepared = re.sub(r"^!\[([^\]]*)\]\((diagrams/[^)]+\.svg)\)$",
                          referenced_diagram, prepared, flags=re.M)
        converter = markdown.Markdown(
            extensions=["tables", "fenced_code", "toc", "sane_lists"],
            extension_configs={"toc": {"permalink": False}},
        )
        body = converter.convert(prepared)
        # Keep exported plots visible when the reading copy is moved elsewhere.
        # Source links still identify the original evidence; images are embedded.
        def embed_image(match):
            value = html.unescape(match.group(1))
            if value.startswith(("http:", "https:", "data:")):
                return match.group(0)
            image_path = Path(unquote(value))
            if not image_path.is_absolute():
                image_path = path.parent / image_path
            if not image_path.is_file():
                return match.group(0)
            mime = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
            encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
            return f'src="data:{mime};base64,{encoded}"'

        body = re.sub(r'src="([^"]+)"', embed_image, body)
        # Prefix heading and explicit Markdown anchor IDs consistently with
        # local hrefs; leave SVG-internal IDs and references untouched.
        body = re.sub(r'(<(?:h[1-6]|a)\s+)id="([^"]+)"',
                      lambda m: f'{m.group(1)}id="chapter-{index}-{m.group(2)}"',
                      body)
        body = re.sub(r'href="#([^"]+)"',
                      lambda m: f'href="#chapter-{index}-{m.group(1)}"', body)
        for local, anchor in document_ids.items():
            body = body.replace(f'href="{local}"', f'href="#{anchor}"')
            body = body.replace(f'href="{Path(local).name}"', f'href="#{anchor}"')
        # Browser file links cannot use the app's :line suffix.
        body = re.sub(r'href="(/[^"]+):(\d+)"',
                      r'href="\1" title="源码第 \2 行"', body)
        title = next(s[2:] for s in text.splitlines() if s.startswith("# "))
        navigation.append(f'<a href="#chapter-{index}">{html.escape(title)}</a>')
        sections.append(f'<section id="chapter-{index}">{body}</section>')

    css = """
    :root{color-scheme:light;font-family:"Noto Sans CJK SC",system-ui,sans-serif;
      color:#172b3a;background:#f3f5f7;font-size:16px;line-height:1.85}
    *{box-sizing:border-box} body{margin:0} a{color:#185ea4;overflow-wrap:anywhere}
    aside{position:fixed;left:0;top:0;width:250px;height:100vh;overflow:auto;
      padding:30px 22px;background:#122d40;color:#fff}
    aside strong{font-size:22px;display:block;margin-bottom:12px}
    aside p{color:#cbdbe7;font-size:13px}
    aside a{display:block;color:#dcebf4;text-decoration:none;padding:12px 0;
      border-top:1px solid #365264;font-size:14px}
    main{margin-left:250px;padding:40px;max-width:1500px}
    section{background:white;padding:32px 40px;margin-bottom:30px;border-radius:12px;
      box-shadow:0 2px 10px #102d4010}
    h1{font-size:29px;line-height:1.45;margin:0 0 24px;color:#102d40}
    h2{font-size:23px;line-height:1.55;margin:40px 0 18px;
      padding-top:12px;border-top:2px solid #e8eef2}
    h3{font-size:19px;margin-top:28px} p,li{max-width:90ch}
    table{border-collapse:collapse;display:table;width:100%;margin:22px 0;
      font-size:14px;line-height:1.7;table-layout:auto}
    th,td{border:1px solid #d8e1e7;padding:10px 12px;vertical-align:top;
      overflow-wrap:anywhere}
    th{background:#eaf1f6;text-align:left} tr:nth-child(even){background:#f8fafc}
    code{font-family:monospace;font-size:.88em;background:#edf2f6;
      padding:1px 4px;border-radius:3px;overflow-wrap:anywhere}
    pre{padding:18px;background:#edf2f6;border-radius:7px;overflow:auto;line-height:1.5}
    pre code{padding:0} blockquote{margin:20px 0;padding:10px 20px;
      border-left:4px solid #4285a5;background:#f2f7fa}
    img{max-width:100%;height:auto}
    .diagram{overflow:auto;margin:24px 0;padding:20px 4px;
      border:1px solid #dbe5ed;border-radius:8px;background:white}
    .diagram svg{display:block;margin:0 auto;width:auto;height:auto;
      max-width:none!important;max-height:none}
    .diagram text{font-family:"Noto Sans CJK SC",sans-serif!important}
    .figure-link{font-size:13px;color:#526a7b}
    @media(max-width:1000px){aside{position:static;width:auto;height:auto}
      main{margin:0;padding:15px} section{padding:20px} table{font-size:13px}}
    @media print{aside{display:none} main{margin:0;padding:0}
      section{box-shadow:none;padding:0;break-before:page}
      table{font-size:10px} pre{white-space:pre-wrap} h2,h3{break-after:avoid}
      .diagram{break-inside:avoid} a{color:inherit;text-decoration:none}}
    """
    content = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>fbthrift 架构与组件性能分析</title><style>' + css + '</style>'
        '<aside><strong>fbthrift</strong><p>架构 · 流程 · 性能 · URMA<br>'
        '2026 年 10 月 28 日<br>开发交接 · 首版AA已定版 · 已知缺陷保留</p>' +
        "".join(navigation) + '</aside><main>' + "".join(sections) +
        '</main></html>'
    )
    output = ROOT / "fbthrift-analysis.html"
    output.write_text(content)
    for entry in checks["local_links"]:
        if entry["target"] == str(output) and entry["line"] is None:
            entry["ok"] = True
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(output.as_uri())
    page.wait_for_timeout(800)
    checks["browser"] = page.evaluate("""() => ({
      title:document.title,
      headings:document.querySelectorAll('h1,h2,h3').length,
      diagrams:document.querySelectorAll('.diagram svg').length,
      documentWidth:document.documentElement.scrollWidth,
      viewportWidth:window.innerWidth,
      brokenAnchors:[...document.querySelectorAll('a[href^="#"]')]
        .map(a=>a.getAttribute('href').slice(1))
        .filter(id=>id&&!document.getElementById(decodeURIComponent(id))),
      missingImages:[...document.images].filter(i=>!i.complete||i.naturalWidth===0).length
    })""")
    checks["browser"]["errors"] = errors
    page.screenshot(path=str(ROOT / "report-preview.png"), full_page=False)
    first = page.locator(".diagram").first
    if first.count():
        first.screenshot(path=str(ROOT / "diagram-preview.png"))
    browser.close()

(ROOT / "validation.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2) + "\n")
bad_links = [x for x in checks["local_links"] if not x["ok"]]
bad_diagrams = [x for x in checks["diagrams"] if not x["ok"]]
print(json.dumps({
    "local_links_checked": len(checks["local_links"]),
    "bad_links": bad_links,
    "external_workspace_references": len(checks["external_workspace_references"]),
    "diagrams": len(checks["diagrams"]),
    "bad_diagrams": bad_diagrams,
    "browser": checks["browser"],
}, ensure_ascii=False, indent=2))
sys.exit(bool(bad_links or bad_diagrams or errors
              or checks["browser"]["brokenAnchors"]
              or checks["browser"]["missingImages"]))
