#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_structure.py — 探查 Sequence 内部层级嵌套（辅助确认对象模型，非最终解析器）"""
from __future__ import annotations
import sys, xml.etree.ElementTree as ET

def local(tag): return tag.rsplit("}", 1)[1] if "}" in tag else tag

def probe(path, seq_idx=0, depth=4):
    tree = ET.parse(path)
    root = tree.getroot()
    seqs = [e for e in root.iter() if local(e.tag) == "Sequence"]
    print(f"共找到 Sequence 节点: {len(seqs)}")
    if not seqs: return
    seq = seqs[seq_idx]
    ind = 0
    def walk(el, d):
        nonlocal ind
        attrs = {k.split('}')[-1]: v for k, v in el.attrib.items()}
        info = ""
        if "ObjectUUID" in attrs: info += f" uuid={attrs['ObjectUUID'][:8]}"
        if "Version" in attrs: info += f" ver={attrs['Version']}"
        print("  " * d + f"<{local(el.tag)}>{info}  [children={len(el)}]")
        if d < depth:
            for c in el:
                walk(c, d + 1)
    walk(seq, 0)

if __name__ == "__main__":
    probe(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 0,
          int(sys.argv[3]) if len(sys.argv) > 3 else 4)
