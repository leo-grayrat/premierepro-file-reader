#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_ids.py — 探查 Sequence / TrackGroup / Track / TrackItem 的 ID 引用关系"""
from __future__ import annotations
import sys, re, xml.etree.ElementTree as ET

def local(tag): return tag.rsplit("}", 1)[1] if "}" in tag else tag

def dump_tag_attrs(root, tagname, maxn=3, showtext=False):
    els = [e for e in root.iter() if local(e.tag) == tagname]
    print(f"\n===== <{tagname}> 共 {len(els)} 个 =====")
    for e in els[:maxn]:
        attrs = {k.split('}')[-1]: v for k, v in e.attrib.items()}
        print(f"  attrs: {attrs}")
        if showtext and e.text and e.text.strip():
            print(f"    text: {e.text.strip()[:120]!r}")
        # 第一层子元素名
        kids = [local(c.tag) for c in e]
        if kids:
            from collections import Counter
            print(f"    children: {dict(Counter(kids))}")

def main(path):
    tree = ET.parse(path); root = tree.getroot()
    for t in ["Sequence", "VideoTrackGroup", "AudioTrackGroup", "VideoClipTrack",
              "VideoClipTrackItem", "MasterClip", "ClipProjectItem"]:
        dump_tag_attrs(root, t, maxn=2, showtext=True)

    # 收集所有带 ID 的属性名，看引用字段
    id_attrs = {}
    for e in root.iter():
        for k, v in e.attrib.items():
            kn = k.split('}')[-1]
            if kn in ("ObjectUUID", "ObjectID", "Ref", "SequenceID") or "ID" in kn or "Ref" in kn or "UUID" in kn:
                id_attrs.setdefault(kn, 0)
                id_attrs[kn] += 1
    print("\n===== 出现过的 ID/引用类属性 =====")
    for k, v in sorted(id_attrs.items(), key=lambda kv: -kv[1])[:30]:
        print(f"  {k}: {v}")

if __name__ == "__main__":
    main(sys.argv[1])
