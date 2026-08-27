#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
analyze.py — 多样本差分分析（通式验证）

对一批 .prproj 样本做流式统计（内存安全，可处理 100MB+ 大文件）：
- 元素名 → 出现次数
- (ClassID, Version) 组合分布
- 语义节点（Sequence/TrackGroup/Track/TrackItem/MasterClip/SubClip/TranscriptClip）计数
输出汇总 JSON 到 output/analysis.json，用于验证「通式」跨样本一致性。

用法：python parser/analyze.py <样本目录或文件...> [--out output/analysis.json]
"""
from __future__ import annotations

import argparse
import collections
import gzip
import io
import json
import sys
from pathlib import Path
import xml.etree.ElementTree as ET

SEMANTIC_TAGS = ("Sequence", "TrackGroup", "VideoTrackGroup", "AudioTrackGroup", "DataTrackGroup",
                 "VideoClipTrack", "AudioClipTrack", "AudioMixTrack", "CaptionDataClipTrack",
                 "VideoClipTrackItem", "AudioClipTrackItem", "CaptionDataClipTrackItem",
                 "MasterClip", "SubClip", "TranscriptClip", "Markers", "ClipProjectItem",
                 "ProjectItem", "Media")


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[1] if "}" in tag else tag


def analyze_file(path: Path) -> dict:
    raw = path.read_bytes()
    if raw[:2] != b"\x1f\x8b":
        return {"file": path.name, "error": "not gzip"}
    try:
        xml_bytes = gzip.decompress(raw)
    except Exception as exc:  # noqa: BLE001
        return {"file": path.name, "error": f"decompress failed: {exc}"}

    tag_counts: collections.Counter[str] = collections.Counter()
    cv_counts: collections.Counter[tuple[str, str]] = collections.Counter()
    sem_counts: collections.Counter[str] = collections.Counter()
    ctx = ET.iterparse(io.BytesIO(xml_bytes), events=("start", "end"))
    for event, el in ctx:
        if event == "end":
            t = local(el.tag)
            tag_counts[t] += 1
            a = {k.split("}")[-1]: v for k, v in el.attrib.items()}
            if "ClassID" in a or "Version" in a:
                cv_counts[(a.get("ClassID", ""), a.get("Version", ""))] += 1
            if t in SEMANTIC_TAGS:
                sem_counts[t] += 1
            el.clear()
    return {
        "file": path.name,
        "size_bytes": raw.__len__(),
        "xml_bytes": len(xml_bytes),
        "element_total": sum(tag_counts.values()),
        "element_kinds": len(tag_counts),
        "top_tags": tag_counts.most_common(25),
        "classid_version_combos": len(cv_counts),
        "top_classid_version": cv_counts.most_common(20),
        "semantic_counts": dict(sem_counts),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+", type=Path, help="样本文件或目录")
    ap.add_argument("--out", type=Path, default=Path("output/analysis.json"))
    args = ap.parse_args()

    files: list[Path] = []
    for p in args.paths:
        if p.is_dir():
            files.extend(sorted(p.rglob("*.prproj"), key=lambda f: f.stat().st_size))
        else:
            files.append(p)

    results = []
    for f in files:
        print(f"[分析] {f.name} ({f.stat().st_size/1024/1024:.1f} MB)...", file=sys.stderr)
        results.append(analyze_file(f))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] 分析完成，共 {len(results)} 个样本 -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
