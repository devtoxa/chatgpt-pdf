#!/usr/bin/env python3
"""Build per-category full-text search shards (search/NN.json) from the PDFs.

Usage:
    python3 build_search_index.py <repo-root> [--data archive-data.js] [--out search]

<repo-root> is a checkout of devtoxa/chatgpt-pdf (the folder that contains
archive-data.js and the 2023-2026/ PDF tree). Requires pdftotext (poppler).

Each shard is {"cat": "01", "items": [["MUS-001", "본문 텍스트..."], ...]}
with whitespace normalized and the repeated PDF header/footer lines removed.
The site lazy-loads these shards only when the user searches.
"""
import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path


def load_archive_data(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"=\s*(\{.*\})\s*;?\s*$", text, re.S)
    if not m:
        raise SystemExit(f"cannot parse {path}")
    return json.loads(m.group(1))


def clean_text(raw: str, cat: dict, item: dict) -> str:
    seq, date, title = item["seq"], item["date"], item["title"]
    drop_exact = {
        f"CHATGPT 대화 아카이브 · {cat['name']} · VOL. {cat['id']}",
        f"ChatGPT 대화 아카이브 · {cat['name']} · {seq}",
        f"END OF {seq}",
        "개인정보·개인사 비식별 처리본",
    }
    drop_first = {f"{seq} · {date}", title}
    meta_rx = re.compile(r"^메시지 [\d,]+개 · [\d,]+자 · .* · 비식별 처리본$")
    page_rx = re.compile(r"^\d{3} / \d{3}$")

    lines = []
    for line in raw.replace("\f", "\n").splitlines():
        line = line.strip()
        if not line or line == "·":
            continue
        if line in drop_exact or meta_rx.match(line) or page_rx.match(line):
            continue
        if line in drop_first:
            drop_first.discard(line)
            continue
        lines.append(line)

    text = " ".join(lines)
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\u00ad", "").replace("\u200b", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_one(args):
    root, cat, item = args
    pdf = root / cat["_root"] / cat["folder"] / item["file"]
    if not pdf.is_file():
        return cat["id"], item["seq"], None, f"missing file: {pdf}"
    try:
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(pdf), "-"],
            capture_output=True, timeout=120,
        )
    except Exception as e:  # noqa: BLE001
        return cat["id"], item["seq"], None, f"pdftotext error: {e}"
    if proc.returncode != 0:
        return cat["id"], item["seq"], None, proc.stderr.decode("utf-8", "replace")[:200]
    raw = proc.stdout.decode("utf-8", "replace")
    return cat["id"], item["seq"], clean_text(raw, cat, item), None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo_root", type=Path)
    ap.add_argument("--data", type=Path, default=None, help="archive-data.js path")
    ap.add_argument("--out", type=Path, default=None, help="output dir (default: <repo-root>/search)")
    ap.add_argument("--jobs", type=int, default=8)
    args = ap.parse_args()

    root = args.repo_root
    data = load_archive_data(args.data or root / "archive-data.js")
    out = args.out or root / "search"
    out.mkdir(parents=True, exist_ok=True)

    jobs = []
    for cat in data["categories"]:
        cat = dict(cat, _root=data["root"])
        for item in cat["items"]:
            jobs.append((root, cat, item))

    results = {}  # (cat_id, seq) -> text
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        for cat_id, seq, text, err in ex.map(extract_one, jobs):
            if err is not None or text is None:
                failures.append((cat_id, seq, err))
            else:
                results[(cat_id, seq)] = text

    total_bytes = 0
    for cat in data["categories"]:
        items = [
            [it["seq"], results.get((cat["id"], it["seq"]), "")]
            for it in cat["items"]
        ]
        shard = {"cat": cat["id"], "items": items}
        blob = json.dumps(shard, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(blob) > 3_500_000:
            # Split oversized shards (01/02) so each file can be pushed via
            # the GitHub connector, whose request body limit rejects ~5MB+.
            sizes = [len(json.dumps(x, ensure_ascii=False).encode()) for x in items]
            acc, cut = 0, len(items) // 2
            for i, sz in enumerate(sizes):
                acc += sz
                if acc >= sum(sizes) / 2:
                    cut = i + 1
                    break
            for suffix, part in (("a", items[:cut]), ("b", items[cut:])):
                part_blob = json.dumps(
                    {"cat": cat["id"], "items": part},
                    ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                (out / f"{cat['id']}{suffix}.json").write_bytes(part_blob)
                total_bytes += len(part_blob)
            (out / f"{cat['id']}.json").unlink(missing_ok=True)
        else:
            (out / f"{cat['id']}.json").write_bytes(blob)
            total_bytes += len(blob)
        chars = sum(len(t) for _, t in items)
        print(f"{cat['id']} {cat['name']}: {len(items)} items, {chars:,} chars, {len(blob):,} bytes")

    empty = sum(1 for t in results.values() if not t)
    print(f"total: {len(results)} extracted, {len(failures)} failed, {empty} empty, "
          f"{total_bytes:,} bytes in {out}")
    for cat_id, seq, err in failures:
        print(f"FAIL {cat_id} {seq}: {err}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
