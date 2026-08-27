#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_detail.py — 细看关键节点的物理子结构（只读打印，不写文件）。"""
from __future__ import annotations
import sys, collections
import xml.etree.ElementTree as ET

def local(t): return t.rsplit("}", 1)[1] if "}" in t else t

def show_el(el, depth=0, maxdepth=2, show_attrs=True):
    a = {k.split('}')[-1]: v for k, v in el.attrib.items()}
    extra = f" {a}" if (show_attrs and a) else ""
    txt = ""
    if el.text and el.text.strip():
        txt = f" text={el.text.strip()[:60]!r}"
    print("  " * depth + f"<{local(el.tag)}>{extra}{txt} [{len(el)} kids]")
    if depth < maxdepth:
        for c in el:
            show_el(c, depth + 1, maxdepth, show_attrs)

def main(path, target, idx=0, maxdepth=3):
    root = ET.parse(path).getroot()
    els = [e for e in root.iter() if local(e.tag) == target]
    print(f"<{target}> 总数 {len(els)}，显示第 {idx} 个，深度 {maxdepth}")
    if idx < len(els):
        show_el(els[idx], 0, maxdepth)

if __name__ == "__main__":
    t = sys.argv[2] if len(sys.argv) > 2 else "VideoClipTrackItem"
    maxd = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    main(sys.argv[1], t, 0, maxd)
