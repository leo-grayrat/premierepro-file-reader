#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_assemble.py — 确认序列→轨道组→轨道的装配关系（只读）。"""
from __future__ import annotations
import sys
import xml.etree.ElementTree as ET

def local(t): return t.rsplit("}", 1)[1] if "}" in t else t
def attrs(el): return {k.split('}')[-1]: v for k, v in el.attrib.items()}

def show(el, d=0, md=3):
    a = attrs(el)
    txt = f" text={el.text.strip()[:60]!r}" if el.text and el.text.strip() else ""
    print("  " * d + f"<{local(el.tag)}> {a}{txt}")
    if d < md:
        for c in el:
            show(c, d + 1, md)

def main(path):
    root = ET.parse(path).getroot()
    all_els = list(root.iter())

    seqdef = [e for e in all_els if local(e.tag) == "Sequence" and "ObjectUID" in attrs(e)][0]
    print("=== Sequence 定义内 TrackGroups 子树 ===")
    for tg in seqdef.iter():
        if local(tg.tag) == "TrackGroups":
            show(tg, 0, 3)
            break

    vtg = [e for e in all_els if local(e.tag) == "VideoTrackGroup"][0]
    print("\n=== VideoTrackGroup 子树 (深度3) ===")
    show(vtg, 0, 3)

    # 谁引用了 VideoClipTrack 的 UUID
    track_uuid = attrs([e for e in all_els if local(e.tag) == "VideoClipTrack"][0]).get("ObjectUID")
    print(f"\n=== 引用 UUID {track_uuid[:8]}... 的元素 ===")
    for e in all_els:
        a = attrs(e)
        for k, v in a.items():
            if v == track_uuid:
                print(f"  <{local(e.tag)}> attr {k} = {v}")
        # 子元素值引用
        for c in e:
            if local(c.tag) in ("ObjectRef", "ObjectURef") and c.text and c.text.strip() == track_uuid:
                print(f"  <{local(e.tag)}> 子元素 <{local(c.tag)}> = {track_uuid[:8]}...")

if __name__ == "__main__":
    main(sys.argv[1])
