# Changelog — Cuarzo Clean OS

## [0.1.2] — 2027-01-01

本次发布全部改动已开源并归档在分支 `release/v0.1.2`，完整 Release 更新日志见 [GitHub Release v0.1.2](https://github.com/zhouzhehong/cuarzo-clean-os/releases/tag/v0.1.2)（正文已全文发布在 Release 页面，同时提供资产 `RELEASE-NOTES.md` 与 `CHANGELOG.md` 下载），源码与安装说明索引见 `docs/v0.1.2-source-index.md`。

### 新增（Added）
- **原生 Dock 鼠标波浪放大**（`Shelf` / `cz-shelf`，移植 `penso/dock` 苹果逆向正弦波形公式：倍率 1.32、半径 `3*cell`、时长对数曲线精确对应 136ms 基准、180ms 首显标签延迟、热区防闪烁与拖拽/菜单抑制保护）。修改源码见 `zhouzhehong/Shelf`。
- **原生窗口最小化/还原神奇吸入动画 Genie**（`Crystals` / `cz-crystals`，移植 `macos-genie` 漏斗几何参数：128 切条共享快照、最小化 560ms / 还原 480ms、curvature 0.85、四方向侧向锁定与 Dock 目标动态跟随），`DOCK_MINIMIZE_MS` 同步 560ms。源码见 `zhouzhehong/Crystals`。

### 改进与本地化（Changed / i18n）
- **桌面全局简体中文**（`Firmament`、`Desk`、`Shelf` 新增 `CzZh.h` 与菜单接入，支持 `CUARZO_LANG=en` 一键切回英文，附 `cuarzo-zh-rollback` 回滚脚本）。源码见各自 fork。
- **中文日期时间格式修复**（`Core` `CZDate.cpp` 中文 locale 下输出 `星期X M月D日 HH:MM`，修 glibc 裸缩写问题）。源码见 `zhouzhehong/Core`。

### 修复（Fixed）
- **开机动画 r2**：Rust + C ioctl shim 重写 `cuarzo-plymouthd`（完整源码在 Release 源码包 `components/boot/cuarzo-plymouthd/`），修复 r1 的 DRM ioctl 参数错误打不开显卡、fb0 兜底不重试 DRM、`plymouthd.conf` 重复 `[Daemon]` 段导致关机报错以及安装自检误报退出 1；附一键 `rollback.sh`。
- **0.1.1 / r8 启动与安装基础修复**（完整源码归档在 Release 源码包 `components/boot/boot-0.1.1/`）：内核 `7.4.0-cuarzo2` 补 `fbcon` 文字控制台、`i915` 早期加载与 I2C/Elan 触控板驱动（保留旧内核兜底）；GRUB 去 `nomodeset` 加 `quiet splash`；greetd + `cz-doorman` 锁屏修复无限重启循环；离线补齐 `dosfstools`/`e2fsprogs`/`cracklib-runtime` 等依赖包。
- **ISO 构建脚本修复**（`scripts/build_all.py` 修复版与 patch 在 Release 源码包 `components/iso-build-fix/`）：内核强制启用并断言 `SYSFB`/`FB`/`FRAMEBUFFER_CONSOLE`/`DRM_SIMPLEDRM`/`DRM_FBDEV_EMULATION`（修硬盘启动黑屏无控制台）；minbase 安装 `allowlist` 补入 `dosfstools`、`e2fsprogs`、`squashfs-tools`、`zstd`、`cracklib-runtime`、`wamerican`（修 Calamares 分区格式化失败与密码字典检查报错）。

### 安全与稳定性说明
- r5 安装脚本只原子替换 `cz-shelf`、`cz-crystals` 二进制文件，不在运行中 kill/重启桌面服务，需注销重登生效，附 `cuarzo-anim-rollback` 一键回滚。
- 上游组件全部保留原 `LICENSE`（LGPL-2.1）与版权头，完整修改源码已同步公开到 5 个组件 fork 仓库与 Release 源码包中。
