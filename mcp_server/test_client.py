#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_client.py — MCP 服务冒烟测试：启动 server.py 并依次调用所有工具。"""
from __future__ import annotations
import json, subprocess, sys

def main(prproj: str):
    proc = subprocess.Popen(
        [sys.executable, "-u", "mcp_server/server.py"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
    )
    def call(req):
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        resp = proc.stdout.readline()
        return json.loads(resp) if resp.strip() else None

    print("== initialize ==")
    r = call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    print(json.dumps(r, ensure_ascii=False)[:200])

    print("\n== tools/list ==")
    r = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    print("工具:", [t["name"] for t in r["result"]["tools"]])

    print("\n== getProjectState (摘要) ==")
    r = call({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "getProjectState", "arguments": {"file": prproj}}})
    text = json.loads(r["result"]["content"][0]["text"])
    print("序列数:", len(text["project"]["sequences"]))
    print("统计:", {k: text["project"]["stats"][k] for k in
                   ("sequence_count", "track_count", "clip_count", "caption_count")})

    print("\n== listSequences ==")
    r = call({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
              "params": {"name": "listSequences", "arguments": {"file": prproj}}})
    seqs = json.loads(r["result"]["content"][0]["text"])["sequences"]
    print("序列:", [s["name"] for s in seqs[:3]])

    print("\n== listTracks (第一个序列) ==")
    r = call({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
              "params": {"name": "listTracks", "arguments": {"file": prproj, "sequence": seqs[0]["name"]}}})
    tracks = json.loads(r["result"]["content"][0]["text"])["tracks"]
    print("轨道数:", len(tracks), "示例:", {k: v for k, v in tracks[0].items() if k != "clips"})

    print("\n== findClip (第一个素材名) ==")
    r = call({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
              "params": {"name": "findClip", "arguments": {"file": prproj, "query": "mp4"}}})
    hits = json.loads(r["result"]["content"][0]["text"])["matches"]
    print("命中:", len(hits), "示例:", hits[0].get("name") if hits else None)

    print("\n== getCaptions ==")
    r = call({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
              "params": {"name": "getCaptions", "arguments": {"file": prproj}}})
    cap = json.loads(r["result"]["content"][0]["text"])
    print("字幕项:", len(cap["captions"]["caption_items"]), "转写源:", cap["count"])

    proc.terminate()

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "examples/团日/saikoutanhi.prproj")
