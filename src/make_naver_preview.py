"""네이버 블로그용 마크다운 원고를 SmartEditor 느낌의 HTML 미리보기로 변환하는 도구.

왜 만들었는가:
- 원고(md)와 미리보기(html)를 손으로 따로 고치면 내용이 어긋나기 쉽다.
- 2차 분석 미리보기(post_naver_preview.html)의 CSS를 그대로 재사용해 시리즈 간 스타일을 통일한다.

사용법: python -m src.make_naver_preview <원고.md> <기존스타일.html> <출력.html> <메타문구>
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path


def _extract_style_head(style_html: Path) -> str:
    """기존 미리보기에서 <style>...</style> 블록만 떼어온다 (없으면 에러로 알림)."""
    text = style_html.read_text(encoding="utf-8")
    m = re.search(r"<style>.*?</style>", text, flags=re.S)
    if not m:
        raise ValueError(f"스타일 블록을 찾지 못했습니다: {style_html}")
    return m.group(0)


def convert(md_path: Path, style_html: Path, out_path: Path, meta: str) -> None:
    lines = md_path.read_text(encoding="utf-8").splitlines()
    style = _extract_style_head(style_html)
    title = ""
    body: list[str] = []
    in_related = False
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line == "---" or line.startswith("카테고리"):
            continue
        if line.startswith("# "):
            title = line[2:].strip()
            continue
        img = re.match(r"\[이미지 삽입: (.+?)\]", line)
        if img:
            src = img.group(1)
            cls = ' class="thumb"' if "thumbnail" in src else ""
            caption = ""
            # 이미지 바로 다음 줄의 '출처 :'는 캡션으로 묶는다
            if i < len(lines) and lines[i].strip().startswith("출처"):
                caption = f"<figcaption>{html.escape(lines[i].strip())}</figcaption>"
                i += 1
            body.append(f'<figure><img{cls} src="{src}" alt="{html.escape(title)}" />{caption}</figure>')
            continue
        if line.startswith("## "):
            if in_related:
                body.append("</ul>")
                in_related = False
            heading = line[3:].strip()
            body.append(f'<h2 class="se-section-title">{html.escape(heading)}</h2>')
            if heading == "함께 보면 좋을":
                body.append('<ul class="related-list">')
                in_related = True
            continue
        if line.startswith("> 그래서 결론은"):
            body.append(f'<div class="se-quote-box">{html.escape(line[2:])}</div>')
            continue
        if line.startswith("> "):
            body.append(f'<div class="se-quote-line">{html.escape(line[2:])}</div>')
            continue
        if line.startswith("●"):
            url = lines[i].strip() if i < len(lines) else ""
            i += 1
            body.append(f'<li>{html.escape(line)}<br /><a href="{url}">{url}</a></li>')
            continue
        if line.startswith("#"):
            if in_related:
                body.append("</ul>")
                in_related = False
            body.append(f'<div class="tags">{html.escape(line)}</div>')
            continue
        body.append(f"<p>{html.escape(line)}</p>")
    if in_related:
        body.append("</ul>")

    doc = (
        '<!DOCTYPE html>\n<html lang="ko">\n<head>\n  <meta charset="UTF-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f"  <title>{html.escape(title)} | 열심남의 부산데이터분석</title>\n  {style}\n</head>\n<body>\n"
        '  <article class="se-viewer">\n    <div class="se-category">열심남의 부산데이터분석</div>\n'
        f'    <h1 class="se-title">{html.escape(title)}</h1>\n    <div class="se-meta">{html.escape(meta)}</div>\n'
        + "\n".join("    " + b for b in body)
        + "\n  </article>\n</body>\n</html>\n"
    )
    out_path.write_text(doc, encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit("사용법: python -m src.make_naver_preview <원고.md> <스타일.html> <출력.html> <메타문구>")
    convert(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    print(f"미리보기 생성 완료: {sys.argv[3]}")
