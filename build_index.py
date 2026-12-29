#!/usr/bin/env python3
"""Build archive-data.js for the ChatGPT PDF archive browser.

Scans the archive folder (folders `NN_카테고리명/` with `00_목차.pdf` and
individual conversation PDFs) and writes `archive-data.js` next to index.html.
`index.html` + `assets/` + `archive-data.js` are all that is needed to browse.

Usage:
    python build_index.py                 # scans ./2023-2026
    python build_index.py --root 2027     # scan another archive folder
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

BASE_DIR = Path(__file__).resolve().parent

CATEGORY_DIR_RE = re.compile(r"^(\d{2})_(.+)$")
SEQ_FILE_RE = re.compile(r"^([A-Z]{2,5}-\d{3,4})_(.+)$")
CONV_STATS_RE = re.compile(r"메시지\s*([\d,]+)\s*개\s*[·•]\s*([\d,]+)\s*자")
DATE_RE = re.compile(r"(\d{4}\.\d{2}\.\d{2})")
CAT_INDEX_STATS_RE = re.compile(
    r"개별\s*대화\s*PDF\s*([\d,]+)\s*개\s*[·•]\s*메시지\s*([\d,]+)\s*개"
    r"\s*[·•]\s*([\d,]+)\s*(만)?\s*자\s*[·•]\s*(\d{4}\.\d{2}\.\d{2})\s*~\s*(\d{4}\.\d{2}\.\d{2})"
)

# 12 muted, print-friendly accents (one per category, cycled if there are more).
CATEGORY_COLORS = [
    "#7c3aed", "#db2777", "#0e7490", "#2563eb", "#059669", "#ea580c",
    "#64748b", "#9333ea", "#475569", "#ca8a04", "#4f46e5", "#b45309",
]


def to_int(text: str) -> int:
    return int(text.replace(",", "").strip())


def read_pdf(path: Path):
    """Return (page_count, first_page_text, metadata)."""
    with fitz.open(path) as doc:
        pages = doc.page_count
        text = doc[0].get_text() if pages else ""
        meta = doc.metadata or {}
    return pages, text, meta


def seq_sort_key(item: dict):
    m = re.match(r"^([A-Z]+)-(\d+)$", item["seq"])
    if m:
        return (0, m.group(1), int(m.group(2)), item["file"])
    return (1, item["seq"], 0, item["file"])


def parse_category_index(path: Path, warnings: list[str], folder: str):
    """Read description + header stats from a category's 00_목차.pdf."""
    try:
        pages, text, meta = read_pdf(path)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"목차 PDF를 읽지 못했습니다: {folder}/00_목차.pdf ({exc})")
        return {"pages": 0, "bytes": path.stat().st_size}, None, ""

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    stats = None
    desc = ""
    for i, line in enumerate(lines):
        m = CAT_INDEX_STATS_RE.search(line)
        if not m:
            continue
        stats = {
            "count": to_int(m.group(1)),
            "messages": to_int(m.group(2)),
            "chars": to_int(m.group(3)) * (10_000 if m.group(4) else 1),
            "firstDate": m.group(5),
            "lastDate": m.group(6),
        }
        buf = []
        for nxt in lines[i + 1:]:
            if nxt.startswith("이 폴더에는") or nxt.startswith("번호") or nxt.startswith("SEQ"):
                break
            buf.append(nxt)
        desc = " ".join(buf).strip()
        break

    if stats is None:
        warnings.append(f"목차 헤더 통계를 찾지 못했습니다: {folder}/00_목차.pdf")
    if not desc:
        desc = (meta.get("subject") or "").strip()
    return {"pages": pages, "bytes": path.stat().st_size}, stats, desc


def parse_conversation(path: Path, filename: str, warnings: list[str]):
    pages, text, meta = read_pdf(path)

    m = CONV_STATS_RE.search(text)
    messages = to_int(m.group(1)) if m else 0
    chars = to_int(m.group(2)) if m else 0
    if not m:
        warnings.append(f"메시지/글자 수를 찾지 못했습니다: {filename}")

    date = ""
    sm = DATE_RE.search(meta.get("subject") or "")
    if sm:
        date = sm.group(1)
    if not date:
        tm = DATE_RE.search(text[:500])
        if tm:
            date = tm.group(1)
    if not date:
        warnings.append(f"날짜를 찾지 못했습니다: {filename}")

    stem = filename[:-4]  # strip .pdf
    fm = SEQ_FILE_RE.match(stem)
    if fm:
        seq, title = fm.group(1), fm.group(2).strip()
    else:
        seq, _, title = stem.partition("_")
        title = title.strip() or stem
        warnings.append(f"파일명 형식이 예상과 다릅니다: {filename}")

    return {
        "seq": seq,
        "date": date,
        "title": title,
        "messages": messages,
        "chars": chars,
        "pages": pages,
        "file": filename,
        "bytes": path.stat().st_size,
    }


def build(root_name: str) -> dict:
    root_dir = BASE_DIR / root_name
    if not root_dir.is_dir():
        sys.exit(f"아카이브 폴더를 찾을 수 없습니다: {root_dir}")

    warnings: list[str] = []
    master_path = root_dir / "00_전체_인덱스.pdf"
    if master_path.exists():
        m_pages, _, _ = read_pdf(master_path)
        master = {
            "file": master_path.name,
            "title": "전체 인덱스 & 개인정보 보호 리포트",
            "pages": m_pages,
            "bytes": master_path.stat().st_size,
        }
    else:
        warnings.append("00_전체_인덱스.pdf 가 없습니다.")
        master = {"file": "", "title": "", "pages": 0, "bytes": 0}

    categories = []
    folder_dirs = sorted(
        (d for d in root_dir.iterdir() if d.is_dir() and CATEGORY_DIR_RE.match(d.name)),
        key=lambda d: d.name,
    )
    for pos, folder in enumerate(folder_dirs):
        m = CATEGORY_DIR_RE.match(folder.name)
        assert m is not None
        cid, name = m.group(1), m.group(2)

        index_path = folder / "00_목차.pdf"
        index_info, index_stats, desc = parse_category_index(index_path, warnings, folder.name)
        index_file = "00_목차.pdf" if index_path.exists() else ""
        if not index_path.exists():
            warnings.append(f"00_목차.pdf 가 없습니다: {folder.name}")

        items = []
        pdf_files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
        for pdf in pdf_files:
            if pdf.name == "00_목차.pdf":
                continue
            try:
                items.append(parse_conversation(pdf, pdf.name, warnings))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"PDF를 읽지 못했습니다: {folder.name}/{pdf.name} ({exc})")
        items.sort(key=seq_sort_key)

        dates = [it["date"] for it in items if it["date"]]
        messages = sum(it["messages"] for it in items)
        chars = sum(it["chars"] for it in items)
        pages = sum(it["pages"] for it in items)
        nbytes = sum(it["bytes"] for it in items) + index_info["bytes"]

        stats = {
            "count": len(items),
            "messages": messages,
            "chars": chars,
            "pages": pages,
            "bytes": nbytes,
            "firstDate": min(dates) if dates else "",
            "lastDate": max(dates) if dates else "",
            "firstYear": min(dates)[:4] if dates else "",
            "lastYear": max(dates)[:4] if dates else "",
        }

        if not items:
            warnings.append(f"대화 PDF가 없는 카테고리 폴더입니다: {folder.name}")
        if index_stats:
            if index_stats["count"] != stats["count"]:
                warnings.append(
                    f"{folder.name}: 목차 개수({index_stats['count']}) != 실제 파일 수({stats['count']})"
                )
            if index_stats["messages"] != stats["messages"]:
                warnings.append(
                    f"{folder.name}: 목차 메시지 수({index_stats['messages']}) != 합계({stats['messages']})"
                )
            if abs(index_stats["chars"] - stats["chars"]) > max(50_000, stats["chars"] * 0.02):
                warnings.append(
                    f"{folder.name}: 목차 글자 수(약 {index_stats['chars']:,})와 합계({stats['chars']:,})가 다릅니다"
                )

        categories.append(
            {
                "id": cid,
                "name": name,
                "folder": folder.name,
                "color": CATEGORY_COLORS[pos % len(CATEGORY_COLORS)],
                "description": desc,
                "indexFile": index_file,
                "index": index_info,
                "stats": stats,
                "items": items,
            }
        )

    totals = {
        "categories": len(categories),
        "conversations": sum(c["stats"]["count"] for c in categories),
        "messages": sum(c["stats"]["messages"] for c in categories),
        "chars": sum(c["stats"]["chars"] for c in categories),
        "pages": master["pages"] + sum(c["index"]["pages"] + c["stats"]["pages"] for c in categories),
        "bytes": master["bytes"] + sum(c["stats"]["bytes"] for c in categories),
    }

    data = {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "root": root_name,
        "masterIndex": master,
        "totals": totals,
        "categories": categories,
    }
    return data, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="Build archive-data.js for the PDF archive browser")
    parser.add_argument("--root", default="2023-2026", help="archive folder name (default: 2023-2026)")
    parser.add_argument("--out", default="archive-data.js", help="output JS file (default: archive-data.js)")
    args = parser.parse_args()

    started = time.time()
    data, warnings = build(args.root)

    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")
    out_path = BASE_DIR / args.out
    out_path.write_text(
        "/* Auto-generated by build_index.py - do not edit by hand. */\n"
        f"window.ARCHIVE_DATA = {payload};\n",
        encoding="utf-8",
    )

    t = data["totals"]
    print(f"Wrote {out_path} ({out_path.stat().st_size / 1024:.0f} KB) in {time.time() - started:.1f}s")
    print(f"{'':4} {'category':34} {'PDFs':>5} {'msgs':>7} {'chars':>10} {'pages':>6} {'MB':>7}")
    for c in data["categories"]:
        s = c["stats"]
        print(
            f"{c['id']:>4} {c['name'][:32]:34} {s['count']:>5} {s['messages']:>7,} "
            f"{s['chars']:>10,} {s['pages']:>6,} {s['bytes'] / 1048576:>7.1f}"
        )
    print(
        f"{'':4} {'TOTAL':34} {t['conversations']:>5} {t['messages']:>7,} "
        f"{t['chars']:>10,} {t['pages']:>6,} {t['bytes'] / 1048576:>7.1f}"
    )
    if warnings:
        print(f"\n{len(warnings)} warning(s):")
        for w in warnings[:40]:
            print("  -", w)
        if len(warnings) > 40:
            print(f"  ... and {len(warnings) - 40} more")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
