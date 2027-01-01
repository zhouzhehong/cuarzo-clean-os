# Changelog — Cuarzo Clean OS

## [0.1.2] r7 修复 Dock 放大退出卡死与斜切动画 — 2027-01-01

- **修复 Dock 放大退出卡死（`Shelf` / `cz-shelf`）**：废弃自写的 `CZLinearAnimation` 重启与多定时器抢改状态逻辑，改为 1:1 对照 `penso/dock` 原版 `DockShelf.qml`（`trackPointer`、`magnify`、`onMagnifyChanged`、`FrameAnimation`）逐行翻译的状态机；按真实时间推进必然到达终点归位，`PointerLeave` 严格按原版置 `hoverActive = false`，放大期间输入区覆盖放大图标上方区域，退出完整复原输入区与原生布局。
- **图标清晰实色（`Shelf`）**：`fullSize` 与 `shadowMargin` 固定使用原生基础 `m_metrics.tile` 参数（与 `DockItem::applySize()` 完全一致），九宫格贴图边距不再逐帧抖动。
- **斜切最小化动画与防打断保护（`Crystals` / `cz-crystals`）**：保留 3×3 真透视矩阵漏斗投影，新增还原动画被中断时强制恢复真实窗口可见性的兜底逻辑。
- **新增增量包 `Cuarzo-0.1.2-native-anim-patch-r7.run`**（直接覆盖 r5 / r6，无需重装系统）与对应完整源码包 `Cuarzo-0.1.2-native-anim-source-r7.tar.gz`。

> 历史 r6 / r5 / r4 / r3 / r2 说明与完整发行版资产请见 Release `v0.1.2` 页面。
