# Cuarzo Clean OS

一个从零搭建的极简、干净桌面 Linux 发行版：**原版 Linux 7.4 主线内核源码自编译 + Debian 13（trixie）`minbase` 纯净底座 + Cuarzo 自研桌面**，彻底不安装 GNOME Shell / Mutter / GDM3 / Plasma 等默认笨重桌面外壳。

## 核心设计原则（严格按约定执行）

1. **原版主线内核**：直接从 `cdn.kernel.org` 获取 Linux 7.4 原版源码编译，针对华硕 K401UQK（i5-7200U + Intel HD 620 + NVIDIA 940MX 双显卡本）精简无关驱动模块：
   - 保留 `i915` 核显、`iwlwifi`/`iwlmvm`（Intel AC 8265 无线）、NVMe/SATA 存储、USB xHCI/EHCI、Realtek/Intel 有线网卡、HDA Realtek 声卡；
   - 显式关闭 `nouveau` 开源 N 卡驱动，避免 Optimus 双显卡笔记本开机黑屏或抢占核显；
   - 关闭媒体采集卡/KVM 虚拟化/机顶盒解码等与笔记本日常无关的大批驱动；开启 `SQUASHFS`、`OVERLAY_FS` 支持 Live U 盘模式。
2. **底座零桌面预装**：用 `debootstrap --variant=minbase` 从零构建 Debian 13 最小系统，只按显式白名单装包（`--no-install-recommends`），绝不顺手拉入 GNOME 全家桶。
3. **应用取舍规则**：
   - **Cuarzo 自带组件一律用 Cuarzo 的，底座重复项全部删除/不装**：
     - 桌面/文件管理器/压缩解压：`cz-desk`（不装 Nautilus / Thunar / PCManFM / Dolphin）
     - 图片与 PDF 查看：`cz-retina`
     - 系统设置：`cz-settings`
     - 浏览器：`cz-voyager`（基于 Cuarzo 定制 WPE WebKit）
     - 顶栏 / Dock / 启动台 / 通知 / 全局菜单：`cz-firmament` / `cz-shelf` / `cz-launchpad` / `cz-gazette` / `cz-appmenu`
     - 合成器：`cz-crystals`（基于自研 Louvre Wayland 库）；锁屏：`cz-doorman`
     - 日历 / 通讯录 / 提醒 / 邮件：`cz-calendar` / `cz-contacts` / `cz-reminders` / `cz-mail`
   - **Cuarzo 没有自带的，由底座精简补位**：
     - 终端模拟器：`foot`（Wayland 原生轻量终端）
     - 纯文本编辑器：`mousepad`
     - GUI 任务管理器：`xfce4-taskmanager`（另附 C++ 写的命令行 `btop` 做内存/CPU 监控）
4. **轻量登录与权限接口**：使用 `greetd` + `tuigreet`（不装 GDM/SDDM/LightDM 重型显示管理器），PAM 配置 `pam_systemd.so` + `pam_loginuid.so`，确保 Louvre 合成器通过 logind 正常拿到显卡 seat 和 `systemd --user` 会话。
5. **小内存友好（目标 4GB 物理内存机型）**：
   - 默认关闭 `apt-daily` / `apt-daily-upgrade` 后台自动更新定时器；
   - 屏蔽 `packagekit` 后台守护进程（Cuarzo 桌面不依赖它）；
   - 中文字体预装 `fonts-noto-cjk` + 图标字体 `Inter` + `fcitx5` 拼音输入法；
   - 安装到硬盘后由 systemd 一次性服务自动删除 Live 试用账号 `liveuser` 并自注销；卸载 Live 专用的 `live-boot`/`live-config` 与安装器由 Calamares 官方 Debian 配置自动完成。

## 使用与安装（单系统替换）

1. 下载 ISO 和 `SHA256SUMS.txt`（发布链接与校验值在每次发布构建后更新到本 README 底部），校验 SHA256 一致。
2. 在 Windows 下用 **Rufus**（选 DD 或默认 ISO 模式均可）或 **Ventoy** 把 ISO 写入 U 盘。
3. 华硕笔记本开机按 `Esc`/`F2` 进 BIOS，确认 **Secure Boot 关闭**（自编译内核未做微软 Secure Boot 签名），从 U 盘启动。
4. 默认菜单 `Live Try Desktop` 进入 U 盘试用桌面（Live 模式自动以 `liveuser` 登录桌面，密码 `live`，sudo 免密）。桌面上有“安装 Cuarzo Clean OS”快捷方式，或在应用列表中运行 Calamares。
5. 在 Calamares 分区步骤选择擦除整块 SSD 建立单系统（会替换掉原有的开鸿 KaihongOS），格式化为 `ext4`。安装完成后拔掉 U 盘重启，进入 `tuigreet` 登录界面输入你安装时创建的账号密码即进入 Cuarzo 桌面。

## 关于苹方字体（版权合规说明）

苹方（PingFang SC）是 Apple 的闭源商业字体，公开仓库与公开 ISO **不分发任何苹方字体文件**。ISO 默认使用 Cuarzo 官方原生搭配的 Inter 字体及 Noto CJK 中文字体。如果个人在自己电脑上使用已提取的苹方字体，可在安装好系统后于本地用户目录中自行替换（无需 root，不影响系统包）。

## 完整构建脚本与内核配置归档

完整可复现构建脚本、完整 Linux 7.4 `.config` 和软件包审计报告已打包为源码归档：

- 源码包下载：https://aka.doubaocdn.com/s/4dC4qZXp2e
- 本仓库 `scripts` 说明与精简覆盖项见 `kernel/` 目录。

## 许可证

- 构建脚本：MIT License
- Linux 内核：GPL-2.0；Debian 软件包遵循各自许可证；Cuarzo 各组件遵循 LGPL-2.1。
