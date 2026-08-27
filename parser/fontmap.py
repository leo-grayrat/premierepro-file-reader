#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fontmap.py — 字体名解析（PR 内部名 → 系统可用的族名）

通用规律（2026-08-27 研究结论）：
1. PR 在 .prproj 中存储的字体名 = AdobeFnt22.lst 的 FontName（PostScript 名），
   该清单由 Adobe 程序（Premiere/PS 等）在运行时生成/更新：
   - Windows: %LOCALAPPDATA%\\Adobe\\TypeSupport\\AdobeFnt22.lst
   - 其字段 FontName / FamilyName / MenuName / WinName 提供了官方映射。
2. 清单缺失或未收录时，用归一化匹配兜底：
   - 去空格/连字符/下划线/点/括号后相等（HuayingMinchoOld == "HuayingMincho Old"）
   - family 名是 PR 名的前缀（HYQiHei 是 HYQiHei-GES 的族名前缀）
   - PR 名去常见后缀（MT/PSMT/PS/Regular/Bold…）后与 family 名相等（ArialMT→Arial）
3. 终极兜底：读字体文件 name table（nID 1/16）得到真实 family 名（注册表显示名不可用）。

用法：
    python parser/fontmap.py            # 输出 output/fontmap.json（font_map + families）
"""
from __future__ import annotations

import json
import os
import re
import struct
from pathlib import Path

FNT_LST_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Adobe" / "TypeSupport" / "AdobeFnt22.lst",
    Path("C:/Program Files/Adobe/Adobe Premiere Pro 2024/typesupport/AdobeFnt22.lst"),
]
FONT_DIRS = [
    Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
]
_SUFFIXES = ("PSMT", "MT", "PS", "Regular", "Bold", "Italic", "Std", "LTStd")


def norm(s: str) -> str:
    """归一化：小写、去空白/连字符/下划线/点/括号。"""
    return re.sub(r"[\s_\-\.\(\)]", "", s).lower()


def find_fnt_lst() -> Path | None:
    for p in FNT_LST_CANDIDATES:
        if p.exists():
            return p
    return None


def parse_fnt_lst(path: Path) -> list[dict]:
    """解析 AdobeFnt*.lst（%BeginFont...%EndFont 条目，字段 Key:Value）。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    text = raw.decode("utf-8", errors="replace")
    entries: list[dict] = []
    cur: dict = {}
    for line in text.splitlines():
        line = line.strip()
        if line == "%BeginFont":
            cur = {}
        elif line == "%EndFont":
            if cur:
                entries.append(cur)
            cur = {}
        elif ":" in line and not line.startswith("%"):
            k, v = line.split(":", 1)
            cur[k.strip()] = v.strip()
    return entries


def parse_name_table(data: bytes, max_faces: int = 8) -> list[str]:
    """字体文件 name table：返回 family 名（nID 1/16，platform 0/3 UTF-16BE）。"""
    out: list[str] = []
    if len(data) < 12:
        return out
    try:
        if data[:4] == b"ttcf":
            num = struct.unpack_from(">I", data, 8)[0]
            faces = [struct.unpack_from(">I", data, 12 + i * 4)[0] for i in range(min(num, max_faces))]
        else:
            faces = [0]
        for foff in faces:
            d = data[foff:]
            num_tables = struct.unpack_from(">H", d, 4)[0]
            name_off = None
            for i in range(num_tables):
                rec = d[12 + i * 16: 12 + i * 16 + 16]
                if rec[:4] == b"name":
                    name_off = struct.unpack_from(">I", rec, 8)[0]
                    break
            if name_off is None:
                continue
            nm = d[name_off:]
            count, str_off = struct.unpack_from(">HH", nm, 2)
            for i in range(count):
                rec = nm[6 + i * 12: 6 + i * 12 + 12]
                pid, _eid, _lid, nid, length, offset = struct.unpack_from(">HHHHHH", rec, 0)
                if nid not in (1, 16):
                    continue
                txt = nm[str_off + offset: str_off + offset + length]
                try:
                    t = txt.decode("utf-16-be", errors="ignore") if pid in (0, 3) else txt.decode("latin-1", errors="ignore")
                except Exception:  # noqa: BLE001
                    continue
                if t.strip():
                    out.append(t.strip())
    except Exception:  # noqa: BLE001
        pass
    return out


def scan_families(dirs: list[Path] | None = None, extra_files: list[Path] | None = None) -> list[str]:
    """扫描目录+指定文件的 name table，返回去重 family 名。"""
    fams: set[str] = set()
    files: list[Path] = []
    for d in dirs or FONT_DIRS:
        try:
            files += [p for p in d.glob("*") if p.suffix.lower() in (".ttf", ".ttc", ".otf")]
        except OSError:
            pass
    for p in extra_files or []:
        if p.suffix.lower() in (".ttf", ".ttc", ".otf") and p.exists():
            files.append(p)
    for p in files:
        try:
            fams.update(parse_name_table(p.read_bytes()))
        except OSError:
            continue
    return sorted(fams)


def build_map(extra_files: list[Path] | None = None) -> dict:
    """构建 PR 字体名(FontName) → 系统族名(FamilyName) 映射 + 族名全表。"""
    font_map: dict[str, str] = {}
    lst = find_fnt_lst()
    if lst:
        for e in parse_fnt_lst(lst):
            fn = e.get("FontName")
            fam = e.get("FamilyName")
            if fn and fam:
                font_map.setdefault(fn, fam)
    families = scan_families(extra_files=extra_files)
    return {"font_map": font_map, "families": families, "lst_path": str(lst) if lst else None}


def resolve(pr_name: str | None, data: dict) -> str | None:
    """PR 内部名 → 可用族名：清单精确 → 归一化(去空格/后缀/前缀) → None。"""
    if not pr_name:
        return None
    m = data.get("font_map") or {}
    if pr_name in m:
        return m[pr_name]
    fams = data.get("families") or []
    nn = norm(pr_name)
    # 去空格相等（HuayingMinchoOld == 'HuayingMincho Old'）
    for f in fams:
        if norm(f) == nn:
            return f
    # family 是前缀（HYQiHei 是 HYQiHei-GES 的族名）
    for f in fams:
        fn = norm(f)
        if nn.startswith(fn) and 0 < len(nn) - len(fn) <= 16:
            return f
    # 去后缀（ArialMT→Arial, TimesNewRomanPSMT→Times New Roman）
    for suf in _SUFFIXES:
        if nn.endswith(suf.lower()):
            base = nn[: -len(suf)]
            for f in fams:
                if norm(f) == base:
                    return f
    return None


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="字体名映射: PR 内部名 -> 系统族名")
    ap.add_argument("--out", type=Path, default=Path("output/fontmap.json"))
    args = ap.parse_args()
    data = build_map()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"font_map: {len(data['font_map'])} 条 | families: {len(data['families'])} | lst: {data['lst_path']}")
    return 0


if __name__ == "__main__":
    sys = __import__("sys")
    sys.exit(main())
