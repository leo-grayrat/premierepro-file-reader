#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
server.py — 本地 MCP 服务（stdio，纯标准库，离线可用）

把 L0 解析器（parser/extract.py）产出的语义模型暴露为领域工具：
  getProjectState / listSequences / listTracks / findClip / getCaptions

协议：JSON-RPC 2.0 over stdio（按行分隔）。
启动：python mcp_server/server.py
测试：python mcp_server/test_client.py <样本.prproj>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "parser"))

import extract  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "premiere-pro-mcp", "version": "0.1.0"}
_model_cache: dict[str, dict] = {}


def _model(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise ValueError(f"文件不存在: {path}")
    key = str(p.resolve())
    if key not in _model_cache:
        _model_cache[key] = extract.load_model(p)
    return _model_cache[key]


TOOLS = [
    {
        "name": "getProjectState",
        "description": "读取整个 Premiere 工程状态：序列/轨道/剪辑/素材/字幕（结构化 JSON）。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string", "description": ".prproj 文件路径"}},
            "required": ["file"],
        },
    },
    {
        "name": "listSequences",
        "description": "列出工程中的序列及其轨道组概要（序列名/轨道数/剪辑数）。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
    {
        "name": "listTracks",
        "description": "列出指定序列的轨道（可过滤类型：video/audio/caption/data）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "sequence": {"type": "string", "description": "序列名（省略则为全部序列）"},
                "kind": {"type": "string", "enum": ["video", "audio", "caption", "data", "audio_mix"], "description": "轨道类型过滤"},
            },
            "required": ["file"],
        },
    },
    {
        "name": "findClip",
        "description": "按名称或媒体路径模糊搜索剪辑素材（主剪辑/子剪辑）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "query": {"type": "string", "description": "名称或路径子串"},
                "scope": {"type": "string", "enum": ["media", "timeline"], "description": "media=素材池，timeline=时间线剪辑"},
            },
            "required": ["file", "query"],
        },
    },
    {
        "name": "getCaptions",
        "description": "获取字幕/旁白层：字幕轨道剪辑项（时间码）+ 转写源引用。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
    {
        "name": "listMarkers",
        "description": "获取工程标记：时间（秒）、类型（Comment/Chapter...）、ID。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
    {
        "name": "getTextLayers",
        "description": "读取视频轨文本层（大字幕/标题 AE.ADBE Text）：文本/字体/字号(run级)/颜色/组件位置与缩放/文本框宽，按时间线顺序。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
    {
        "name": "getMediaAssets",
        "description": "读取素材资产（主/子剪辑）：类型/分辨率/帧率/时长/编码/媒体路径/内容说明(content_note)/可缩略图类型。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
    {
        "name": "getClipParams",
        "description": "查询剪辑效果参数（通用提取器）：按序列/剪辑/效果名/参数名过滤，返回名称/值/控制类型/上下界/是否动画。不传过滤返回统计摘要。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "sequence": {"type": "string", "description": "序列名（可选，支持子串匹配）"},
                "clip_index": {"type": "integer", "description": "剪辑 Index（可选）"},
                "effect": {"type": "string", "description": "效果名过滤（可选）"},
                "param": {"type": "string", "description": "参数名过滤（可选）"},
                "limit": {"type": "integer", "description": "最大返回行数，默认 200"}
            },
            "required": ["file"],
        },
    },
    {
        "name": "getTransitions",
        "description": "获取转场列表：名称/匹配名/入出点/所属序列轨道。",
        "inputSchema": {
            "type": "object",
            "properties": {"file": {"type": "string"}},
            "required": ["file"],
        },
    },
]


def handle_tool(name: str, args: dict) -> dict:
    if name == "getProjectState":
        return {"project": _model(args["file"])}
    if name == "listSequences":
        m = _model(args["file"])
        out = []
        for s in m["sequences"]:
            out.append({
                "name": s["name"], "uid": s["uid"],
                "track_groups": [{"kind": g["kind"], "tracks": len(g["tracks"]),
                                  "clips": sum(len(t["clips"]) for t in g["tracks"])} for g in s["track_groups"]],
            })
        return {"sequences": out}
    if name == "listTracks":
        m = _model(args["file"])
        seq_filter = args.get("sequence")
        kind_filter = args.get("kind")
        out = []
        for s in m["sequences"]:
            if seq_filter and s["name"] != seq_filter:
                continue
            for g in s["track_groups"]:
                for t in g["tracks"]:
                    if kind_filter and t["kind"] != kind_filter:
                        continue
                    out.append({
                        "sequence": s["name"], "group_kind": g["kind"], "track_kind": t["kind"],
                        "index": t["index"], "clip_count": t["clip_count"],
                        "clips": [{"index": c["index"], "start_s": c["start_s"], "end_s": c["end_s"],
                                   "start_tc": c["start_tc"], "end_tc": c["end_tc"],
                                   "source_kind": c["source_kind"], "source_ref": c["source_ref"]}
                                  for c in t["clips"]],
                    })
        return {"tracks": out}
    if name == "findClip":
        m = _model(args["file"])
        q = args["query"].lower()
        hits = []
        if args.get("scope", "media") != "timeline":
            for mc in m["media"]["master_clips"]:
                if q in (mc.get("name") or "").lower() or q in (mc.get("media_path") or "").lower():
                    hits.append({"kind": "master_clip", **mc})
            for sc in m["media"]["sub_clips"]:
                if q in (sc.get("name") or "").lower() or q in (sc.get("media_path") or "").lower():
                    hits.append({"kind": "sub_clip", **sc})
        if args.get("scope", "media") != "media":
            for s in m["sequences"]:
                for g in s["track_groups"]:
                    for t in g["tracks"]:
                        for c in t["clips"]:
                            src = next((x for x in m["media"]["master_clips"] + m["media"]["sub_clips"]
                                        if (x.get("uid") or x.get("object_id")) == c["source_ref"]), None)
                            if src and q in (src.get("name") or "").lower():
                                hits.append({"kind": "clip_item", "sequence": s["name"],
                                             "track_index": t["index"], **c, "source_name": src.get("name")})
        return {"matches": hits}
    if name == "getCaptions":
        m = _model(args["file"])
        return {"captions": m["captions"], "count": m["stats"]["caption_count"]}
    if name == "listMarkers":
        m = _model(args["file"])
        return {"markers": m["markers"], "count": m["stats"]["marker_count"]}
    if name == "getTextLayers":
        m = _model(args["file"])
        layers = []
        for s in m["sequences"]:
            for g in s["track_groups"]:
                for t in g["tracks"]:
                    for c in t["clips"]:
                        tl = c.get("text_layer")
                        if tl:
                            layers.append({"sequence": s["name"], "track_index": t["index"],
                                           "clip_index": c.get("index"), "start_s": c.get("start_s"),
                                           "end_s": c.get("end_s"), **tl})
        return {"text_layers": layers, "count": len(layers)}
    if name == "getMediaAssets":
        m = _model(args["file"])
        return {"master_clips": m["media"]["master_clips"], "sub_clips": m["media"]["sub_clips"]}
    if name == "getClipParams":
        m = _model(args["file"])
        seq_f = args.get("sequence")
        ci_f = args.get("clip_index")
        eff_f = (args.get("effect") or "").lower()
        par_f = (args.get("param") or "").lower()
        limit = int(args.get("limit") or 200)
        rows = []
        stats = {"clips_with_effects": 0, "effects": 0, "params": 0}
        from collections import Counter as _C
        eff_top = _C()
        for s in m["sequences"]:
            if seq_f and seq_f.lower() not in s["name"].lower():
                continue
            for g in s["track_groups"]:
                for t in g["tracks"]:
                    for c in t["clips"]:
                        effs = c.get("effects") or []
                        if ci_f is not None and c.get("index") != ci_f:
                            continue
                        if effs:
                            stats["clips_with_effects"] += 1
                        for e in effs:
                            stats["effects"] += 1
                            eff_top[e.get("display_name") or e.get("match_name") or "?"] += 1
                            if eff_f and eff_f not in (e.get("display_name") or "").lower() and eff_f not in (e.get("match_name") or "").lower():
                                continue
                            for pn in e.get("params") or []:
                                stats["params"] += 1
                                if par_f and par_f not in str(pn.get("name") or "").lower():
                                    continue
                                if len(rows) < limit:
                                    rows.append({"sequence": s["name"], "clip_index": c.get("index"),
                                                 "start_s": c.get("start_s"), "effect": e.get("display_name"),
                                                 "match_name": e.get("match_name"),
                                                 "param": pn.get("name"), "value": pn.get("value"),
                                                 "control_type": pn.get("control_type"),
                                                 "lower": pn.get("lower_bound"), "upper": pn.get("upper_bound"),
                                                 "animated": pn.get("is_time_varying")})
        if not (seq_f or ci_f is not None or eff_f or par_f):
            return {"summary": stats, "effects_top": dict(eff_top.most_common(30))}
        return {"summary": stats, "rows": rows, "returned": len(rows)}
    if name == "getTransitions":
        m = _model(args["file"])
        return {"transitions": m["transitions"], "count": m["stats"]["transition_count"]}
    raise ValueError(f"未知工具: {name}")


def rpc(method: str, params: dict) -> dict | None:
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params["name"]
        args = params.get("arguments") or {}
        try:
            return {"content": [{"type": "text", "text": json.dumps(handle_tool(name, args), ensure_ascii=False, indent=2)}]}
        except Exception as exc:  # noqa: BLE001
            return {"content": [{"type": "text", "text": f"错误: {exc}"}], "isError": True}
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    return {"error": {"code": -32601, "message": f"未实现的方法: {method}"}}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg_id = msg.get("id")
        try:
            result = rpc(msg.get("method", ""), msg.get("params") or {})
        except Exception as exc:  # noqa: BLE001
            result = None
            if msg_id is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id,
                                             "error": {"code": -32603, "message": str(exc)}}) + "\n")
                sys.stdout.flush()
            continue
        if msg_id is None or result is None:
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
