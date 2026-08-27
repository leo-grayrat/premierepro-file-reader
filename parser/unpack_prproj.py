#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
unpack_prproj.py — L0 解压脚本
识别 .prproj 为 gzip 流 → 解压为 XML 文本 → dump 顶层节点清单（元素名 + 出现次数）。

用法：
    python parser/unpack_prproj.py <样本路径> [--out <输出目录>]

始终遵守：样本只读；不改写原文件；产物写到输出目录（默认 output/）。
"""
from __future__ import annotations

import argparse
import collections
import gzip
import sys
from pathlib import Path

import xml.etree.ElementTree as ET

GZIP_MAGIC = b"\x1f\x8b"


def is_gzip(data: bytes) -> bool:
    return len(data) >= 2 and data[:2] == GZIP_MAGIC


def local_name(tag: str) -> str:
    """去掉 XML 命名空间前缀，返回元素名。"""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def decompress(path: Path) -> bytes:
    raw = path.read_bytes()
    if not is_gzip(raw):
        print(f"[警告] {path.name} 不是 gzip 流（魔数 {raw[:2]!r}），按原文处理。", file=sys.stderr)
        return raw
    return gzip.decompress(raw)


def parse_xml(data: bytes) -> ET.Element:
    """解析 XML，兼容带 / 不带声明、以及可能的编码问题。"""
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        # 尝试去掉 XML 声明后按 UTF-8 解析（若声明编码与实际不符）
        text = data.decode("utf-8", errors="replace")
        if text.startswith("\ufeff"):
            text = text.lstrip("\ufeff")
        return ET.fromstring(text)


def summarize(root: ET.Element) -> tuple[dict[str, int], list[tuple[str, int]]]:
    """返回 (全局元素名->出现次数, 根节点直接子元素名->出现次数)。"""
    global_counts: collections.Counter[str] = collections.Counter()
    for el in root.iter():
        global_counts[local_name(el.tag)] += 1

    child_counts: collections.Counter[str] = collections.Counter()
    for child in root:
        child_counts[local_name(child.tag)] += 1
    return dict(global_counts), list(child_counts.items())


def main() -> int:
    parser = argparse.ArgumentParser(description="解压 .prproj 并 dump XML 节点清单")
    parser.add_argument("path", type=Path, help=".prproj 样本路径")
    parser.add_argument("--out", type=Path, default=Path("output"), help="产物输出目录（默认 output/）")
    args = parser.parse_args()

    path = args.path.resolve()
    if not path.exists():
        print(f"[错误] 文件不存在: {path}", file=sys.stderr)
        return 1

    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    data = decompress(path)

    # 1) 保存解压后的原始文本（Xxx.xml），便于人工查看
    xml_path = out_dir / (path.stem + ".xml")
    xml_path.write_bytes(data)
    print(f"[OK] 解压完成，原始文本写入: {xml_path} ({len(data)} 字节)")

    # 2) 解析 XML 并统计节点
    try:
        root = parse_xml(data)
    except ET.ParseError as exc:
        print(f"[错误] 解压后不是合法 XML: {exc}", file=sys.stderr)
        print("原始文本开头预览：")
        print(data[:800].decode("utf-8", errors="replace"))
        return 2

    print(f"[OK] 根元素: <{local_name(root.tag)}>  直接子节点个数: {len(root)}")

    glob_counts, child_counts = summarize(root)

    print("\n--- 根节点直接子元素（名称 : 数量）---")
    for name, cnt in child_counts:
        print(f"  {name:30s} : {cnt}")

    print("\n--- 全文档元素名（名称 : 出现次数，Top 60）---")
    top = sorted(glob_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:60]
    for name, cnt in top:
        print(f"  {name:40s} : {cnt}")

    print(f"\n[OK] 共识别 {len(glob_counts)} 种不同元素，累计 {sum(glob_counts.values())} 个节点。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
