# Premiere Pro × AI 接口层（L0 离线文件解析）

本项目为本地创作软件（第一阶段：Adobe Premiere Pro）建立一层 AI 可可靠调用的接口，
让模型能理解并操作真实存在的本地创作工程，而非只能在软件外部重新生成。

## 核心目标

- 解析 `.prproj`（本质是 gzip 包裹的 XML），提取真实工程语义。
- 输出结构化 JSON（项目 → 序列 → 轨道 → 剪辑，以及字幕 / 标记 / 效果等）。
- 封装成本地 Python MCP 服务，暴露领域工具：
  `getProjectState` / `listSequences` / `listTracks` / `findClip` / `getCaptions`。

## 四层干预架构

本项目只做 **L0 离线文件解析**，其余供后续阶段参考：

- **L0 离线文件解析**：直接读 / 解 `.prproj`（零运行时依赖、不碰 Adobe 云）。
- **L1 应用内脚本桥**：ExtendScript / CEP / UXP 常驻桥（暂缓）。
- **L2 GUI 自动化**：UIA / AutoHotkey（易碎，仅兜底）。
- **L3 C++ SDK**：成本最高（暂缓）。

## 目录结构

```
premierepro-file-reader/
├── parser/        # .prproj 解包 / 解析器 → 结构化 JSON
│   ├── extract.py       # 正式解析器：流式扫描 + 引用图重建(通式)
│   ├── fontmap.py       # 字体名通用解析(PR内部名→系统族名)
│   ├── analyze.py       # 多样本差分分析(通式验证)
│   └── unpack_prproj.py # 解压+dump 节点清单(诊断)
├── mcp_server/    # 本地 MCP 服务（stdio，纯标准库）
│   ├── server.py        # 9 个领域工具(含 getTextLayers/getMediaAssets)
│   └── test_client.py   # 冒烟测试客户端
├── gui/           # 本地审阅 GUI（只读，纯标准库）
│   ├── server.py        # 启动: python gui/server.py → http://127.0.0.1:8790
│   └── static/index.html # 单页前端（序列/素材/字幕/标记/转场/标签色）
├── schema/        # schema.json: 元素/ClassID → 语义角色映射表
├── docs/          # writeback.md 写回可行性报告
├── examples/      # 真实 .prproj 样本（只读，git 忽略，不提交）
├── output/        # 解析产物输出目录（git 忽略）
└── README.md
```

## 硬性约束

- 样本文件（`examples/`）**只读**：不移动、不删除、不改写；解析产物写到 `output/`。
- 不依赖 Adobe 云 / 正版账户，全本地、离线、免费。
- L0 写回（改完再压回 `.prproj`）有版本兼容风险，本阶段**不做可靠写回**（详见 docs/writeback.md）。
- 所有改动只在当前仓库内进行，不动系统 / 软件安装目录。

## 开发推进（逐步确认）

1. ✅ 初始化仓库骨架（parser/、mcp_server/）+ .gitignore + README
2. ✅ 解压脚本：识别 `.prproj` 为 gzip 流 → 解压 XML → dump 顶层节点清单
3. ✅ 分析 dump，确认对象模型（序列 / 轨道 / 剪辑 / 字幕落在哪些节点）
4. ✅ 正式解析器（extract.py）：流式扫描 + 引用图重建 → 结构化 JSON
5. ✅ 多样本差分分析：13 个样本验证通式
6. ✅ schema/schema.json 映射表（ClassID/Version 容错）
7. ✅ MCP 服务（getProjectState/listSequences/listTracks/findClip/getCaptions/listMarkers/getTransitions）
8. ✅ 写回可行性报告（docs/writeback.md）
9. ✅ 语义扩展：转场/标记/效果/标签色提取
10. ✅ 本地审阅 GUI（只读，gui/）
11. ✅ 素材属性(分辨率/帧率/时长/编码/类型识别) + 字幕文本与字体解码(FormattedTextData)
12. ✅ 字幕字号启发式解码(30/32/48) + 标题/图形文本识别(ArialMT) + 转场参数与邻接剪辑归属 + GUI 拖拽/双击/文件选择
13. ✅ 转场滤镜参数(StartKeyframe值/边界/控制类型) + 字号档位确认(48默认/30/32/128大标题) + GUI 时间线图字幕块文本、转场参数列
14. ✅ 字幕预览：16:9 画布按真实字体/字号渲染(白字描边/时间码/时间轴刻度/播放控制/行点击选中) + 表格文本按字体渲染 + emoji(Astral)解码修复
15. ✅ 剪辑 Motion(位置/缩放, 89/213)提取 + 时间线位置列 + 字幕预览安全区参考线/样式说明/字体安装检测(未装→回退提示)
16. ✅ 字体名映射研究(docs/fonts.md)：PR内部名→系统族名规律(PS名去MT/PSMT、family去空格、族名+字重缩写) + 本机实测映射(FONT_MAP: HYQiHei-GES→HYQiHei, HuayingMinchoOld→HuayingMincho Old, ArialMT→Arial) + 预览真实字体渲染(明朝/旗黑)
17. ✅ 字体通用解析(parser/fontmap.py)：AdobeFnt22.lst 官方清单(FontName→FamilyName, 654条) + name table 扫描(5695族名) + 归一化规则(去空格/前缀/去后缀) → /api/fonts 接口，前端 resolveFont 通用匹配，FONT_MAP 仅保底
18. ✅ Hallmark 重设计 GUI(Hallmark skill)：custom theme "Premiere 暗室"(OKLCH 深蓝灰+Pr蓝) · Map/Diagram 空间工作区(侧栏素材箱+主工作区+状态条) · Segoe UI+Consolas(后改 Adobe Clean) · 保留全部功能逻辑 · tokens.css+.hallmark/log.json
19. ✅ 转场滤镜参数(StartKeyframe值/边界/控制类型) + 字号档位确认(48默认/30/32/128大标题) + GUI 时间线图字幕块文本、转场参数列
20. ✅ 字体名映射研究(docs/fonts.md)：PR内部名→系统族名规律 + 通用解析引擎(parser/fontmap.py: AdobeFnt22.lst官方清单654条 + name table 5695族名 + 归一化规则 → /api/fonts)
21. ✅ 大字幕解析：AE.ADBE Text 源文本参数(StartKeyframeValue=FormattedTextData同款base64) → 视频轨文本层; 46个文本层(片尾名单/大字标题)
22. ✅ 解码净化：字形偏移表ASCII残留(4.0标记+纯ASCII限定/前缀清理 HC·AHLPT·DHL·B<@DH·A<@DH系) — 史纲/nd 全干净; 潟女DIY部误杀修复
23. ✅ 字号金标准破解(六档5/20/33/50/66/100)：run样式段4.0后float=该run字号; 默认100不写字段; int(16/32/28)=布局; run_sizes逐行提取
24. ✅ 颜色金标准破解(三点拟合0°/120°/300°)：色相字节(白16/0°192/120°188/300°176, 二次曲线f(H)=192-0.02H-0.000111H²) → HSL(100%,50%)→RGB; 史纲检出真实彩色(红#ff0000/蓝#2e00ff/黄#feff00/橙#ff6400)
25. ✅ 文本框：行宽表提取(最长递减u32序列, max≈框宽1480px) + 预览虚线框渲染(宽/行高/位置) + 悬停尺寸
26. ✅ 素材池即时预览图(/api/thumb)：ffmpeg按需抽取pipe不落盘(视频第1s帧/图像340px缩略/音频内嵌封面) + 内存缓存200条
27. ✅ MCP新工具：getTextLayers(视频轨文本层) / getMediaAssets(素材资产) + build_captions补全新字段(run_sizes/colors/hue_byte/box_width/row_widths)
28. ✅ PR真实界面字体：Adobe Clean 用户级安装(UX-Regular/Bold) + GUI font-family优先 Adobe Clean

## 已知未完成 / 已知限制

- **文本框精确尺寸（未做）**：框宽取自行宽表 max（近似，如 1480px）；框高=行数×字号×0.5（近似）；行距/内边距精确值未逆。字幕轨(Block)行宽表未提取（box_width=None）。精确框尺寸需再做「金标准」工程拟合。
- **颜色模型为三点拟合**（0°/120°/300° 二次曲线），非 PR 官方公式；更多样本可校正。
- **预览不还原视频画面内容**：画面内的红色/蓝色字（AI 素材像素）无法从 .prproj 提取（文本对象颜色已支持）。
- **MCP getProjectState 返回完整 model（体积大）**：可按需裁剪（未做）。
- **音频封面**：仅元数据内嵌封面可提取（无封面→占位）。
- **写回（L0 反向写回 .prproj）**仍不做（版本兼容风险，见 docs/writeback.md）。
- **MCP 服务端口/TLS**：stdio 仅本地；未做鉴权（Local only）。

## 用法

```bash
# 解析某工程 → output/<名>.json + 可读状态报告
python parser/extract.py examples/国防/nd.prproj --report

# MCP 服务
python mcp_server/server.py
# 冒烟测试
python mcp_server/test_client.py <样本.prproj>

# 审阅 GUI（浏览器打开 http://127.0.0.1:8790）
# 示例库双击打开；支持拖拽/选择本地 .prproj 上传解析（临时存入 output/uploads/，只读不写原文件）
python gui/server.py
```

## Python 环境

- Python 3.10+，仅标准库（无第三方依赖）。
