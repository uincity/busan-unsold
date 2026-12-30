"""티스토리 기술 블로그용 마크다운 원고를 MathJax·코드블록·표·이미지가 적용된 HTML 미리보기로 변환하는 도구.

왜 만들었는가:
- 2편 미리보기(reports/tistory_post_phase2/post_tistory_preview.html)의 스타일(.tt-container, data-ke-size)을
  그대로 재사용해 1~3편 시리즈 디자인을 통일하고, 마크다운과 HTML 간 내용 불일치를 방지하기 위함이다.

사용법: python -m src.make_tistory_preview <원고.md> <기존스타일.html> <출력.html> <메타문구>
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path


def _extract_style_head(style_html: Path) -> str:
    text = style_html.read_text(encoding="utf-8")
    m = re.search(r"<style>.*?</style>", text, flags=re.S)
    if not m:
        raise ValueError(f"스타일 블록을 찾지 못했습니다: {style_html}")
    return m.group(0)


def _inline_fmt(text: str) -> str:
    """인라인 코드(`...`), 굵게(**...**), 링크([text](url))를 HTML로 안전하게 변환한다(수식 $...$ 보존)."""
    # 코드 스팬을 먼저 플레이스홀더로 보호
    code_tokens: list[str] = []

    def repl_code(m: re.Match[str]) -> str:
        code_tokens.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00CODE{len(code_tokens) - 1}\x00"

    s = re.sub(r"`([^`]+)`", repl_code, text)
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^\)]+)\)", r'<a href="\2">\1</a>', s)
    for idx, tok in enumerate(code_tokens):
        s = s.replace(f"\x00CODE{idx}\x00", tok)
    return s


def convert_tistory(md_path: Path, style_html: Path, out_path: Path, meta: str) -> None:
    lines = md_path.read_text(encoding="utf-8").splitlines()
    style = _extract_style_head(style_html)
    title = ""
    body: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        i += 1

        if not stripped or stripped == "---" or stripped.startswith("카테고리"):
            continue
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            continue
        if stripped.startswith("#### "):
            body.append(f'<h4 data-ke-size="size20">{_inline_fmt(stripped[5:].strip())}</h4>')
            continue
        if stripped.startswith("### "):
            body.append(f'<h3 data-ke-size="size23">{_inline_fmt(stripped[4:].strip())}</h3>')
            continue
        if stripped.startswith("## "):
            body.append(f'<h2 data-ke-size="size26">{_inline_fmt(stripped[3:].strip())}</h2>')
            continue

        # 펜스 코드 블록
        if stripped.startswith("```"):
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            body.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
            continue

        # 단독 디스플레이 수식 $$...$$
        if stripped.startswith("$$"):
            math_lines = [stripped]
            while not stripped.endswith("$$") or (len(math_lines) == 1 and stripped == "$$"):
                if i >= n:
                    break
                stripped = lines[i].strip()
                math_lines.append(stripped)
                i += 1
            body.append('<div class="formula-box">' + html.escape("\n".join(math_lines)) + "</div>")
            continue

        # 이미지 ![alt](src)
        m_img = re.match(r"^!\[([^\]]*)\]\(([^\)]+)\)$", stripped)
        if m_img:
            alt_t, src_t = m_img.group(1), m_img.group(2)
            body.append(
                f'<figure><img src="{html.escape(src_t)}" alt="{html.escape(alt_t)}" />'
                f"<figcaption>{html.escape(alt_t)}</figcaption></figure>"
            )
            continue

        # 마크다운 표
        if stripped.startswith("|"):
            tbl_lines = [stripped]
            while i < n and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i].strip())
                i += 1
            if len(tbl_lines) >= 2:
                headers = [c.strip() for c in tbl_lines[0].strip("|").split("|")]
                thead = "<thead><tr>" + "".join(f"<th>{_inline_fmt(h)}</th>" for h in headers) + "</tr></thead>"
                tbody_rows = []
                for rline in tbl_lines[2:]:
                    cells = [c.strip() for c in rline.strip("|").split("|")]
                    tbody_rows.append("<tr>" + "".join(f"<td>{_inline_fmt(c)}</td>" for c in cells) + "</tr>")
                body.append("<table>" + thead + "<tbody>" + "".join(tbody_rows) + "</tbody></table>")
            continue

        # 비순서 목록 (- 또는 *)
        if stripped.startswith(("- ", "* ")):
            items: list[str] = []
            cur = stripped[2:].strip()
            while True:
                # 다음 줄이 들여쓰기 URL이면 같은 li에 병합
                if i < n and lines[i].startswith("  ") and not lines[i].strip().startswith(("- ", "* ")):
                    nxt = lines[i].strip()
                    i += 1
                    if nxt.startswith("http"):
                        cur += f'<br /><a href="{html.escape(nxt)}">{html.escape(nxt)}</a>'
                    else:
                        cur += " " + _inline_fmt(nxt)
                items.append(cur if "<a href=" in cur else _inline_fmt(cur))
                if i < n and lines[i].strip().startswith(("- ", "* ")):
                    cur = lines[i].strip()[2:].strip()
                    i += 1
                else:
                    break
            body.append("<ul>" + "".join(f"<li>{it}</li>" for it in items) + "</ul>")
            continue

        # 순서 목록 (1. 2. ...)
        if re.match(r"^\d+\.\s+", stripped):
            oitems: list[str] = [re.sub(r"^\d+\.\s+", "", stripped)]
            while i < n and re.match(r"^\d+\.\s+", lines[i].strip()):
                oitems.append(re.sub(r"^\d+\.\s+", "", lines[i].strip()))
                i += 1
            body.append("<ol>" + "".join(f"<li>{_inline_fmt(it)}</li>" for it in oitems) + "</ol>")
            continue

        if stripped.startswith("태그:"):
            body.append(f'<div class="tt-tags">{html.escape(stripped)}</div>')
            continue

        body.append(f"<p>{_inline_fmt(stripped)}</p>")

    doc = (
        '<!DOCTYPE html>\n<html lang="ko">\n<head>\n  <meta charset="UTF-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f"  <title>{html.escape(title)} — 열심남의 데이터분석과 가치투자</title>\n"
        "  <script>\n    window.MathJax = {\n"
        "      tex: { inlineMath: [['$', '$'], ['\\\\(', '\\\\)']], displayMath: [['$$', '$$'], ['\\\\[', '\\\\]']] }\n"
        "    };\n  </script>\n"
        '  <script defer src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-mml-chtml.js"></script>\n'
        f"  {style}\n</head>\n<body>\n"
        '  <article class="tt-container">\n    <div class="tt-cate">데이터분석</div>\n'
        f'    <h1 class="tt-title">{html.escape(title)}</h1>\n    <div class="tt-meta">{html.escape(meta)}</div>\n'
        + "\n".join("    " + b for b in body)
        + "\n  </article>\n</body>\n</html>\n"
    )
    out_path.write_text(doc, encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit("사용법: python -m src.make_tistory_preview <원고.md> <스타일.html> <출력.html> <메타문구>")
    convert_tistory(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    print(f"티스토리 미리보기 생성 완료: {sys.argv[3]}")
