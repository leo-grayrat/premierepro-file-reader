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
                        })
                    elif item_node.tag in TRANSITION_TAGS:
                        start = ticks_to_seconds(_first(item_node.find_leaves("Start")))
                        end = ticks_to_seconds(_first(item_node.find_leaves("End")))
                        transitions.append({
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
                        })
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
            masters.append({"uid": n.object_uid, "name": name, **d})
        elif n.tag == "SubClip" and n.object_id:
            name = _first(n.find_leaves("Name"))
            d = _media_details(graph, n)
            subs.append({"object_id": n.object_id, "name": name, **d})
    return {"master_clips": masters, "sub_clips": subs}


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


def _extract_effects(graph: LightGraph, item_node: Node, max_hops: int = 6, limit: int = 20) -> list[dict]:
    """剪辑项上的效果：沿 ComponentOwner → Components → 组件链 → VideoFilterComponent/AudioFilterComponent。"""
    seen: set[int] = set()
    frontier = [item_node]
    out: list[dict] = []
    seen_names: set[str] = set()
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
                    name = _first(target.find_leaves("MatchName")) or _first(target.find_leaves("DisplayName"))
                    if name and name not in seen_names:
                        seen_names.add(name)
                        out.append({
                            "kind": "video" if target.tag.startswith("Video") else "audio",
                            "match_name": _first(target.find_leaves("MatchName")),
                            "display_name": _first(target.find_leaves("DisplayName")),
                        })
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


def _decode_caption_payload(b64: str | None) -> dict:
    """解码字幕二进制（FormattedTextData，base64）：提取正文文本与字体名。
    格式为 PR 内部序列化：含 UTF-8 文本与 ASCII 字体名，颜色/字号未稳定解码。"""
    if not b64:
        return {}
    import base64
    import re
    try:
        b = base64.b64decode(b64)
    except Exception:  # noqa: BLE001
        return {}
    s = b.decode("utf-8", errors="ignore")
    runs = re.findall(r"[\u0020-\uFFEF]{2,}", s)
    junk = {"@@", "@A", "@B", "...", "D3\""}
    candidates = [r for r in runs if r.strip() not in junk and r.strip()]
    font = None
    texts = []
    for c in candidates:
        cs = c.strip()
        if re.fullmatch(r"[@~^][\w]?", cs) or re.fullmatch(r"<[^>]+>", cs):
            continue
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9 .-]{2,}", cs) and re.search(r"[a-zA-Z]", cs):
            if font is None and ("." not in cs or "-" in cs):
                font = cs
                continue
        if re.fullmatch(r"[.()\\/\s]+", cs):
            continue
        texts.append(cs)
    return {"text": " ".join(texts) if texts else None, "font": font}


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
                          "font": decoded.get("font")})
    transcripts = []
    for n in graph.all:
        if n.tag == "TranscriptClip" and n.object_id:
            transcripts.append({
                "object_id": n.object_id,
                "in_point": _first(n.find_leaves("InPoint")),
                "out_point": _first(n.find_leaves("OutPoint")),
                "clip_id": _first(n.find_leaves("ClipID")),
            })
    return {"caption_items": items, "transcripts": transcripts}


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
