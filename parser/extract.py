#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract.py — 正式解析器（L0 通式版）

通式设计（不拟合单个文件）：
1. .prproj = gzip 包裹的 XML；用流式 iterparse 扫描，内存安全（可处理 ~100MB 大工程）。
2. XML 是「扁平 + ID 引用」结构：定义节点带 ObjectID(数字)/ObjectUID(UUID)，
   引用节点带 ObjectRef(数字)/ObjectURef(UUID)。
3. 先建 ID 索引（by_id / by_uid / by_uref），再按引用链重建语义树：
   Sequence → TrackGroups → 轨道组 → Tracks → 轨道 → TrackItems → 剪辑项 → 素材(Master/SubClip)。
4. 元素名 → 语义角色的映射放在 schema/schema.json，核心逻辑按表驱动，支持版本差异。

用法：
    python parser/extract.py <样本.prproj> [--out output/<名>.json] [--report]

约束：样本只读；产物写 output/。
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field, asdict
from pathlib import Path
import xml.etree.ElementTree as ET

# ---- Premiere 时间常量 ----
TICKS_PER_SECOND = 254016000000  # Premiere 标准时间刻度

# ---- 语义角色映射（通式核心；细节见 schema/schema.json）----
TRACK_GROUP_TAGS = {"VideoTrackGroup": "video", "AudioTrackGroup": "audio", "DataTrackGroup": "data"}
TRACK_TAGS = {
    "VideoClipTrack": "video", "AudioClipTrack": "audio", "AudioMixTrack": "audio_mix",
    "CaptionDataClipTrack": "caption", "DataClipTrack": "data",
}
ITEM_TAGS = {
    "VideoClipTrackItem": "video", "AudioClipTrackItem": "audio",
    "CaptionDataClipTrackItem": "caption", "DataClipTrackItem": "data",
}
MEDIA_TAGS = {"MasterClip", "SubClip", "AudioClip", "VideoClip"}
TRANSITION_TAGS = {"VideoTransitionTrackItem": "video", "AudioTransitionTrackItem": "audio"}
MEDIA_TYPE_NAMES = {
    "228cda18-3625-4d2d-951e-348879e4ed93": "video",
    "80b8e3d5-6dca-4195-aefb-cb5f407ab009": "audio",
    "d8143ffe-eec4-4d2a-a909-d5f7bf094dc5": "data",
}

# 引用相关属性名
ID_ATTRS = ("ObjectID", "ObjectUID", "ObjectURef", "ObjectRef", "Index", "ClassID", "Version")


# ============================================================
# 轻量节点图
# ============================================================
@dataclass
class Node:
    """一个定义/引用节点（含 4 层内紧凑子树）。"""
    tag: str
    order: int
    attrs: dict = field(default_factory=dict)
    subtree: dict = field(default_factory=dict)  # {"t": tag, "a": attrs, "x": text, "c": [children]}

    @property
    def object_id(self): return self.attrs.get("ObjectID")
    @property
    def object_uid(self): return self.attrs.get("ObjectUID")
    @property
    def object_uref(self): return self.attrs.get("ObjectURef")
    @property
    def object_ref(self): return self.attrs.get("ObjectRef")
    @property
    def class_id(self): return self.attrs.get("ClassID")
    @property
    def version(self): return self.attrs.get("Version")

    def find_leaves(self, tag: str) -> list[str]:
        """在子树中找所有名为 tag 的叶子文本。"""
        out: list[str] = []

        def walk(n: dict):
            if n.get("t") == tag and n.get("x") is not None:
                out.append(n["x"])
            for c in n.get("c", []):
                walk(c)
        walk(self.subtree)
        return out

    def find_refs(self) -> list[tuple[str, str, str]]:
        """子树中所有带 ObjectRef/ObjectURef 的 (标签, 引用值, 类型 ref|uref)，按文档序。"""
        return [(t, r, k) for t, r, k, _ in self.find_refs_detailed()]

    def find_refs_detailed(self) -> list[tuple[str, str, str, dict]]:
        """同 find_refs，但附带每个引用节点的属性（可提取 Index 等在包装节点上的字段）。"""
        out: list[tuple[str, str, str, dict]] = []

        def walk(n: dict):
            a = n.get("a", {})
            if "ObjectRef" in a:
                out.append((n.get("t", ""), a["ObjectRef"], "ref", a))
            if "ObjectURef" in a:
                out.append((n.get("t", ""), a["ObjectURef"], "uref", a))
            for c in n.get("c", []):
                walk(c)
        walk(self.subtree)
        return out

    def find_uid_children(self) -> list[tuple[str, str]]:
        """子树中带 ObjectUID 的（嵌套定义，如 ClipProjectItem → MasterClip）。"""
        out: list[tuple[str, str]] = []

        def walk(n: dict):
            a = n.get("a", {})
            if "ObjectUID" in a:
                out.append((n.get("t", ""), a["ObjectUID"]))
            for c in n.get("c", []):
                walk(c)
        walk(self.subtree)
        return out

    def resolve_ref(self, ref: str, kind: str) -> "Node | None":
        """按引用类型解析：ref(数字 ObjectID) / uref(UUID ObjectUID)。"""
        return self.by_uid.get(ref) if kind == "uref" else self.by_id.get(ref)


class LightGraph:
    def __init__(self):
        self.by_id: dict[str, list[Node]] = {}
        self.by_uid: dict[str, Node] = {}
        self.by_uref: dict[str, Node] = {}
        self.all: list[Node] = []
        self.tag_counts: Counter = Counter()

    def add(self, n: Node):
        if n.object_id:
            self.by_id.setdefault(n.object_id, []).append(n)
        if n.object_uid:
            self.by_uid[n.object_uid] = n
        if n.object_uref:
            self.by_uref[n.object_uref] = n
        self.all.append(n)
        self.tag_counts[n.tag] += 1

    def resolve(self, ref: str) -> Node | None:
        """ObjectRef(数字) → 定义节点（按文档序取第一个）。"""
        lst = self.by_id.get(ref)
        return lst[0] if lst else None

    def resolve_uid(self, uid: str) -> Node | None:
        """ObjectURef(UUID) → 定义节点（按 ObjectUID）。"""
        return self.by_uid.get(uid)

    def resolve_ref(self, ref: str, kind: str, prefer: str | None = None) -> Node | None:
        """按引用类型解析：ref(数字 ObjectID) / uref(UUID ObjectUID)。
        ObjectID 跨命名空间复用（Column 与内容共用计数器），消歧规则：
        1) prefer 标签匹配；2) 非 Column 候选优先；3) 按文档序取第一个。"""
        if kind == "uref":
            return self.by_uid.get(ref)
        lst = self.by_id.get(ref)
        if not lst:
            return None
        if prefer:
            for n in lst:
                if n.tag == prefer:
                    return n
        non_cols = [n for n in lst if not n.tag.endswith("Column")]
        return (non_cols or lst)[0]


def _capture(el: ET.Element, depth: int = 4) -> dict:
    """把元素压缩成紧凑 dict（只保留引用属性 + 叶子文本），深度限制。"""
    a = {k.split("}")[-1]: v for k, v in el.attrib.items()}
    a = {k: v for k, v in a.items() if k in ID_ATTRS}
    node: dict = {"t": local(el.tag)}
    if a:
        node["a"] = a
    kids = list(el)
    if kids:
        if depth > 0:
            node["c"] = [_capture(c, depth - 1) for c in kids if _interesting_children(c)]
    elif el.text and el.text.strip():
        node["x"] = el.text.strip()
    return node


def _interesting_children(el: ET.Element) -> bool:
    if el.text and el.text.strip():
        return True
    a = {k.split("}")[-1]: v for k, v in el.attrib.items()}
    return bool(a) or len(list(el)) > 0


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[1] if "}" in tag else tag


def is_interesting(el: ET.Element) -> bool:
    a = {k.split("}")[-1]: v for k, v in el.attrib.items()}
    return bool(a.get("ObjectID") or a.get("ObjectUID") or a.get("ObjectURef"))


def scan(xml_bytes: bytes) -> LightGraph:
    """流式扫描：提取所有定义/引用节点，边扫边释放（大文件安全）。"""
    graph = LightGraph()
    ctx = ET.iterparse(io.BytesIO(xml_bytes), events=("end",))
    order = 0
    for _, el in ctx:
        if is_interesting(el):
            a = {k.split("}")[-1]: v for k, v in el.attrib.items()}
            top = {k: v for k, v in a.items() if k in ID_ATTRS}
            node = Node(tag=local(el.tag), order=order, attrs=top)
            node.subtree = {"t": node.tag, "a": top}
            kids = list(el)
            if kids:
                node.subtree["c"] = [_capture(c, 3) for c in kids if _interesting_children(c)]
            elif el.text and el.text.strip():
                node.subtree["x"] = el.text.strip()
            graph.add(node)
            order += 1
            # 释放内存：清掉已记录节点的子树
            for child in kids:
                el.remove(child)
    return graph


# ============================================================
# 语义重建：引用图 → 语义模型
# ============================================================
def ticks_to_seconds(t: str) -> float | None:
    try:
        return round(int(t) / TICKS_PER_SECOND, 6)
    except (ValueError, TypeError):
        return None


def tc(seconds: float | None, fps: float | None) -> str | None:
    if seconds is None or not fps:
        return None
    total = int(round(seconds * fps))
    ff = int(total % fps)
    ss = (total // int(fps)) % 60
    mm = (total // (int(fps) * 60)) % 60
    hh = total // (int(fps) * 3600)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def _first(seq: list[str]) -> str | None:
    return seq[0] if seq else None


def build_model(graph: LightGraph, source_file: str) -> dict:
    seq_defs = [n for n in graph.all if n.tag == "Sequence" and n.object_uid]
    sequences = []
    for seq in seq_defs:
        name = _first(seq.find_leaves("Name")) or f"Sequence-{seq.object_uid[:8]}"
        groups = []
        # 序列 → 轨道组：TrackGroups → TrackGroup{Index, Second ObjectRef}
        for tg_tag, ref, rkind in seq.find_refs():
            group_node = graph.resolve_ref(ref, rkind)
            if group_node is None:
                continue
            kind = TRACK_GROUP_TAGS.get(group_node.tag)
            if kind is None:
                continue
            groups.append((tg_tag, ref, group_node, kind))
        # 组内轨道
        track_groups = []
        for tg_tag, ref, gnode, kind in groups:
            tracks = []
            for t_tag, t_ref, t_kind, t_attr in gnode.find_refs_detailed():
                track_node = graph.resolve_ref(t_ref, t_kind)
                if track_node is None:
                    continue
                tkind = TRACK_TAGS.get(track_node.tag)
                if tkind is None:
                    continue
                clips = []
                transitions = []
                for it_tag, it_ref, it_kind, it_attr in track_node.find_refs_detailed():
                    item_node = graph.resolve_ref(it_ref, it_kind)
                    if item_node is None:
                        continue
                    if item_node.tag in ITEM_TAGS:
                        start = ticks_to_seconds(_first(item_node.find_leaves("Start")))
                        end = ticks_to_seconds(_first(item_node.find_leaves("End")))
                        frame_rect = _first(item_node.find_leaves("FrameRect"))
                        src_ref = None
                        for s_tag, s_ref, s_kind in item_node.find_refs():
                            sn = graph.resolve_ref(s_ref, s_kind)
                            if sn is not None and sn.tag in MEDIA_TAGS:
                                src_ref = (s_ref, s_kind)
                                break
                        src_node = graph.resolve_ref(*src_ref) if src_ref else None
                        clips.append({
                            "index": it_attr.get("Index") or item_node.object_id,
                            "object_id": item_node.object_id,
                            "start_s": start, "end_s": end,
                            "duration_s": round(end - start, 6) if start is not None and end is not None else None,
                            "start_tc": tc(start, _fps(gnode)),
                            "end_tc": tc(end, _fps(gnode)),
                            "frame_rect": frame_rect,
                            "source_ref": src_ref[0] if src_ref else None,
                            "source_kind": src_node.tag if src_node else None,
                            "effects": _extract_effects(graph, item_node),
                            "motion": _clip_motion(graph, item_node),
                            "text_layer": _clip_text_layer(graph, item_node),
                        })
                    elif item_node.tag in TRANSITION_TAGS:
                        start = ticks_to_seconds(_first(item_node.find_leaves("Start")))
                        end = ticks_to_seconds(_first(item_node.find_leaves("End")))
                        is_audio = item_node.tag == "AudioTransitionTrackItem"
                        tr: dict = {
                            "index": it_attr.get("Index"),
                            "object_id": item_node.object_id,
                            "kind": TRANSITION_TAGS[item_node.tag],
                            "display_name": _first(item_node.find_leaves("DisplayName")),
                            "match_name": _first(item_node.find_leaves("MatchName")),
                            "start_s": start, "end_s": end,
                            "duration_s": round(end - start, 6) if start is not None and end is not None else None,
                            "start_tc": tc(start, _fps(gnode)),
                            "end_tc": tc(end, _fps(gnode)),
                            "alignment": _first(item_node.find_leaves("Alignment")),
                            "has_outgoing_clip": _first(item_node.find_leaves("HasOutgoingClip")),
                            "has_incoming_clip": _first(item_node.find_leaves("HasIncomingClip")),
                        }
                        if is_audio:
                            tr.update({
                                "fade_shape_type": _first(item_node.find_leaves("FadeShapeType")),
                                "fade_shape_value": _first(item_node.find_leaves("FadeShapeValue")),
                                "crossfade_symmetry": _first(item_node.find_leaves("CrossfadeSymmetry")),
                                "channel_type": _first(item_node.find_leaves("ChannelType")),
                                "audio_channel_layout": _first(item_node.find_leaves("AudioChannelLayout")),
                            })
                        else:
                            tr.update({
                                "start_percent": _first(item_node.find_leaves("StartPercent")),
                                "end_percent": _first(item_node.find_leaves("EndPercent")),
                                "border_width": _first(item_node.find_leaves("BorderWidth")),
                                "border_color": _first(item_node.find_leaves("BorderColor")),
                                "switch_sources": _first(item_node.find_leaves("SwitchSources")),
                                "reverse": _first(item_node.find_leaves("Reverse")),
                                "direction": _first(item_node.find_leaves("Direction")),
                                "anti_alias_quality": _first(item_node.find_leaves("AntiAliasQuality")),
                            })
                        # 滤波器组件：MatchName/类型/内部 Component 名/参数(动画曲线起点)
                        for fc_tag, fc_ref, fc_kind in item_node.find_refs():
                            fcn = graph.resolve_ref(fc_ref, fc_kind)
                            if fcn is None or fcn.tag not in ("VideoFilterComponent", "AudioFilterComponent"):
                                continue
                            tr["filter_match_name"] = _first(fcn.find_leaves("MatchName"))
                            tr["filter_type"] = (_first(fcn.find_leaves("VideoFilterType"))
                                                  or _first(fcn.find_leaves("AudioFilterType")))
                            tr["filter_display_name"] = _first(fcn.find_leaves("DisplayName"))
                            # Component→Params→Param：子树中的引用(Param ObjectRef→VideoComponentParam 等)
                            params = []
                            for _t3, _r3, _k3 in fcn.find_refs():
                                if _t3 not in ("Param",):
                                    continue
                                pn = graph.resolve_ref(_r3, _k3)
                                if pn is None or pn.tag not in ("VideoComponentParam", "PointComponentParam", "ComponentParam"):
                                    continue
                                kf = _first(pn.find_leaves("StartKeyframe"))
                                kf_parts = kf.split(",") if kf else []
                                params.append({
                                    "name": _first(pn.find_leaves("Name")),
                                    "parameter_id": _first(pn.find_leaves("ParameterID")),
                                    "control_type": _first(pn.find_leaves("ParameterControlType")),
                                    "keyframe_time_ticks": kf_parts[0] if kf_parts else None,
                                    "keyframe_value": kf_parts[1] if len(kf_parts) > 1 else None,
                                    "lower_bound": _first(pn.find_leaves("LowerBound")),
                                    "upper_bound": (_first(pn.find_leaves("UpperBound"))
                                                    or _first(pn.find_leaves("UpperUIBound"))),
                                })
                            tr["params"] = params
                            break
                        transitions.append(tr)
                # 转场→邻接剪辑归属：出点≈转场入点(出剪辑) / 入点≈转场出点(入剪辑)
                for tr in transitions:
                    out_cl = in_cl = None
                    for c in clips:
                        if c["end_s"] is not None and tr["start_s"] is not None and abs(c["end_s"] - tr["start_s"]) < 0.05:
                            out_cl = c
                        if c["start_s"] is not None and tr["end_s"] is not None and abs(c["start_s"] - tr["end_s"]) < 0.05:
                            in_cl = c
                    tr["outgoing_clip_index"] = out_cl["index"] if out_cl else None
                    tr["outgoing_clip_object_id"] = out_cl["object_id"] if out_cl else None
                    tr["outgoing_source_ref"] = out_cl["source_ref"] if out_cl else None
                    tr["incoming_clip_index"] = in_cl["index"] if in_cl else None
                    tr["incoming_clip_object_id"] = in_cl["object_id"] if in_cl else None
                    tr["incoming_source_ref"] = in_cl["source_ref"] if in_cl else None
                tracks.append({
                    "kind": tkind, "index": t_attr.get("Index"),
                    "object_uid": track_node.object_uid or (track_node.object_id),
                    "clip_count": len(clips),
                    "clips": clips,
                    "transitions": transitions,
                })
            track_groups.append({
                "kind": kind, "object_id": gnode.object_id,
                "frame_rate": _fps(gnode),
                "frame_rect": _first(gnode.find_leaves("FrameRect")),
                "media_type": MEDIA_TYPE_NAMES.get(_first(gnode.find_leaves("MediaType")), None),
                "tracks": tracks,
            })
        sequences.append({"name": name, "uid": seq.object_uid, "track_groups": track_groups})

    media = build_media(graph)
    captions = build_captions(graph)
    markers = build_markers(graph)
    labels = build_labels(graph)
    transitions_flat = []
    for seq in sequences:
        for g in seq["track_groups"]:
            for t in g["tracks"]:
                for tr in t["transitions"]:
                    transitions_flat.append({**tr, "sequence": seq["name"], "track_index": t["index"]})
    stats = {
        "source_file": source_file,
        "node_count": len(graph.all),
        "tag_counts": dict(graph.tag_counts.most_common(30)),
        "sequence_count": len(sequences),
        "track_count": sum(len(g["tracks"]) for s in sequences for g in s["track_groups"]),
        "clip_count": sum(len(t["clips"]) for s in sequences for g in s["track_groups"] for t in g["tracks"]),
        "media_masterclip_count": len(media["master_clips"]),
        "media_subclip_count": len(media["sub_clips"]),
        "caption_count": len(captions["transcripts"]),
        "caption_item_count": len(captions["caption_items"]),
        "title_text_count": len(captions.get("graphic_texts", [])),
        "marker_count": len(markers),
        "transition_count": len(transitions_flat),
        "effect_count": sum(len(c.get("effects", [])) for s in sequences for g in s["track_groups"]
                            for t in g["tracks"] for c in t["clips"]),
        "label_count": len(labels),
    }
    return {
        "schema_version": "0.2",
        "project": {"name": Path(source_file).stem},
        "sequences": sequences,
        "media": media,
        "captions": captions,
        "markers": markers,
        "transitions": transitions_flat,
        "labels": labels,
        "stats": stats,
    }


def _fps(group_node: Node) -> float | None:
    fr = _first(group_node.find_leaves("FrameRate"))
    if not fr:
        return None
    try:
        return round(TICKS_PER_SECOND / int(fr), 3)
    except (ValueError, ZeroDivisionError):
        return None


def build_media(graph: LightGraph) -> dict:
    masters, subs = [], []
    for n in graph.all:
        if n.tag == "MasterClip" and n.object_uid:
            name = _first(n.find_leaves("Name"))
            d = _media_details(graph, n)
            d["content_note"] = _content_note(d.get("kind"))
            masters.append({"uid": n.object_uid, "name": name, **d})
        elif n.tag == "SubClip" and n.object_id:
            name = _first(n.find_leaves("Name"))
            d = _media_details(graph, n)
            d["content_note"] = _content_note(d.get("kind"))
            subs.append({"object_id": n.object_id, "name": name, **d})
    return {"master_clips": masters, "sub_clips": subs}


def _content_note(kind: str | None) -> str | None:
    """生成类素材的说明：字幕/图形在 .prproj 内的文本存储情况（已全面探测，如实标注）。"""
    if kind == "生成字幕":
        return "字幕源素材：正文文本解码于「字幕」页签（Block/FormattedTextData），此素材本身不含文本"
    if kind == "生成图形":
        return "生成图形：文本不在素材内，存于时间线剪辑的文本层（AE.ADBE Text，见序列时间线「大字幕」列）"
    return None


def _media_kind(path: str | None, title: str | None) -> str:
    """媒体类型识别：生成媒体(数字路径)/字幕/图形/按扩展名的视频图像音频。"""
    if title == "合成字幕":
        return "生成字幕"
    if title == "图形":
        return "生成图形"
    if not path or path.strip().isdigit():
        return "生成媒体"
    ext = Path(path).suffix.lower()
    if ext in (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".ts", ".mts"):
        return "视频"
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".psd"):
        return "图像"
    if ext in (".wav", ".mp3", ".aac", ".m4a", ".flac", ".ogg"):
        return "音频"
    if ext in (".srt", ".ass", ".vtt", ".xml"):
        return "字幕文件"
    return "素材"


def _media_details(graph: LightGraph, node: Node) -> dict:
    """素材详情：BFS 找 Media → 路径/Title + VideoStream → 分辨率/时长/帧率/编码 + 类型识别。"""
    media = None
    seen: set[int] = set()
    frontier = [node]
    for _ in range(8):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                t = graph.resolve_ref(ref, kind)
                if t is None:
                    continue
                if t.tag == "Media":
                    media = t
                    break
                nxt.append(t)
            if media:
                break
        if media:
            break
        frontier = nxt
    if media is None:
        return {}
    d: dict = {}
    d["title"] = _first(media.find_leaves("Title"))
    path = _first(media.find_leaves("ActualMediaFilePath")) or _first(media.find_leaves("FilePath"))
    d["media_path"] = path
    d["kind"] = _media_kind(path, d.get("title"))
    for tag, ref, kind in media.find_refs():
        t = graph.resolve_ref(ref, kind)
        if t is not None and t.tag == "VideoStream":
            fr = _first(t.find_leaves("FrameRate"))
            dur = _first(t.find_leaves("Duration"))
            rect = _first(t.find_leaves("FrameRect"))
            d["resolution"] = rect
            d["duration_s"] = ticks_to_seconds(dur) if dur else None
            try:
                d["fps"] = round(TICKS_PER_SECOND / int(fr), 3) if fr else None
            except (ValueError, ZeroDivisionError):
                d["fps"] = None
            d["codec"] = _first(t.find_leaves("CodecType"))
            break
    return d


def _media_path(graph: LightGraph, node: Node) -> str | None:
    """沿引用链 BFS 找媒体路径：MasterClip → Clip → VideoClip → VideoMediaSource → MediaSource → Media(FilePath)。"""
    seen: set[int] = set()
    frontier = [node]
    for _ in range(10):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                target = graph.resolve_ref(ref, kind)
                if target is None:
                    continue
                if target.tag == "Media":
                    path = _first(target.find_leaves("ActualMediaFilePath")) or _first(target.find_leaves("FilePath"))
                    if path:
                        return path
                nxt.append(target)
        frontier = nxt
    return None


def _find_transcript_ref(graph: LightGraph, node: Node, max_hops: int = 6) -> str | None:
    """从字幕项沿 SubClip → … BFS 找 TranscriptClip 引用（转写源）。"""
    seen: set[int] = set()
    frontier = [node]
    for _ in range(max_hops):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                target = graph.resolve_ref(ref, kind)
                if target is None:
                    continue
                if target.tag == "TranscriptClip":
                    return ref
                if target.tag in ("SubClip", "MasterClip", "TranscriptClip", "DataMediaSource"):
                    nxt.append(target)
        frontier = nxt
    return None


def _clip_motion(graph: LightGraph, item_node: Node) -> dict | None:
    """剪辑的 Motion/变换：沿引用链找 VideoFilterComponent 下的位置/缩放参数(归一化 0..1)。"""
    seen: set[int] = set()
    frontier = [item_node]
    motion = None
    for _ in range(8):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                t = graph.resolve_ref(ref, kind)
                if t is None:
                    continue
                for _t2, _r2, _k2 in t.find_refs():
                    pn = graph.resolve_ref(_r2, _k2)
                    if pn is None or pn.tag not in ("PointComponentParam", "VideoComponentParam", "ComponentParam"):
                        continue
                    name = _first(pn.find_leaves("Name"))
                    kf = _first(pn.find_leaves("StartKeyframe"))
                    if not kf:
                        continue
                    val = kf.split(",")[1] if "," in kf else None
                    if name in ("位置", "Position") and val:
                        motion = motion or {}
                        motion["position"] = val
                    elif name in ("缩放", "Scale") and val:
                        motion = motion or {}
                        motion["scale"] = val
                nxt.append(t)
        frontier = nxt
    return motion


def _clip_text_layer(graph: LightGraph, item_node: Node) -> dict | None:
    """视频轨文本层（大字幕/标题）：AE.ADBE Text 滤镜 → 源文本参数(StartKeyframeValue=FormattedTextData base64) → 解码。"""
    seen: set[int] = set()
    frontier = [item_node]
    for _ in range(8):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                t = graph.resolve_ref(ref, kind)
                if t is None:
                    continue
                mn = _first(t.find_leaves("MatchName"))
                if mn == "AE.ADBE Text" or (mn or "").endswith(".Text"):
                    obj: dict = {}
                    for _t2, _r2, _k2 in t.find_refs():
                        pn = graph.resolve_ref(_r2, _k2)
                        if pn is None:
                            continue
                        nm = _first(pn.find_leaves("Name"))
                        kf = _first(pn.find_leaves("StartKeyframe")) or ""
                        val = kf.split(",")[1] if "," in kf else None
                        if nm == "源文本":
                            b64 = _first(pn.find_leaves("StartKeyframeValue"))
                            if b64:
                                d = _decode_caption_payload(b64)
                                if d.get("text") or d.get("font"):
                                    obj.update(d)
                                # 字号由每 run 样式段 4.0 后 float 决定（六档金标准验证）；无则沿用 obj_scale 兜底
                                if obj.get("font_size") is None and obj.get("run_sizes"):
                                    obj["font_size"] = obj["run_sizes"][0]
                        elif nm == "位置" and val:
                            obj["obj_position"] = val
                        elif nm == "缩放" and val:
                            obj["obj_scale"] = val
                            # 组件缩放 = 默认字幕展示大小；仅当样式段无 float 字号时兜底(100→100px)
                            if obj.get("font_size") is None:
                                try:
                                    obj["font_size"] = round(float(val))
                                except (TypeError, ValueError):
                                    pass
                    if obj.get("text") or obj.get("font"):
                        obj["color"] = _hue_byte_to_hex(obj.get("hue_byte"))
                        return obj
                nxt.append(t)
        frontier = nxt
    return None


def _decode_param_value(raw: str | None):
    """StartKeyframe 值解码："时间ticks,值,插值,0,0,0,0,0" → 类型化值。
    支持：数字(100.)、布尔(true/false)、点坐标(0.5:0.5)、大整数/其他→原样字符串。"""
    if not raw:
        return None
    parts = raw.split(",")
    if len(parts) < 2:
        return None
    v = parts[1]
    if v == "true":
        return True
    if v == "false":
        return False
    if ":" in v and v.replace(":", "").replace(".", "").replace("-", "").isdigit():
        try:
            return [float(x) for x in v.split(":")]
        except ValueError:
            return v
    if v.endswith("."):
        v = v[:-1]
    try:
        return float(v)
    except ValueError:
        return v


_KF_EPOCH_TICKS = 914457600000000  # PR 关键帧时间基准（时间线 0s 对应 ticks）
_TICKS_PER_SEC = 254016000000


def _decode_value_str(v: str):
    """单值字符串解码（与 StartKeyframe 值同义）：数字/布尔/点坐标。"""
    if v == "true":
        return True
    if v == "false":
        return False
    if ":" in v and v.replace(":", "").replace(".", "").replace("-", "").isdigit():
        try:
            return [float(x) for x in v.split(":")]
        except ValueError:
            return v
    t = v[:-1] if v.endswith(".") else v
    try:
        return float(t)
    except ValueError:
        return v


def _parse_keyframes(raw: str | None) -> list[dict]:
    """解析 <Keyframes>：帧用 ';' 分隔，字段：时间ticks,值,插值类型,?,切线x,切线y,切线x2,切线y2,...
    插值类型：0=线性，5=贝塞尔（金标准验证：缓动帧=5）；时间换算减 PR 基准。"""
    if not raw:
        return []
    out: list[dict] = []
    for frame in raw.split(";"):
        frame = frame.strip()
        if not frame:
            continue
        f = frame.split(",")
        if len(f) < 3:
            continue
        try:
            t = int(f[0])
        except ValueError:
            continue
        out.append({
            "time_ticks": t,
            "time_s": round((t - _KF_EPOCH_TICKS) / _TICKS_PER_SEC, 6),
            "value": _decode_value_str(f[1]),
            "interp": int(f[2]) if f[2].lstrip("-").isdigit() else f[2],
            "interp_name": {"0": "linear", "5": "bezier"}.get(f[2], f[2]),
        })
    return out


def _extract_component_params(graph: LightGraph, fnode: Node, limit: int = 96) -> list[dict]:
    """一个滤镜组件的全量参数：直接找 filter 子树的 Param 引用（Component 为嵌套定义无 ObjectRef）。
    → {名称/ID/控制类型/值/上下界/是否动画}"""
    out: list[dict] = []
    for _t, _r, _k in fnode.find_refs():
        if _t != "Param":
            continue
        pn = graph.resolve_ref(_r, _k)
        if pn is None or not pn.tag.endswith("Param"):
            continue
        sk = _first(pn.find_leaves("StartKeyframe"))
        tv = _first(pn.find_leaves("IsTimeVarying"))
        kfs = _parse_keyframes(_first(pn.find_leaves("Keyframes")))
        out.append({
            "name": _first(pn.find_leaves("Name")),
            "id": _first(pn.find_leaves("ParameterID")),
            "control_type": _first(pn.find_leaves("ParameterControlType")),
            "value": _decode_param_value(sk),
            "start_keyframe": sk,
            "lower_bound": _first(pn.find_leaves("LowerBound")),
            "upper_bound": _first(pn.find_leaves("UpperBound")),
            "is_time_varying": (tv == "true") if tv else None,
            "has_arb_data": bool(_first(pn.find_leaves("StartKeyframeValue"))),
            "keyframes": kfs,
            "keyframe_count": len(kfs),
        })
        if len(out) >= limit:
            break
    return out


def _extract_effects(graph: LightGraph, item_node: Node, max_hops: int = 6, limit: int = 24,
                     with_params: bool = True) -> list[dict]:
    """剪辑项上的效果：沿 ComponentOwner → Components → 组件链 → VideoFilterComponent/AudioFilterComponent。
    with_params=True 时附带全量参数（通用提取器）。"""
    seen: set[int] = set()
    frontier = [item_node]
    out: list[dict] = []
    seen_nodes: set[int] = set()
    for _ in range(max_hops):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                target = graph.resolve_ref(ref, kind)
                if target is None:
                    continue
                if target.tag in ("VideoFilterComponent", "AudioFilterComponent"):
                    if id(target) in seen_nodes:
                        nxt.append(target)
                        continue
                    seen_nodes.add(id(target))
                    name = _first(target.find_leaves("MatchName")) or _first(target.find_leaves("DisplayName"))
                    eff = {
                        "kind": "video" if target.tag.startswith("Video") else "audio",
                        "match_name": _first(target.find_leaves("MatchName")),
                        "display_name": _first(target.find_leaves("DisplayName")),
                    }
                    if with_params:
                        eff["params"] = _extract_component_params(graph, target)
                    out.append(eff)
                    if len(out) >= limit:
                        return out
                nxt.append(target)
        frontier = nxt
    return out


def build_markers(graph: LightGraph) -> list[dict]:
    """标记：Marker 定义 → DVAMarker JSON（mStartTime.ticks / mType / mMarkerID）。"""
    out = []
    for n in graph.all:
        if n.tag != "Marker" or not n.object_id:
            continue
        d = _first(n.find_leaves("DVAMarker"))
        if not d:
            continue
        try:
            payload = json.loads(d).get("DVAMarker", {})
        except (json.JSONDecodeError, AttributeError):
            payload = {}
        ticks = None
        try:
            ticks = payload.get("mStartTime", {}).get("ticks")
        except AttributeError:
            ticks = None
        out.append({
            "object_id": n.object_id,
            "id": payload.get("mMarkerID"),
            "type": payload.get("mType"),
            "start_s": ticks_to_seconds(str(ticks)) if ticks is not None else None,
        })
    out.sort(key=lambda m: (m["start_s"] if m["start_s"] is not None else 0))
    return out


def build_labels(graph: LightGraph) -> list[dict]:
    """标签色：挂在 VideoClip / AudioClip / TranscriptClip 定义上（asl.clip.label.name / color）。"""
    out = []
    for n in graph.all:
        if n.tag not in ("VideoClip", "AudioClip", "TranscriptClip"):
            continue
        label_name = _first(n.find_leaves("asl.clip.label.name"))
        color = _first(n.find_leaves("asl.clip.label.color"))
        if label_name is None and color is None:
            continue
        out.append({
            "object_id": n.object_id,
            "kind": n.tag,
            "label_name": label_name,
            "color": color,
            "color_hex": "#{:06x}".format(int(color)) if color and color.isdigit() else None,
        })
    return out


_CAPTION_JUNK_WORDS = {"AnimationType", "D3\"", "Default", "DefaultText", "None", "SyntheticCaption"}


def _extract_run_colors(b: bytes) -> list[tuple[float, float, float]]:
    """run 级颜色：文本区中 0..1 浮点 RGB 三元组（相邻距离 ≤24B 成组；golden 副本验证：
    手调色时 PR 在 run 前部写入 (R,G,B) 浮点，如 (1.0, 0.5, 0.5)=#FF8080；默认色无此段）。"""
    import struct
    floats: list[tuple[int, float]] = []
    for off in range(0, len(b) - 3):
        v = struct.unpack_from("<f", b, off)[0]
        if 0.1 <= v <= 1.0 and abs(v - round(v * 4) / 4) < 1e-4:
            floats.append((off, v))
    colors: list[tuple[float, float, float]] = []
    i = 0
    while i + 2 < len(floats):
        o1, v1 = floats[i]; o2, v2 = floats[i + 1]; o3, v3 = floats[i + 2]
        if o2 - o1 <= 8 and o3 - o2 <= 24:
            colors.append((round(v1, 3), round(v2, 3), round(v3, 3)))
            i += 3
        else:
            i += 1
    return colors


def _extract_hue_byte(b: bytes) -> int | None:
    """颜色色相字节：样式段 float 4.0 后的 u32（三点金标准拟合：白=16(无色)，
    0°→192, 120°→188, 300°→176，二次曲线 f(H)=192-0.02H-0.000111H²）。
    多 run 块取首个非 16 的彩色值（16=默认白）。"""
    import struct
    cands = []
    i = 0
    while True:
        idx = b.find(b"\x00\x00\x80\x40", i)
        if idx < 0:
            break
        if idx + 8 <= len(b):
            u = struct.unpack_from("<I", b, idx + 4)[0]
            if 100 <= u <= 192:  # 彩色域（拟合 176/188/192）；布局值 10/16/28/32 等远低于 100
                cands.append(u)
        i = idx + 4
    for v in cands:
        if v != 16:
            return v
    return cands[0] if cands else None


def _hue_byte_to_hex(v: int | None) -> str | None:
    """色相字节 -> HSL(色相,100%,50%) -> #RRGGBB；16=默认白。"""
    if v is None:
        return None
    if v == 16:
        return "#ffffff"
    # 反解二次曲线 f(H)=192-0.02H-0.000111H² 求色相角 H°
    a, b1, c = -0.000111, -0.02, 192 - v
    disc = b1 * b1 - 4 * a * c
    if disc < 0:
        return None
    hdeg = (-b1 - disc ** 0.5) / (2 * a)
    hdeg = ((hdeg % 360) + 360) % 360
    # HSL(hdeg, 100%, 50%) -> RGB
    import colorsys
    r, g, b = colorsys.hls_to_rgb(hdeg / 360.0, 0.5, 1.0)
    return "#%02x%02x%02x" % (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def _row_widths(b: bytes) -> list[int]:
    """行宽表（0xc0 区）：最长递减 u32 序列（每项=一行文本宽度 px；max≈文本框宽）。
    golden 字号块实测 [1480,1236,...,160] 与各行字号吻合。"""
    import struct
    best: list[int] = []
    i = 0
    while i + 4 <= len(b):
        seq: list[int] = []
        prev = None
        j = i
        while j + 4 <= len(b):
            u = struct.unpack_from("<I", b, j)[0]
            if 100 <= u <= 3200 and (prev is None or u <= prev):
                seq.append(u)
                prev = u
                j += 4
            else:
                break
        if len(seq) >= 2 and len(seq) > len(best):
            best = seq
        i += 4
    return best


def _extract_line_spacing(b: bytes) -> float | None:
    """行距：布局区 `5e 00 00 00` 标记后 +24B 处 float（金标准验证：三档 60/150/250；
    标记后 4B 有两种变体 00 00 00 01 / 00 00 01 00，nd 样本为后者=单行默认 12.0）。"""
    import struct
    for m in re.finditer(rb"\x5e\x00\x00\x00", b):
        s = m.start()
        if s + 28 > len(b):
            continue
        if b[s + 4:s + 8] not in (b"\x00\x00\x00\x01", b"\x00\x00\x01\x00"):
            continue
        v = struct.unpack_from("<f", b, s + 24)[0]
        if 1.0 <= v <= 2000.0:
            return round(v, 2)
    return None


def _extract_text_style(b: bytes) -> dict:
    """文本样式（金标准第三批）：
    - 对齐：5e 布局模式 → 连续 float 序列 → 之后的第 2 个 u32 ∈{1,2,3} 则为对齐值
      （金标准：居中=2 写入；默认左=字段缺省；右/两端对齐未采样）；
    - 字距/描边：样式段（36-02 锚后）浮点序列——仅作候选输出（样本交叉污染，待单参数样本确认）。"""
    import struct
    out: dict = {}
    for mm in re.finditer(rb"\x5e\x00\x00\x00", b):
        s = mm.start()
        if s + 60 > len(b):
            continue
        if b[s + 4:s + 8] not in (b"\x00\x00\x00\x01", b"\x00\x00\x01\x00"):
            continue
        # 从 s+8 起扫描全部 float（跳过结构 u32；不同块头长度不同，不能固定 s+24）
        vals: list[float] = []
        last_float_end = None
        for off in range(s + 8, min(s + 72, len(b) - 4)):
            v = struct.unpack_from("<f", b, off)[0]
            if 10 <= v <= 1000 and abs(v - round(v)) < 1e-6 and v not in vals:
                vals.append(round(v, 2))
                last_float_end = off + 4
        if not vals:
            continue  # 块头假匹配
        out["layout_style_values"] = vals
        # 样式标志位（块级 bit0=阴影开、bit1=居中；默认 0 不写）
        # 位于最后 float 后 12B 窗口内；注意 PR 大小端混用（阴影标记 00 00 00 01=BE1、居中 02 00 00 00=LE2）
        flags = 0
        w0 = last_float_end if last_float_end is not None else s + 24
        for off in range(w0, min(w0 + 12, len(b) - 3), 4):
            raw4 = b[off:off + 4]
            for u in (struct.unpack("<I", raw4)[0], struct.unpack(">I", raw4)[0]):
                if u in (1, 2, 3):
                    flags |= u
        out["style_flags"] = flags
        out["shadow_enabled"] = bool(flags & 1)
        out["text_align"] = "center" if flags & 2 else "left"
        break
    anchors = [m.start() for m in re.finditer(rb"\x36\x00\x00\x00\x02\x00\x00\x00", b)]
    if anchors:
        seq: list[float] = []
        for a in anchors:
            seg = b[a + 8:a + 64]
            for off in range(0, len(seg) - 4):
                v = struct.unpack_from("<f", seg, off)[0]
                if 2 <= v <= 1000 and abs(v - round(v)) < 1e-6 and v not in seq:
                    seq.append(round(v, 2))
        if seq:
            out["style_values"] = seq
            for v in seq:
                if v > 8:
                    out["spacing_candidate"] = v
                    break
            for v in seq:
                if v <= 8:
                    out["stroke_width_candidate"] = v
                    break
            seg0 = b[anchors[0] + 8:anchors[0] + 64]
            out["stroke_enabled"] = bool(re.search(rb"\x00\x00\x00\x01", seg0[:28]))
    return out


def _decode_caption_payload(b64: str | None) -> dict:
    """解码字幕二进制（FormattedTextData，base64）。
    结构为 PR 内部序列化：magic D3\" + 布局常量 + 字体名(ASCII) + UTF-8 文本 + 样式浮点表。
    - font: 最后一个形如字体的 ASCII 词（排除 AnimationType 等样式名）；
    - font_size: 字体名之后首个 20..200 的整数浮点（样本中 30/32/48，候选值）；
    - style_floats: 字体名之后全部 1..200 浮点（原始信息，供核验）；
    - 颜色: 未在样本中检出显式 RGBA 字段（字幕项组件链为空），推测为默认白色。"""
    if not b64:
        return {}
    import base64
    import re
    import struct
    try:
        b = base64.b64decode(b64)
    except Exception:  # noqa: BLE001
        return {}
    s = b.decode("utf-8", errors="ignore")
    # 文本区起点：真正的 UTF-8 多字节字符（严格校验后继字节，避免 0xFF/0xFE 等结构偏移误判）
    text_zone = None
    for i in range(len(b) - 2):
        x = b[i]
        if 0xE0 <= x <= 0xEF and 0x80 <= b[i + 1] < 0xC0 and 0x80 <= b[i + 2] < 0xC0:
            text_zone = i
            break
        if 0xC0 <= x <= 0xDF and 0x80 <= b[i + 1] < 0xC0:
            text_zone = i
            break
    # run 范围含 emoji/符号（astral plane）与变体选择符/ZWJ，避免表情被截断
    run_re = r"[\u0020-\uFFEF\u2600-\u27BF\U0001F000-\U0001FAFF\uFE0F\u200D]{2,}"
    junk = {"@@", "@A", "@B", "...", "D3\""}
    # 每个 run 的字节位置（decoded 字符串下标 -> 字节偏移）
    run_pos: list[tuple[int, str]] = []
    for m in re.finditer(run_re, s):
        run_pos.append((len(s[:m.start()].encode("utf-8")), m.group()))
    # ASCII 词表(带位置) —— 字体 = 文本区前最后一个合法词（排除 AnimationType 等样式名/杂质）
    words: list[tuple[int, str, int]] = []
    for m in re.finditer(rb"[\x20-\x7e]{2,}", b):
        raw = m.group()
        words.append((m.start(), raw.decode("ascii", errors="ignore").strip(), len(raw)))
    def font_like(w: str) -> bool:
        letters = re.findall(r"[a-zA-Z]", w)
        return (bool(w) and w not in _CAPTION_JUNK_WORDS
                and len(letters) >= 3
                and len(set(letters)) >= 2
                and bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9 .-]{2,}", w)))
    font = None
    if text_zone is not None:
        for pos, w, rl in words:
            # 字体名后必跟二进制结构(NUL 开头)；文本开头的 ASCII 词(如 "ACG使用"/"Reddit帖子")其
            # 后跟 UTF-8 中文，不是字体名 -> 排除
            if pos < text_zone and font_like(w) and pos + rl < len(b) and b[pos + rl] == 0x00:
                font = w  # 覆盖式：文本区前的最后一个
    if font is None:
        for pos, w, rl in words:
            if font_like(w):
                font = w
                break
    texts: list[str] = []
    # 字体名位置：其之前的 ASCII 词一律结构（DHLP 等在字体表区；golden 的 green/red 在字体名后=真文本）
    font_pos = None
    for pos, w, rl in words:
        if w == font:
            font_pos = pos
            break
    for pos, cs0 in run_pos:
        if re.fullmatch(r"[@~^][\w]?", cs0) or re.fullmatch(r"<[^>]+>", cs0):
            continue
        cs = cs0.strip()
        if not cs or cs in junk:
            continue
        # 结构残留前缀清理（float/字符表的 ASCII 残留: HC48<@/AHLPT/DHL>/B<@DH/Atx|</pBx|8/A<@DH/A8<@D 等）
        cs = re.sub(r"^(?:A[\d]*[<@][^\u4e00-\u9fff\u3040-\u30ff]*[\s]*|A\\d{1,3}\s|HC[\d<@`]*|AHLPT|DHL\w*|B<@\w*|Atx\w*|pB\w*)[<@|`]{0,4}[\s]*", "", cs)
        if not cs:
            continue
        if font_pos is not None and pos < font_pos:
            continue  # 字体名之前的结构区
        # 样式段浮点残留：run 前 24B 内出现 float 4.0 标记 → 该 run 是字号/样式段的 ASCII 残留
        # （如 HC48<@=float200.0字节48 43+数字）；**仅限纯 ASCII run**（真文本行如潟女DIY部 前也在样式段后，含中日文必须保留）
        if pos >= 24 and b"\x00\x00\x80\x40" in b[pos - 24: pos] and not re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", cs):
            continue
        # 词类: 真正字体名(=font)或文本区前的长结构词(AnimationType 等)不进正文；文本区内词例外
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9 .-]{2,}", cs) and re.search(r"[a-zA-Z]", cs):
            if cs == font or (text_zone is not None and pos < text_zone and len(cs) >= 8):
                continue
        if re.fullmatch(r"[.()\\/\s]+", cs):
            continue
        # 布局/宽度表残留：文本区之外的数字串；或 ≤2字符无文字内容的符号串(<@/@@/@A/@B 等)
        if text_zone is not None and pos < text_zone and (
                re.fullmatch(r"[\d\s.,:;+*#-]+", cs)
                or (len(cs) <= 2 and not re.search(r"[A-Za-z0-9\u4e00-\u9fff\u3040-\u30ff]", cs))):
            continue
        # 符号开头且无中日文的 run 为结构标记(@DHLP/@A/,C/.B/$() 丢弃)；真文本(8< Look/绿色词)保留
        if not re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", cs) and re.match(r"[@\\<$#,.|]", cs):
            continue
        # 通用过滤：中文/日文 ≥2 字或字母数字 ≥3（2 字中文文本合法；结构标记如 ,C/.B/@( 被滤）
        n_cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]", cs))
        n_chars = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff\u3040-\u30ff]", cs))
        if n_cjk < 2 and n_chars < 3:
            continue
        texts.append(cs)
    # 标题动画标记: 孤立 'A' run 丢弃; AnimationType 标题的正文首 run 去除 'A ' 前缀
    has_anim = any(w == "AnimationType" for _p, w, _rl in words)
    if has_anim:
        texts = [t for t in texts if t != "A"]
        if texts and texts[0].startswith("A "):
            texts[0] = texts[0][2:] or texts[0]
    # 样式浮点：仅取字体名之后，避免误抓布局常量(2/12/6/3/100 等)
    font_pos = None
    for pos, w, rl in words:
        if w == font and (font_pos is None or pos < font_pos):
            font_pos = pos
    style_floats: list[float] = []
    font_size = None
    # 字号判定（2026-08-27 六档金标准[字号.prproj]铁证）：每个 run 样式段 4.0 后的 float 整值 = 字号
    # （实测 5.0/20.0/33.0/50.0/60.0/100.0 精确对应各 run）；int(16/32/28) 为布局值非字号。
    run_sizes: list[float] = []
    for m in re.finditer(rb"[\x20-\x7e]{2,}", b):
        pos = m.start()
        idx = b.find(b"\x00\x00\x80\x40", pos)
        if idx < 0 or idx > pos + 230 or idx + 8 > len(b):
            continue
        v = struct.unpack_from("<f", b, idx + 4)[0]
        if 5 <= v <= 300 and abs(v - round(v)) < 1e-6:
            run_sizes.append(round(v, 1))
    if run_sizes:
        font_size = run_sizes[0]
    # 回退（字幕轨等无多 run 结构）：36-02 锚后 4.0 后 float
    if font_size is None:
        anchor = b.find(b"\x36\x00\x00\x00\x02\x00\x00\x00")
        if anchor >= 0:
            seg = b[anchor + 8: anchor + 96]
            for off in range(0, len(seg) - 7):
                fv = struct.unpack_from("<f", seg, off)[0]
                if abs(fv - 4.0) < 1e-6:
                    ff = struct.unpack_from("<f", seg, off + 4)[0]
                    if 5 <= ff <= 300 and abs(ff - round(ff)) < 1e-6:
                        font_size = round(ff, 2)
                    break
    # 旧规则回退：字体名之后 1..200 浮点整值
    fpos2 = None
    for pos, w, rl in words:
        if w == font and (fpos2 is None or pos < fpos2):
            fpos2 = pos
    for off in range(0, len(b) - 4):
        v = struct.unpack_from("<f", b, off)[0]
        if 1 <= v <= 200 and abs(v - round(v)) < 1e-6:
            if fpos2 is not None and off <= fpos2:
                continue
            style_floats.append(round(v, 3))
            if 5 <= v <= 200 and font_size is None:
                font_size = round(v, 2)
    if font_size is not None:
        font_size = round(font_size, 2)
    # run 级颜色（0..1 float RGB 三元组）
    colors = _extract_run_colors(b)
    widths = _row_widths(b)
    style = _extract_text_style(b)
    return {"text": " ".join(texts) if texts else None, "font": font,
            "font_size": font_size, "style_floats": style_floats,
            "colors": colors, "hue_byte": _extract_hue_byte(b), "run_sizes": run_sizes,
            "row_widths": widths, "box_width": max(widths) if widths else None,
            "line_spacing": _extract_line_spacing(b), **style}


def _caption_block_data(graph: LightGraph, item: Node) -> dict:
    """字幕项 → Block(FormattedTextData) → 解码文本/字体。"""
    seen: set[int] = set()
    frontier = [item]
    for _ in range(6):
        nxt: list[Node] = []
        for n in frontier:
            if id(n) in seen:
                continue
            seen.add(id(n))
            for tag, ref, kind in n.find_refs():
                t = graph.resolve_ref(ref, kind)
                if t is None:
                    continue
                if t.tag == "Block":
                    return _decode_caption_payload(_first(t.find_leaves("FormattedTextData")))
                nxt.append(t)
        frontier = nxt
    return {}


def build_captions(graph: LightGraph) -> dict:
    """字幕层：
    - caption_items: 字幕轨道上的剪辑项（CaptionDataClipTrackItem），含入出点时间码；
    - transcripts: 旁白/字幕源（TranscriptClip → DataClip → Source → Media(标题/路径)）；
    注意：字幕的正文文本不存储在 .prproj 内（存放于媒体资产/独立 transcript 文件），
    此处仅提取时间码与引用关系。"""
    items = []
    for n in graph.all:
        if n.tag == "CaptionDataClipTrackItem":
            start = ticks_to_seconds(_first(n.find_leaves("Start")))
            end = ticks_to_seconds(_first(n.find_leaves("End")))
            tr_ref = _find_transcript_ref(graph, n)
            decoded = _caption_block_data(graph, n)
            items.append({"object_id": n.object_id, "start_s": start, "end_s": end,
                          "transcript_ref": tr_ref, "text": decoded.get("text"),
                          "font": decoded.get("font"), "font_size": decoded.get("font_size"),
                          "style_floats": decoded.get("style_floats"),
                          "run_sizes": decoded.get("run_sizes"),
                          "colors": decoded.get("colors"),
                          "hue_byte": decoded.get("hue_byte"),
                          "box_width": decoded.get("box_width"),
                          "row_widths": decoded.get("row_widths"),
                          "line_spacing": decoded.get("line_spacing"),
                          "text_align": decoded.get("text_align"),
                          "style_flags": decoded.get("style_flags"),
                          "shadow_enabled": decoded.get("shadow_enabled"),
                          "spacing_candidate": decoded.get("spacing_candidate"),
                          "stroke_enabled": decoded.get("stroke_enabled"),
                          "stroke_width_candidate": decoded.get("stroke_width_candidate"),
                          "layout_style_values": decoded.get("layout_style_values"),
                          "style_values": decoded.get("style_values")})
    transcripts = []
    for n in graph.all:
        if n.tag == "TranscriptClip" and n.object_id:
            transcripts.append({
                "object_id": n.object_id,
                "in_point": _first(n.find_leaves("InPoint")),
                "out_point": _first(n.find_leaves("OutPoint")),
                "clip_id": _first(n.find_leaves("ClipID")),
            })
    # 非字幕 Block（标题/图形文本，如 ArialMT+AnimationType 的动画标题）：同样解码
    caption_block_ids = set()
    for n in graph.all:
        if n.tag != "CaptionDataClipTrackItem":
            continue
        for bv_tag, bv_ref, bv_kind in n.find_refs():
            if bv_tag != "BlockVectorItem":
                continue
            binode = graph.resolve_ref(bv_ref, bv_kind)
            if binode is not None and binode.tag == "Block":
                caption_block_ids.add(binode.object_id)
    graphics = []
    for n in graph.all:
        if n.tag == "Block" and n.object_id not in caption_block_ids:
            d = _decode_caption_payload(_first(n.find_leaves("FormattedTextData")))
            if d.get("text") or d.get("font"):
                graphics.append({"object_id": n.object_id, **d})
    return {"caption_items": items, "transcripts": transcripts, "graphic_texts": graphics}


# ============================================================
# CLI
# ============================================================
def load_model(path: Path) -> dict:
    """解析 .prproj -> 语义模型（不写文件，供 MCP 服务复用）。"""
    raw = path.read_bytes()
    xml_bytes = raw if not raw.startswith(b"\x1f\x8b") else gzip.decompress(raw)
    graph = scan(xml_bytes)
    return build_model(graph, str(path))


def run(path: Path, out_dir: Path, report: bool) -> dict:
    raw = path.read_bytes()
    if not raw.startswith(b"\x1f\x8b"):
        print(f"[警告] {path.name} 不是 gzip 流，仍尝试解析", file=sys.stderr)
        xml_bytes = raw
    else:
        xml_bytes = gzip.decompress(raw)
    graph = scan(xml_bytes)
    model = build_model(graph, str(path))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (path.stem + ".json")
    out_path.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    if report:
        s = model["stats"]
        lines = [
            f"=== 状态报告: {path.name} ===",
            f"序列: {s['sequence_count']}  轨道: {s['track_count']}  剪辑项: {s['clip_count']}",
            f"主剪辑: {s['media_masterclip_count']}  子剪辑: {s['media_subclip_count']}  字幕: {s['caption_count']}",
            f"标记: {s['marker_count']}  转场: {s['transition_count']}  效果: {s['effect_count']}  标签色: {s['label_count']}",
            f"节点数: {s['node_count']}  -> JSON: {out_path}",
        ]
        for seq in model["sequences"]:
            lines.append(f"  - 序列 '{seq['name']}': " + ", ".join(
                f"{g['kind']}={len(g['tracks'])}轨/{sum(len(t['clips']) for t in g['tracks'])}剪辑" for g in seq["track_groups"]))
        print("\n".join(lines))
    return model


def main() -> int:
    ap = argparse.ArgumentParser(description="L0 解析器：.prproj -> 结构化 JSON")
    ap.add_argument("path", type=Path)
    ap.add_argument("--out", type=Path, default=Path("output"))
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    run(args.path.resolve(), (args.out or Path("output")).resolve(), args.report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
