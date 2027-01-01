# Changelog — Cuarzo Clean OS

## [0.1.2] r6 动画与 Dock 修复 — 2027-01-01

- **修复最小化/还原动画不像苹果（`Crystals` / `cz-crystals`）**：用单个 Skia `AKCanvas` + 真 `3x3` 单应透视矩阵（严格对应 `macos-genie` 原版 `geometry.js` 的 `M = fromF * H * pre` 公式）替换 r5 的 128 个轴对齐矩形图片条近似，漏斗两侧斜边与曲面连续过渡。
- **修复 Dock 图标半透明/发虚（`Shelf` / `cz-shelf`）**：放大时同步 `DockIcon` 的 `setFullSize` 与 `setShadowMargin`，全部整数像素对齐，恢复原生 `AKImageFrame` 阴影贴图契约，保留原有波浪放大公式。
- **新增增量包 `Cuarzo-0.1.2-native-anim-patch-r6.run`**（覆盖 r5，无需重装系统）与对应完整源码包 `Cuarzo-0.1.2-native-anim-source-r6.tar.gz`。
- **回滚优化**：`/usr/local/sbin/cuarzo-anim-rollback` 固定恢复到 r4 中文无放大 Dock + 原版合成器动画，不退回 r5，不影响中文顶栏/桌面/日期。

---

> 完整历史发布说明请见 Release `v0.1.2` 页面的发布说明，以及本分支的补丁源码目录（`packaging/splash-patch-r2/`、`packaging/date-zh-patch-r3/`、`packaging/desktop-zh-patch-r4/`、`packaging/native-anim-patch-r5/`）。
