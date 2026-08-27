# 写回（外置编辑）可行性报告 — L0 阶段研究结论

> 结论先行：本阶段**不做可靠写回**。以下为未来外置程序编辑（改完再压回 .prproj）的前置研究，
> 明确「哪些字段安全、哪些有版本兼容风险」，为 L1 或后续 L0 写回划定边界。

## 1. 物理格式事实（已实证）

1. `.prproj` = gzip 包裹的 XML（魔数 `1F 8B`），根元素 `<PremiereData>`。
2. 结构是**扁平 + 双向 ID 引用**，不是嵌套容器：
   - 定义节点：`ObjectID`（数字，如轨道组 601）或 `ObjectUID`（UUID，如序列/媒体）。
   - 引用节点：`ObjectRef`（数字，如 `<SubClip ObjectRef='813'>`）或 `ObjectURef`（UUID）。
   - 层级关系完全靠引用串联：`Sequence → TrackGroups → 轨道组 → Tracks → 轨道 → TrackItems → 剪辑项`。
3. **ObjectID 跨命名空间复用**（实测：`EditTextColumn` 与 `ClipLoggingInfo` 同为 40；
   `EditTextColumn` 与 `VideoClip` 同为 41）。删除/新增节点会破坏 ID 计数器的唯一性，
   这是写回最大的结构性风险。
4. 节点普遍带 `ClassID`（语义）与 `Version`（结构版本）。跨 13 个样本实测
   `(ClassID, Version)` 组合 25~94 种；Premiere 版本升级会改 Version/增加新 ClassID。
5. 时间字段为刻度（ticks）：`Start`/`End` ≈ 每帧刻度 `FrameRate`，全秒刻度 `254016000000` ticks/s。

## 2. 写回安全分级

### 安全级 A（低风险，可考虑实现）
1. **素材标签颜色**：`asl.clip.label.name` / `asl.clip.label.color`（叶子文本，无 ID 依赖）。
2. **序列/素材的 Name**：叶子文本，无 ID 依赖。
3. **剪辑入出点**（`ClipTrackItem → TrackItem → Start/End`）：纯数值，但需保持刻度一致，
   且需注意相邻剪辑重叠/空隙语义——改值本身安全，改后语义一致性需校验。
4. **字幕文本**：⚠️ 但实测字幕**正文不在 .prproj 内**（存在媒体资产/独立 transcript 文件），
   写回文本需前置 L1 或操作媒体层，不能只改 XML。

### 安全级 B（中风险，需小范围验证 + 明示风险）
1. **新增/删除剪辑项**：需要分配全新 ObjectID 且避开已用值（计数器复用问题）、
   维护 ClipTrack/TrackItems 的有序引用列表、更新 MasterClip/SubClip 计数——牵一发动全身。
2. **新增轨道**：需要新增 TrackGroup 下的 Track 条目 + 轨道定义节点 + 引用 + Index 维护。
3. **修改 ClassID/Version 相关结构**：任何结构变更都可能在旧版 Premiere 中无法打开。

### 安全级 C（高风险，不建议 L0 做）
1. **写回整文件**：gzip 重打包 + XML 序列化顺序/属性顺序差异，可能触发 PR 校验失败。
2. **跨版本写回**（在 2025 版 PR 里改 2023 版工程）：Version 不匹配会被拒载。
3. **触碰组件链（Effects/VideoComponentChain）**：参数结构复杂（Param/StartKeyframe/UpperBound...），
   改动极易造成渲染结果漂移。

## 3. 建议（外置编辑的实现路线）

1. 若要做安全级 A：解析器需输出**物理路径映射**（语义字段 → XML 路径 + 节点 ID），
   当前 `schema/schema.json` 的 Element→Role 映射即为此铺路；写回时按 key 定位叶子。
2. 任何写回都必须在**副本**上验证（解压 → 修改 → 重压 → 用同版本 Premiere 打开验证），
   绝不直接改原文件。
3. 更可靠的编辑路径实际是 **L1（应用内脚本桥）**：ExtendScript/UXP 提供 API 语义操作
   （添加剪辑、改字幕、设标签），不受 XML 版本风险影响。本项目的定位：
   **L0 只读为 L1 提供"工程状态理解"，L1 负责"可靠写"**。

## 4. 未尽事项

1. 转场（`*TransitionTrackItem`）、标记（`Markers`）的语义尚未提取，写回前需补齐对象模型。
2. 字幕正文所在媒体资产的格式（.transcript / XMP）尚未解析，属 L0 延伸或 L1 范围。
