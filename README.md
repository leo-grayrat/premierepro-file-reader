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
├── mcp_server/    # 本地 MCP 服务，暴露领域工具
├── examples/      # 真实 .prproj 样本（只读，git 忽略，不提交）
├── output/        # 解析产物输出目录（git 忽略）
└── README.md
```

## 硬性约束

- 样本文件（`examples/`）**只读**：不移动、不删除、不改写；解析产物写到 `output/`。
- 不依赖 Adobe 云 / 正版账户，全本地、离线、免费。
- L0 写回（改完再压回 `.prproj`）有版本兼容风险，本阶段**不做可靠写回**。
- 所有改动只在当前仓库内进行，不动系统 / 软件安装目录。

## 开发推进（逐步确认）

1. ✅ 初始化仓库骨架（parser/、mcp_server/）+ .gitignore + README
2. 解压脚本：识别 `.prproj` 为 gzip 流 → 解压 XML → dump 顶层节点清单
3. 分析 dump，确认对象模型（序列 / 轨道 / 剪辑 / 字幕落在哪些节点）→ 写正式解析器
4. 解析器出 JSON → 包成 MCP 服务

## Python 环境

- 建议 Python 3.10+，依赖见后续 `requirements.txt`（现阶段暂不引入）。
