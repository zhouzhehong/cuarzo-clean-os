# Cuarzo Clean OS 0.1

纯净、单系统、低内存占用的 Linux 发行版：**原版 Linux 7.4 主线内核自编译 + Debian 13 `minbase` 底座 + Cuarzo 原生桌面环境**。

## 设计原则

- **内核原版干净**：直接从 kernel.org 拉取 Linux 7.4 主线源码编译（`LOCALVERSION=-cuarzo`），不打第三方补丁；关闭 Nouveau（避免双显卡老本黑屏），内置笔记本常用的 i915、IWLWIFI/iwlmvm、AHCI、NVMe、USB、HD-Audio 驱动，启用 `USER_NS`、`FUSE_FS`、`BPF_SYSCALL`、`ZRAM`。
- **桌面只有 Cuarzo**：不装 GNOME、KDE Plasma 桌面壳或主题换皮。顶栏 Firmament、Dock（Shelf）、桌面与文件 Desk、启动台 Launchpad、通知 Gazette、合成器 Crystals、设置、看图 Retina、浏览器 Voyager、锁屏 Doorman 均为 Cuarzo 官方原生组件。
- **重复软件严格剔除**：文件管理器、看图、浏览器、设置、日历、邮件等一律使用 Cuarzo 自带的；底座只在 Cuarzo 缺失的品类补位（终端 `foot`、文本编辑器 `mousepad`、图形任务管理器 `xfce4-taskmanager`、命令行 `btop`）。
- **4GB 内存友好**：内置 `zram-generator`（lz4 内存压缩交换，容量为物理内存一半且上限 2GB，纯内核实现、无后台守护进程），防止内存打满卡死。
- **安装前后干净分离**：U 盘 Live 模式自动进入桌面（账号 `liveuser`）；安装到硬盘后首次启动自动删除 `liveuser`、Live 自动登录配置和诊断探针，进入 `greetd` + `tuigreet` 正常密码登录。

## 下载与校验

- Release 页面：https://github.com/zhouzhehong/cuarzo-clean-os/releases/tag/v0.1.3
- ISO 直链：https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.3/Cuarzo-Clean-OS-0.1-amd64.iso
- SHA256 校验值：https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.3/SHA256SUMS.txt
- 动画补丁安装程序（自解压 `.run`）：https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.3/cuarzo-animation-patch_0.1.3_amd64.run
- 安装程序 SHA256：https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.3/cuarzo-animation-patch_0.1.3_amd64.run.sha256
- 纯净度审计报告：https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.3/FINAL_AUDIT.txt

已有 Cuarzo Clean OS 0.1 系统可用下面一条命令安装动画补丁；补丁安装完成后会自动重启。ISO 0.1.1 已预装同一补丁：

```bash
tmp="$(mktemp --suffix=.run)" && curl -fL https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.3/cuarzo-animation-patch_0.1.3_amd64.run -o "$tmp" && chmod +x "$tmp" && sudo "$tmp"
```

补丁保留 Cuarzo 原生 Shelf / Crystals 组件，`.run` 内部携带经过 SHA256 校验的安装负载，通过可卸载的 dpkg-divert overlay 部署；执行 `sudo dpkg -r cuarzo-animation-patch` 可恢复原始可执行文件。

每次推送到 `main` 分支，`GitHub Actions` 会自动完成：编译 Linux 7.4 内核 -> 构建 `minbase` chroot -> 纯净度硬断言审计（禁止任何 `gnome-*`、GNOME Shell、Nautilus/Thunar/Dolphin 等重复应用） -> 打包 BIOS/UEFI 双引导 ISO -> QEMU UEFI 实机启动、抓 20 帧屏幕截图、串口输出内存报告并自动打开浏览器与终端验证窗口渲染。

## 安装步骤（U 盘写入会清空 U 盘数据）

1. 用 **Rufus**（DD 模式或 ISO 模式均可）、**balenaEtcher** 或 **Ventoy** 把 `Cuarzo-Clean-OS-0.1-amd64.iso` 写入 U 盘。
2. 华硕笔记本关机，插入 U 盘，开机连续按 **Esc**（启动菜单）或 **F2**（BIOS），选择 UEFI 模式下的 U 盘启动（Secure Boot 需关闭，因自编译内核未做微软签名）。
3. GRUB 菜单默认第一项 `Cuarzo Clean OS - Live Try Desktop`：先用 Live 试用验证 Wi-Fi（Intel AC 8265）、触控板、声音、亮度、电源电量显示是否正常，**Live 试用不会改动硬盘数据**。
4. 确认无误后双击桌面右侧的 **“安装 Cuarzo Clean OS”** 图标打开 Calamares：分区方式选择**抹掉整个磁盘**（自动单系统覆盖原系统），按提示创建你的正式用户名和密码完成安装并重启。

## 关于苹方字体

苹果苹方（PingFang SC）是闭源商业字体，不能打包进公开分发的 ISO 和 GitHub 仓库。镜像内置开源的 `Inter` 英文字体 + `Noto Sans CJK` 中文字体。如需苹方观感，可在进入桌面后自行将合法提取的苹方字体放入 `~/.local/share/fonts/` 并执行 `fc-cache -f` 后通过字体配置替换默认 sans-serif 字体。

## Cuarzo QoS 调度引擎（内置苹果式四级服务质量调度）

本系统内置了纯 C 编写的轻量调度守护 `cuarzo-qosd`（静态编译、零堆内存分配，常驻内存约 1～2 MB），源码位于 `scripts/cuarzo-qosd.c`。构建时由 `scripts/qos_patch.py` 在精确 commit 检出代码上原地注入配置，带严格断言、C 源码 SHA256 与 Shell 语法自检。

内核特性（自编译 Linux 7.4）：
- `CONFIG_MEMCG=y` / `CONFIG_PSI=y` / `CONFIG_CFS_BANDWIDTH=y`：支持内存保护、PSI 压力感知和后台 CPU 配额。
- 默认启用桌面完全抢占：`preempt=full`（写入 GRUB 启动参数）。

四级 QoS 分级（映射 macOS 的 UserInteractive / UserInitiated / Background QoS 与 App Nap）：
- **UI 保护**：合成器与桌面组件自动设为 `nice=-10`、I/O 高优先级、`oom_score_adj=-700`（极端内存耗尽时优先保护桌面不黑屏）；PipeWire/WirePlumber 保留 rtkit 实时音频调度并加 OOM 保护 `-500`。
- **前台交互应用**：浏览器及其 WebKit 网页子进程、终端 `foot` 及其内部运行程序等保持普通交互优先级，绝不降级。
- **后台批处理任务**：`updatedb` 等索引/清理任务切到 `SCHED_IDLE`（前台空闲时才运行）。
- **后台非交互包更新**：`apt`/`dpkg` 若不是用户在终端中手动执行的，自动切到 `SCHED_BATCH` 并限制 I/O 优先级；用户在终端里手动执行不会被限速。

模式切换（终端执行）：
- `cuarzo-qos-mode`：查看当前模式与主要进程的调度状态。
- `cuarzo-qos-mode elastic`：苹果式弹性 QoS（默认）。
- `cuarzo-qos-mode ui-core`：核 0 专属桌面模式（桌面固定在 `ui_cpus`，后台任务固定在 `bg_cpus`）。

配置文件位于 `/etc/cuarzo-qos/`（`qos.conf` 以及各分级 `.list` 列表），修改后执行 `sudo systemctl restart cuarzo-qosd` 生效。
