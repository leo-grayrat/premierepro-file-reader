# 字体名映射研究（PR 内部名 → 系统字族名）

> 2026-08-27 结论：Premiere 在 .prproj 里存储的字体名与 Windows 系统字族名**不一致**，
> 直接硬匹配 `font-family` 会全部回退到默认字体。本文档记录规律与本机实测映射。

## PR 存储名的规律

1. **PostScript 名**：西文字体存 PS 名，`ArialMT` → 族名 `Arial`、`TimesNewRomanPSMT` → `Times New Roman`
   （规律：去掉 `MT`/`PSMT` 等后缀即族名）。
2. **Family 名去空格/子族后缀**：中文字体存「family 名去空格」形式，
   `HuayingMinchoOld` = 族名 `Huaying Mincho Old` 去空格；`HuayingMinchoClassic` → `Huaying Mincho Classic`。
3. **族名+字重系列缩写**：`HYQiHei-GES` = 汉仪旗黑系列，族名实为 **`HYQiHei`**
   （文件 `HYQiHei_55S.ttf`/`45S`/`50S`/`75S`/`95S` 等；`55S` 为常规字重，`GES` 疑为 GE-S 系列标记）。

## 本机实测映射表（canvas measureText 验证通过）

| PR 内部名 | 系统字族名（可用） | 字体文件 |
|---|---|---|
| `ArialMT` | `Arial` | arial.ttf |
| `TimesNewRomanPSMT` | `Times New Roman` | times.ttf |
| `SimSun` | `SimSun` | simsun.ttc |
| `SimHei` | `SimHei` | simhei.ttf |
| `HYQiHei-GES` | `HYQiHei` | HYQiHei_55S.ttf 等（安装于非系统目录） |
| `HuayingMinchoOld` | `HuayingMincho Old` | HuayingMinchoOld.ttf |
| `HuayingMinchoClassic` | `HuayingMincho Classic` | HuayingMinchoClassic.ttf |
| `HuayingMinchoODict` | `HuayingMincho ODict` | HuayingMinchoODict.ttf |

## 重要坑

- **注册表显示名 ≠ CSS 族名**：注册表显示「汉仪旗黑 55S」「华颖明朝 旧典体」，但 Chromium
  无法用这些名字解析（`measureText` 宽度等于 sans-serif 回退值）。CSS 必须用字体文件
  name table 里的 **family 名**（nID 1/16），如 `HYQiHei`、`HuayingMincho Old`。
- 获取真实 family 名的方法：读注册表显示名对应的字体文件 → 解析 sfnt `name` 表
  （platform 0/3，nID 1/16，UTF-16BE 解码）。已实现于 `.cowork-temp/probe_font_reg.py`。
- 字体可能不在 `C:\Windows\Fonts`（注册表值给出完整路径即可定位）。

## GUI 中的实现

- `gui/static/index.html` 内嵌 `FONT_MAP` 常量（上述映射表）。
- `fontStack(f)`：`'PR名'` + 映射候选（canvas `fontAvailable()` 过滤已装项）+ `'Microsoft YaHei','SimSun',sans-serif`。
- 字幕/标题的字体徽标显示「PR名 → 映射名 ✓」或「✗ 未装→回退雅黑」。
- 扩展映射：沿用以上三条规律手工添加，或用 `/api/fonts`（可选）返回本机 family 名全表辅助匹配。
