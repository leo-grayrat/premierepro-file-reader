#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_resolve.py — 解析引用目标 & 素材字段（只读）。"""
from __future__ import annotations
import sys, collections
import xml.etree.ElementTree as ET

def local(t): return t.rsplit("}", 1)[1] if "}" in t else t

def attrs(el):
    return {k.split('}')[-1]: v for k, v in el.attrib.items()}

def main(path, uuids, ids):
    root = ET.parse(path).getroot()
    all_els = list(root.iter())
    # 1) 按 UUID 找
    for u in uuids:
        hits = [e for e in all_els if attrs(e).get("ObjectUID") == u]
        print(f"--- UUID {u[:8]}... 命中 {len(hits)} ---")
        for e in hits[:3]:
            print(f"    <{local(e.tag)}> {attrs(e)}")
    # 2) 按数字 ID 找
    for i in ids:
        hits = [e for e in all_els if attrs(e).get("ObjectID") == str(i)]
        print(f"--- ObjectID {i} 命中 {len(hits)} ---")
        for e in hits[:2]:
            print(f"    <{local(e.tag)}> {attrs(e)}")
    # 3) ObjectRef 指向该 ID 的引用方统计（哪些标签引用了）
    for i in ids:
        refs = collections.Counter()
        for e in all_els:
            if attrs(e).get("ObjectRef") == str(i):
                refs[local(e.tag)] += 1
        print(f"--- ObjectRef={i} 被这些标签引用: {dict(refs)}")
    # 4) ProjectItem 示例
    els = [e for e in all_els if local(e.tag) == "ProjectItem"]
    if els:
        print(f"--- ProjectItem 第一个 (depth2) ---")
        def show(el, d=0, md=2):
            a = attrs(el)
            txt = f" text={el.text.strip()[:80]!r}" if el.text and el.text.strip() else ""
            print("  " * d + f"<{local(el.tag)}> {a}{txt}")
            if d < md:
                for c in el: show(c, d + 1, md)
        show(els[0])

if __name__ == "__main__":
    uuids = sys.argv[2].split(",") if len(sys.argv) > 2 and sys.argv[2] else []
    ids = [int(x) for x in sys.argv[3].split(",")] if len(sys.argv) > 3 and sys.argv[3] else []
    main(sys.argv[1], uuids, ids)
