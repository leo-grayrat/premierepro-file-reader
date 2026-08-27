#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_media.py — 找媒体路径字段 & 序列定义子树（只读）。"""
from __future__ import annotations
import sys, re
import xml.etree.ElementTree as ET

def local(t): return t.rsplit("}", 1)[1] if "}" in t else t
def attrs(el): return {k.split('}')[-1]: v for k, v in el.attrib.items()}

def main(path):
    root = ET.parse(path).getroot()
    all_els = list(root.iter())

    # 1) 类似路径的文本
    path_re = re.compile(r"([A-Za-z]:[\\/].*?\.\w{2,5}|/Volumes/.+|\\\\[\w.]+\\[^<]+)", re.I)
    hits = {}
    for e in all_els:
        if e.text and e.text.strip():
            m = path_re.search(e.text.strip())
            if m:
                hits.setdefault(local(e.tag) + "|" + "".join(a for a in attrs(e) if a in ("ClassID",)), []).append((local(e.tag), e.text.strip()[:100]))
    print("=== 含路径文本的元素 ===")
    for k, v in list(hits.items())[:12]:
        print(" ", k, "->", v[0][1] if v else "")

    # 2) MasterClip 定义节点（有子节点的、或带 ObjectID 的）
    defs = [e for e in all_els if local(e.tag) == "MasterClip" and len(e) > 0]
    print(f"\n=== MasterClip 带子节点: {len(defs)} ===")
    if defs:
        def show(el, d=0, md=2):
            a = attrs(el)
            txt = f" text={el.text.strip()[:70]!r}" if el.text and el.text.strip() else ""
            print("  " * d + f"<{local(el.tag)}> {a}{txt}")
            if d < md:
                for c in el: show(c, d + 1, md)
        show(defs[0])

    # 3) 序列定义节点（ObjectUID 版）子树
    seqdefs = [e for e in all_els if local(e.tag) == "Sequence" and "ObjectUID" in attrs(e)]
    print(f"\n=== Sequence 定义节点: {len(seqdefs)} ===")
    if seqdefs:
        def show(el, d=0, md=2):
            a = attrs(el)
            txt = f" text={el.text.strip()[:70]!r}" if el.text and el.text.strip() else ""
            print("  " * d + f"<{local(el.tag)}> {a}{txt}")
            if d < md:
                for c in el: show(c, d + 1, md)
        show(seqdefs[0])

if __name__ == "__main__":
    main(sys.argv[1])
