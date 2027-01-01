# Changelog — Cuarzo Clean OS

## [0.1.2] r8 修复 Dock 图标放大与最小化真透视漏斗 — 2027-01-01

- **Dock 图标真实放大与消除卡死（`Shelf` / `cz-shelf`）**：修复 r7 仅玻璃条伸缩而图标不变大的问题——`DockItem` 恢复为正方形图标盒（边长 `iconSize * scale`、底部对齐原生基线），`icon` 保持原生 `Relative + 100%` 契约由 `AKImageFrame` 绘制；移除 `layoutEvent` 重入与手动 `layout().calculate()`（交还原生 `MLayerSurface` 布局渲染管线），透镜期间输入区向上扩展覆盖放大图标、退出完整恢复原生输入区与 `applyMetrics()` 布局。
- **最小化/还原真透视斜切漏斗（`Crystals` / `cz-crystals`）**：根因是 Skia `drawImageRect` 对透视矩阵不做纹理采样退化成矩形；改为按 `macos-genie` `geometry.js` 单应矩阵计算每片目标梯形 `SkPath`，通过 `SkImage::makeShader` 局部矩阵做连续透视纹理采样，保留 `1px` 源重叠与静态漏斗目标几何，并在同版本 `libcz-skia.so` 中离线渲染验证通过。
- **新增增量包 `Cuarzo-0.1.2-native-anim-patch-r8.run`**（覆盖 r5/r6/r7，无需重装系统）与对应完整源码包 `Cuarzo-0.1.2-native-anim-source-r8.tar.gz`；同步 `zhouzhehong/Shelf` 与 `zhouzhehong/Crystals` `main` 分支源码。


## [0.1.2] r7 修复 Dock 放大退出卡死与斜切动画 — 2027-01-01

- **修复 Dock 放大退出卡死（`Shelf` / `cz-shelf`）**：废弃自写的 `CZLinearAnimation` 重启与多定时器抢改状态逻辑，改为 1:1 对照 `penso/dock` 原版 `DockShelf.qml`（`trackPointer`、`magnify`、`onMagnifyChanged`、`FrameAnimation`）逐行翻译的状态机；按真实时间推进必然到达终点归位，`PointerLeave` 严格按原版置 `hoverActive = false`，放大期间输入区覆盖放大图标上方区域，退出完整复原输入区与原生布局。
- **图标清晰实色（`Shelf`）**：`fullSize` 与 `shadowMargin` 固定使用原生基础 `m_metrics.tile` 参数（与 `DockItem::applySize()` 完全一致），九宫格贴图边距不再逐帧抖动。
- **斜切最小化动画与防打断保护（`Crystals` / `cz-crystals`）**：保留 3×3 真透视矩阵漏斗投影，新增还原动画被中断时强制恢复真实窗口可见性的兜底逻辑。

## [0.1.2] r6 动画与 Dock 修复 — 2027-01-01

- **修复最小化/还原动画不像苹果（`Crystals` / `cz-crystals`）**：用单个 Skia `AKCanvas` + 真 `3x3` 单应透视矩阵（严格对应 `macos-genie` 原版 `geometry.js` 的 `M = fromF * H * pre` 公式）替换 r5 的 128 个轴对齐矩形图片条近似，漏斗两侧斜边与曲面连续过渡。
- **修复 Dock 图标半透明/发虚（`Shelf` / `cz-shelf`）**：放大时同步 `DockIcon` 的 `setFullSize` 与 `setShadowMargin`，全部整数像素对齐，恢复原生 `AKImageFrame` 阴影贴图契约，保留原有波浪放大公式。
- **新增增量包 `Cuarzo-0.1.2-native-anim-patch-r6.run`**（覆盖 r5，无需重装系统）与对应完整源码包 `Cuarzo-0.1.2-native-anim-source-r6.tar.gz`。
- **回滚优化**：`/usr/local/sbin/cuarzo-anim-rollback` 固定恢复到 r4 中文无放大 Dock + 原版合成器动画，不退回 r5，不影响中文顶栏/桌面/日期。

## 历史记录（v0.1.2 首次发布）
## [0.1.2] — 2027-01-01

本次发布全部改动已开源并归档在分支 `release/v0.1.2`，完整 Release 更新日志见 `docs/RELEASE-NOTES-v0.1.2.md` 或 [GitHub Release v0.1.2](https://github.com/zhouzhehong/cuarzo-clean-os/releases/tag/v0.1.2)。

### 新增（Added）
- **原生 Dock 鼠标波浪放大**（`Shelf` / `cz-shelf`，移植 `penso/dock` 苹果逆向正弦波形公式：倍率 1.32、半径 `3*cell`、时长对数曲线精确对应 136ms 基准、180ms 首显标签延迟、热区防闪烁与拖拽/菜单抑制保护）。参考源码与 commit 见 `zhouzhehong/Shelf`。
- **原生窗口最小化/还原神奇吸入动画 Genie**（`Crystals` / `cz-crystals`，移植 `macos-genie` 漏斗几何参数：128 切条共享快照、最小化 560ms / 还原 480ms、curvature 0.85、四方向侧向锁定与 Dock 目标动态跟随），`DOCK_MINIMIZE_MS` 同步 560ms。源码见 `zhouzhehong/Crystals`。

### 改进与本地化（Changed / i18n）
- **桌面全局简体中文**（`Firmament`、`Desk`、`Shelf` 新增 `CzZh.h` 与菜单接入，支持 `CUARZO_LANG=en` 一键切回英文，附 `cuarzo-zh-rollback` 回滚脚本）。源码见各自 fork。
- **中文日期时间格式修复**（`Core` `CZDate.cpp` 中文 locale 下输出 `星期X M月D日 HH:MM`，修 glibc 裸缩写问题）。源码见 `zhouzhehong/Core`。

### 修复（Fixed）
- **开机动画 r2**：Rust + C ioctl shim 重写 `cuarzo-plymouthd`（完整源码在 `components/boot/cuarzo-plymouthd/`），修复 r1 的 DRM ioctl 参数错误打不开显卡、fb0 兜底不重试 DRM、`plymouthd.conf` 重复 `[Daemon]` 段导致关机报错以及安装自检误报退出 1；附一键 `rollback.sh`。
- **0.1.1 / r8 启动与安装基础修复**（完整源码归档在 `components/boot/boot-0.1.1/`）：内核 `7.4.0-cuarzo2` 补 `fbcon` 文字控制台、`i915` 早期加载与 I2C/Elan 触控板驱动（保留旧内核兜底）；GRUB 去 `nomodeset` 加 `quiet splash`；greetd + `cz-doorman` 锁屏修复无限重启循环；离线补齐 `dosfstools`/`e2fsprogs`/`cracklib-runtime` 等依赖包。
- **ISO 构建脚本修复**（`scripts/build_all.py`）：内核强制启用并断言 `SYSFB`/`FB`/`FRAMEBUFFER_CONSOLE`/`DRM_SIMPLEDRM`/`DRM_FBDEV_EMULATION`（修硬盘启动黑屏无控制台）；minbase 安装 `allowlist` 补入 `dosfstools`、`e2fsprogs`、`squashfs-tools`、`zstd`、`cracklib-runtime`、`wamerican`（修 Calamares 分区格式化失败与密码字典检查报错）。

### 安全与稳定性说明
- r5 安装脚本只原子替换 `cz-shelf`、`cz-crystals` 二进制文件，不在运行中 kill/重启桌面服务，需注销重登生效，附 `cuarzo-anim-rollback` 一键回滚。
- 上游组件全部保留原 `LICENSE`（LGPL-2.1）与版权头，完整修改源码已同步公开到 5 个组件 fork 仓库与 `source-patches/` 目录。
