# 字体名映射（PR 内部名 → 系统字族名）

> 2026-08-27 结论：Premiere 在 .prproj 里存储的字体名 = **AdobeFnt*.lst 的 FontName（PostScript 名）**，
> 与系统字族名不一致。本模块（parser/fontmap.py）实现**通用解析**：从 PR 官方字体清单 + name table 自动映射，无需硬编码。

## 通用规律（实现于 fontmap.py / 前端 resolveFont）

1. **官方清单**：PR 运行时生成 `%LOCALAPPDATA%\Adobe\TypeSupport\AdobeFnt22.lst`（~788 条，
   `%BeginFont...%EndFont` 条目），字段 `FontName`（PS 名，= .prproj 里存的）与 `FamilyName`（CSS 可用族名）一一对应。
2. **归一化匹配**（清单无此字时）：去空格/连字符/下划线/点/括号后相等——`HuayingMinchoOld` == "HuayingMincho Old"。
3. **前缀族名**：family 名是 PR 名的前缀——`HYQiHei` 是 `HYQiHei-GES` 的族名（GES=字重系列标记）。
4. **去后缀**：PR 名去 MT/PSMT/PS/Regular/Bold… 后与族名相等——`ArialMT`→`Arial`、`TimesNewRomanPSMT`→`Times New Roman`。
5. **终极兜底**：读字体文件 name table（nID 1/16）得到真实 family 名。

## 本机实测映射（/api/fonts 输出，654 条 font_map + 5695 族名）

| PR 内部名 | 系统字族名 | 来源 |
|---|---|---|
| `ArialMT` | `Arial` | FontName→FamilyName 精确 |
| `TimesNewRomanPSMT` | `Times New Roman` | 精确 |
| `SimSun` | `SimSun` | 精确（MenuName=宋体） |
| `HYQiHei-GES` | `HYQiHei` | 前缀规则（文件 HYQiHei_55S.ttf 等） |
| `HuayingMinchoOld` | `HuayingMincho Old` | 去空格规则 |
| `HuayingMinchoClassic` | `HuayingMincho Classic` | 去空格规则 |

## 重要坑

- **注册表显示名 ≠ CSS 族名**：显示「汉仪旗黑 55S」但 Chromium 解析不了；CSS 必须用文件 name table 的 family 名。
- 字体可能不在 `C:\Windows\Fonts`（注册表值给出完整路径；或 AdobeFnt22.lst 的 WinName 定位）。
- FONT_MAP（前端）仅为**保底**，新逻辑优先走 /api/fonts 通用解析。

## 使用

```bash
python parser/fontmap.py            # 输出 output/fontmap.json
# GUI 自动: GET /api/fonts → {font_map, families, lst_path}
```
