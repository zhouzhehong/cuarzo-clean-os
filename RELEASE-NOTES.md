# Cuarzo Clean OS 0.1.2 更新日志（Update Notes）

发布日期：2027-01-01

---

## 〇、动画补丁 r8：Dock 图标真实放大与最小化真透视漏斗修复（2027-01-01 最新增量更新，推荐覆盖安装）

> **适用人群**：已安装 0.1.2 或装过动画补丁 r5 / r6 / r7，遇到 **“Dock 玻璃条伸缩但图标没变大、放大或退出时卡死（鼠标移几下又恢复）”** 以及 **“最小化/还原动画跟之前一样、没有斜切漏斗效果”** 的用户。**直接覆盖安装 r8 即可，无需重装系统。**

### 修复内容
1. **Dock 图标真实放大 + 放大/退出不卡死（Shelf / cz-shelf）**
   - 根因：r7 把 item 设为长方形并将 icon 脱离原生 Relative + 100% 跟随，只改了外层玻璃条宽度；同时在 layoutEvent 中重入布局并手动 calculate()，破坏原生布局渲染顺序，加上原生 updateInputRegion() 清零扩展输入区导致鼠标移入上方图标误触发 PointerLeave 卡死循环。
   - 修法：对齐 penso/dock AppTile 与原生 DockItem::applySize 契约，DockItem 直接作为边长 iconSize * scale 的正方形图标盒、底部对齐原生图标基线，icon 保持原生 Relative + 100% 由 AKImageFrame 绘制清晰贴图；移除 layoutEvent 重入与手动 calculate()，放大期间输入区向上扩展覆盖图标、退出完整复原原生布局。
2. **最小化/还原斜切漏斗真正生效（Crystals / cz-crystals）**
   - 根因：r7 在透视矩阵下调用 canvas.drawImageRect(...)，Skia 对透视矩阵不做纹理采样而退化成普通矩形绘制，因此看起来跟之前一样没有斜切。
   - 修法：严格按 macos-genie 原版 geometry.js 单应矩阵 M = fromF * H * pre 计算每片梯形目标四边形 SkPath，改用 SkImage::makeShader 局部矩阵做连续透视纹理采样，保留 1px 源重叠防缝与细描边，漏斗目标几何按原版静态锁定，保留原版缓动与尾部淡出；已用同版本 libcz-skia.so 离线渲染 5 帧序列验证漏斗形状与收束位置正确。

### 包信息
| 文件名 | 大小 | SHA-256 |
| --- | --- | --- |
| Cuarzo-0.1.2-native-anim-patch-r8.run | 2399629 字节（约 2.29 MB） | ac845fcc73dda52774705546f37f7c9bb5ab3d7f3d1e5a8b071b97946af75877 |
| Cuarzo-0.1.2-native-anim-source-r8.tar.gz | 399455 字节 | e94f30d2551178dd24ef1bdcfa269776d77f92374c7df6a2d5fd0eaeef33a5ab |

### 一键安装 r8（终端粘贴执行，覆盖 r5 / r6 / r7）
```bash
curl -fL --retry 3 -o /tmp/cz-r8.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-native-anim-patch-r8.run" && echo "ac845fcc73dda52774705546f37f7c9bb5ab3d7f3d1e5a8b071b97946af75877  /tmp/cz-r8.run" | sha256sum -c - && sudo sh /tmp/cz-r8.run; rm -f /tmp/cz-r8.run
```
- 国内下载慢可用加速源（把上面链接替换为 `https://aka.doubaocdn.com/s/876nBaqUEM` 或 `https://aka.doubaocdn.com/s/QHF6XC4ee9`，文件与哈希完全相同）。
- 装完请**注销当前桌面重新登录或重启电脑**（脚本不强杀桌面进程，避免黑屏）。
- 回滚：`sudo /usr/local/sbin/cuarzo-anim-rollback` 固定恢复到干净的“r4 中文 Dock（无放大）+ 原版缩放动画”，不影响中文顶栏/桌面/日期。
- 源码已同步：zhouzhehong/Shelf（main）与 zhouzhehong/Crystals（main）对应源文件哈希与编译源一致。

### 如实范围说明
- 最小化动画当前使用窗口开始变形时的快照纹理（Snapshot::Toplevel），尚未改为 macos-genie 的实时窗口 Live clone 克隆模式；harbour Poof 参数逐项对齐、MacOSDock magnification.ts 备选放大镜切换，以及参考仓库未包含的系统其它动画本次未改动。
- **完整 ISO 镜像本次未重新打包**：v0.1.2 的 ISO 内预装仍为首次发布时的动画版本，ISO 新装系统后覆盖安装 r8 增量包即可获得本次修复效果。

---


## 〇、r7 动画与 Dock 放大卡死修复（历史版本）

> **适用人群**：所有当前装的是 r5 或 r6 动画补丁、遇到“Dock 鼠标滑过放大后移开卡住不动，鼠标划几下又恢复，再滑入退出又卡”以及“最小化还原动画斜切不对/像纸条”的用户。**直接覆盖安装 r7 即可，无需重装系统。**

### r7 修复内容
1. **Dock 放大退出卡死彻底修复（严格按 `penso/dock` 原版源码逐行翻译，不再自造状态机）**
   - **根因**：之前版本移植时没有按 `penso/dock` 原版的鼠标状态机翻译，而是自己另写了一套 C++ 定时器控制逻辑：
     - 在动画运行中调用 `setDuration()`（系统 `CZLinearAnimation` 官方规定运行中调用无效）加 `reset()`，退出时计时与状态错位；
     - `PointerLeave` 里强行把 `hoverActive` 改回 `true`、多处抢着改 `m_lensHover` 并中途停掉收摊定时器；
     - 输入区域只覆盖玻璃条本身，鼠标移到上方放大图标时收不到鼠标事件，全靠定时器瞎猜。
   - **r7 修法（1:1 对照 `penso/dock` 的 `DockShelf.qml` 与 `DockModel.js`）**：
     - `trackPointer()`：逐行翻译原版的 `axis` / `distance` / `reach` 迟滞判定公式和“退出时保留最后鼠标位置收缩”逻辑；
     - `magnify` + `onMagnifyChanged`：只在放大开关真正翻转的那一刻记录 `rampFrom`、`rampTarget`、`rampDuration`（`fishDuration` 公式）并清零 `rampElapsed`；
     - `FrameAnimation`：用 `CZTimer` 按真实流逝时间 `frameTime` 累加 `rampElapsed` 推进 `fishTransition`，**必定在设定时长内精确到达终点并自动归位复原，不存在状态卡死**；
     - `PointerLeave`：严格按原版只写 `hoverActive = false`，不强行改回 `true`；
     - 放大期间向上扩展输入区域覆盖放大图标（等价原版 `depth` 上方透明区域接收鼠标事件），退出时完整复原输入区与图标布局；
     - 图标缩放严格遵循原生 `DockItem::applySize()` 贴图契约（`fullSize` 和 `shadowMargin` 固定使用基础尺寸，不再每帧变动），图标实色清晰，退出后通过 `setMetrics` 完整恢复原位。
2. **最小化/还原斜切漏斗动画（`cz-crystals`）+ 防打断保护**
   - 使用按 `macos-genie` `geometry.js` 原公式逐片计算的 **3×3 透视矩阵斜切投影**（漏斗斜边和曲面连续，不再是长条近似）；
   - 新增窗口可见性保护：还原动画若被中途打断或替换，自动恢复真实窗口显示，杜绝窗口被隐藏找不回来。

### r7 包信息
| 文件名 | 大小 | SHA-256 | 说明 |
| --- | --- | --- | --- |
| `Cuarzo-0.1.2-native-anim-patch-r7.run` | 2398750 字节（约 2.29 MB） | `5592c8ff9ecd0d8471570d18b500cf4d8939edc10e4a6dca2cf2a61ab6343890` | r7 动画与 Dock 修复增量安装包（内含 r4 中文 Dock 菜单，不影响顶栏/桌面/日期汉化） |
| `Cuarzo-0.1.2-native-anim-source-r7.tar.gz` | 395000 字节 | `0eff1e2f9d58041422a1e5f2d00aaa7a46fbc17b1810bbafbd5ac6de9c892424` | r7 完整对应源码包（含精确源码树、r6→r7 差异补丁与编译说明） |

### 一键安装 r7（终端粘贴执行，覆盖 r5 / r6）
```bash
curl -fL --retry 3 -o /tmp/cz-r7.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-native-anim-patch-r7.run" && echo "5592c8ff9ecd0d8471570d18b500cf4d8939edc10e4a6dca2cf2a61ab6343890  /tmp/cz-r7.run" | sha256sum -c - && sudo sh /tmp/cz-r7.run; rm -f /tmp/cz-r7.run
```
- 装完请**注销重新登录或重启电脑**。
- 回滚：`sudo /usr/local/sbin/cuarzo-anim-rollback` 固定恢复到干净的“r4 中文 Dock（无放大）+ 系统原版缩放动画”，不会退回 r5/r6，不影响中文顶栏/桌面/日期。
- **范围如实说明**：r7 专注把用户当前反馈的“Dock 放大退出卡死”和“最小化斜切效果”修稳、修对；`macos-genie` 的 Live clone 实时克隆模式、`harbour` 的 Poof 参数对齐、`MacOSDock` 放大镜模式切换等其余全量扩展项将在后续版本继续推进（r7 不冒充四仓库 100% 全量完成）。
- **源码与二进制一致性**：`zhouzhehong/Crystals` 与 `zhouzhehong/Shelf` 对应源码已与本地编译二进制的源文件做 SHA-256 核对一致。

---


---

## 〇、r6 原生动画与 Dock 图标修复（历史版本）

> **适用人群**：已安装 Cuarzo Clean OS 0.1.2 并装过 r5 动画补丁（遇到“还原动画像纸条/先挤扁条不像苹果”“Dock 图标半透明/发虚”）的用户，以及全新安装的用户。**直接覆盖安装 r6 即可，无需重装系统。**

### 修复内容（源码级）
1. **窗口最小化 / 还原动画换成真正的 3×3 透视矩阵（homography）**
   - **r5 为什么看着怪**：r5 用 128 个普通的轴对齐矩形图片条（`AKImage`）模拟漏斗，每条宽度只取梯形两端平均值，画不出漏斗两侧的斜边与连续曲面；还原前半段边缘竖直、像“先挤出一根扁长纸条再展开”。
   - **r6 怎么改的**：改用单个 Skia `AKCanvas` 画布节点，逐字移植 `macos-genie` 原版 `geometry.js` 的单应矩阵公式（`M = fromF * H * pre`），通过 Skia 的透视矩阵把每一片精确投影到带斜边的漏斗四边形上，相邻片边缘数学重合，并保留 1px 源重叠防接缝；同时保留 `macos-genie` 原版的时序缓动（最小化 560ms / 还原 480ms、`EASE_IN_OUT_SINE`）与 `tailFade` 容器淡出。
2. **Dock 图标半透明 / 发虚修复**
   - **原因**：r5 做鼠标波浪放大时只改图标控件的宽高为浮点数，没有同步 `DockIcon` 内部阴影贴图管线的 `fullSize` 和 `shadowMargin` 参数，破坏了原生 `AKImageFrame` 的贴图契约，导致边缘重采样发灰、发虚。
   - **r6 怎么改的**：图标尺寸全部整数像素对齐，放大时同步调用原生 `icon.setFullSize()` 与 `icon.setShadowMargin(DockIcon::MarginFor())`，恢复与原版完全一致的 `DockIcon` 贴图与阴影尺寸契约，并加了防重入保护。**鼠标波浪放大功能保留不变。**

### r6 包信息
| 文件名 | 大小 | SHA-256 | 说明 |
| --- | --- | --- | --- |
| `Cuarzo-0.1.2-native-anim-patch-r6.run` | 2407622 字节（约 2.3 MB） | `1b1751d9d846e103b9e5749f1190a27f398f240b036f2a100e73614efd7123eb` | r6 动画与 Dock 修复增量安装包（内含 r4 中文 Dock 菜单，不影响顶栏/桌面/日期汉化） |
| `Cuarzo-0.1.2-native-anim-source-r6.tar.gz` | 393707 字节 | `02d6830fb107810b08360fd788fe5f4579c119c63c2639c53ae0aec4cce11d5d` | r6 完整对应源码包（含编译 `cz-crystals` 和 `cz-shelf` 的精确源码树、r5→r6 差异补丁与编译说明） |

### 一键安装 r6（终端粘贴执行）
下载自本 Release，自动校验 SHA-256 后安装并清理临时文件：

```bash
curl -fL --retry 3 -o /tmp/cz-r6.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-native-anim-patch-r6.run" && echo "1b1751d9d846e103b9e5749f1190a27f398f240b036f2a100e73614efd7123eb  /tmp/cz-r6.run" | sha256sum -c - && sudo sh /tmp/cz-r6.run; rm -f /tmp/cz-r6.run
```
- 安装完成后请**注销重新登录或直接重启电脑**（脚本不会强杀运行中的桌面进程，避免黑屏/掉线）。
- **回滚改进**：r6 的 `/usr/local/sbin/cuarzo-anim-rollback` 现在**固定恢复到“r4 中文版 Dock（无放大）+ 原版 Scale 缩放动画”**，不会退回你不喜欢的 r5，也不影响顶栏/桌面/日期中文。如需恢复 r5 可重新运行上面的 r5 安装包。
- **对应开源源码同步位置**：
  - `https://github.com/zhouzhehong/Crystals`（`src/Effects/MinimizeAnimation.h` 与 `src/Effects/MinimizeAnimation.cpp`，SHA 校验与构建源码一致）
  - `https://github.com/zhouzhehong/Shelf`（`src/Surfaces/Dock.cpp` 与 `src/Surfaces/Dock.h`）
- **验证状态如实说明**：已完成 GCC 14 全量源码编译、与真机运行库的 `LD_BIND_NOW=1` 全量符号重定位自检（0 未定义符号）、`DT_NEEDED` 依赖核对、以及 Fake root 安装与回滚测试；动态画面观感请在真机安装注销重登后确认。

---

维护者：`zhouzhehong`（基于上游 [CuarzoSoftware](https://github.com/CuarzoSoftware) 桌面环境）

本版本汇总了近期针对 **Cuarzo Clean OS**（Linux 7.4 自编译内核 + Debian 13 minbase + 原生 Cuarzo 桌面环境）在真机（ASUS 轻薄本，Intel HD 620 + NVIDIA 940MX 双显卡环境）上进行的全部开源改动，包含 **开机动画与启动/安装修复、桌面全局简体中文本地化、原生 macOS 风格 Dock 波浪放大与 Genie 最小化动画**，以及对应的完整源码与差异补丁。

> **重要说明**：
> - 本次所有预编译补丁包与源码包均由 GitHub Actions 在本仓库公开构建/发布。
> - 所有上游桌面组件（`Core`、`Firmament`、`Desk`、`Shelf`、`Crystals`）的完整修改源码已按 **LGPL-2.1** 要求同步公开到各自独立的 fork 仓库，并保留完整 git 提交历史与原许可证、版权头。
> - 为不触发 `main` 分支的 ISO 重编译覆盖 `v0.1.0` 镜像资产，所有源码与构建脚本归档在独立分支 **`release/v0.1.2`**，历史 Release `v0.1.0`、`v0.1.1` 保持原样未动。

---

## 一、本版本新增与修复总览

### 1. 开机动画重写与启动/安装链路修复
- **开机动画守护进程 r2 原生重写（`cuarzo-plymouthd`）**
  - 基于 Plymouth 24.004.60 设计契约用 **Rust + 精简 C ioctl 胶水层** 深度重写，完整兼容 Plymouth Unix socket 协议、systemd `Type=forking` 启动同步、`KD_GRAPHICS` 控制台屏蔽与退出释放 DRM master 交还桌面。
  - 主题采用简洁的黑底 + 居中 Cuarzo Logo + 细进度条设计（脚本逻辑参考开源主题 `mintosh`，MIT 许可证）。
  - **修复 r1 真机反馈的三个问题**：① DRM 显卡接口 ioctl 参数错误导致打不开 DRM 主设备；② fb0 兜底模式未重试 DRM 导致黑屏；③ 安装末尾自检误报退出码 1。
  - 自动合并修复 `/etc/plymouth/plymouthd.conf` 中重复的 `[Daemon]` 段（该问题会同时导致原版 Plymouth 关机流程报错），并附带完整备份与 `rollback.sh` 一键回滚脚本。
- **0.1.1 / r8 开机与锁屏/触控板基础修复（此前发布于 `v0.1.1`，本次归档完整源码）**
  - 内核 `7.4.0-cuarzo2`：补齐 `fbcon` 文字帧缓冲控制台与 Intel `i915` 早期加载、I2C / Elan 触控板驱动支持，解决安装后硬盘启动卡 `Loading Linux` 或无控制台黑屏的问题；同时保留旧内核 `7.4.0-cuarzo` 作为 GRUB 高级选项兜底。
  - GRUB 配置移除 `nomodeset` 并加入 `quiet splash`，隐藏冗余菜单超时为 3 秒。
  - 登录链路配置为 `greetd` 自动拉起会话 + `cz-doorman` 原生锁屏密码界面（可切换 `lock` / `prompt` 模式），避免 greetd 无限重启循环。
  - 离线安装 `plymouth`、`dosfstools`、`e2fsprogs`、`cracklib-runtime`、`wamerican` 等基础包。
- **ISO 构建脚本修复（提交在 `release/v0.1.2` 分支，供下次出全新 ISO 使用）**
  - `scripts/build_all.py` 内核配置强制开启 `CONFIG_FB=y`、`CONFIG_FRAMEBUFFER_CONSOLE=y`、`CONFIG_DRM_FBDEV_EMULATION=y`、`CONFIG_DRM_SIMPLEDRM=y` 等并加断言。
  - minbase `allowlist` 补全 `dosfstools`（`mkfs.fat`）、`e2fsprogs`（`mkfs.ext4`）、`squashfs-tools`、`zstd`、`cracklib-runtime`、`wamerican`，彻底修复 Calamares 安装器“创建 fat32 / ext4 分区失败”和“新密码无法通过字典检查”问题。

### 2. 中文日期时间显示修复（r3，已包含在 r4 内）
- 修改上游 `Core` 组件 `src/CZ/Core/CZDate.cpp`：修复 glibc 中文 locale 下 `tm_wday` / `tm_mon` 短格式缺少“星期”和“日”字、只显示裸数字或单字（如“五 1月 1”）的问题。
- 中文环境下顶栏时钟与日期格式统一为 `星期X M月D日 HH:MM`；非中文 locale 保持上游原版行为。

### 3. 桌面全局简体中文本地化（r4）
- 在 `Firmament`（顶栏、系统/应用菜单、控制中心、强制退出窗口）、`Desk`（桌面与文件右键菜单）、`Shelf`（Dock 菜单）三个原生组件中接入轻量级词条映射表 `src/CzZh.h`（153 条映射）。
- 不改系统 locale 文件、不动翻译 catalog，默认中文环境直接显示“访达”“窗口”“关于本机”“系统设置”等简体中文界面。
- **一键切回英文**：设置环境变量 `CUARZO_LANG=en` 并注销重新登录即可恢复英文，无需改代码或重装。
- 提供独立回滚脚本 `/usr/local/sbin/cuarzo-zh-rollback`。

### 4. 原生 macOS 风格动画替换（r5）
> 方案说明：用户提供的 4 个参考仓库中，`harbour`（Hyprland / Quickshell）、`macos-genie`（GNOME Shell 扩展）、`MacOSDock`（GNOME Shell 扩展）、`penso/dock`（Quickshell）都不是 Cuarzo 原生桌面能直接加载的形态。因此我们没有套皮或用外部脚本模拟，而是**提取其中最精确的两套核心数学公式，用 C++ 原生写进 Cuarzo 的 Dock（`Shelf`）和合成器（`Crystals`）**，把原本的缩放/淡入淡出替换掉。4 个参考仓库中的 `harbour` 与 `MacOSDock` 属于同类弹性/放大效果，其数学核心已由 `penso/dock` 的精确逆向公式和 `macos-genie` 的漏斗几何完整覆盖，故不重复叠加冲突代码。

- **A. Dock 鼠标波浪放大（移植到 `Shelf`，`cz-shelf`）**
  - 核心公式取自 [`penso/dock`](https://github.com/penso/dock) 中对苹果 `Dock.app`（2571.0.6.402）的逆向分析文档与 `DockModel.js`：
    - 峰值放大倍率 `1.32`（`unit = tile/40`、`cell = 52*unit`、分隔槽 `16*unit`、半径 `R = 3*cell`）。
    - 正弦位移幅度公式 `amp = cell*(peak-1)*strength/(2*sin(π/12))`、18 步二分搜索定位鼠标焦点、横向平滑位移。
    - 时长公式 `floor(1 + 42*ln(1 + |sizeDelta|/2))`（已验证 `sizeDelta=48` 时精确输出 **136ms**）与余弦缓动 `0.5 - 0.5*cos(πt)`。
  - 标签气泡时序：首次进入放大等待 `180ms` 显示，悬停会话内在图标间移动立即切换标签，离开延迟 `120ms` 隐藏。
  - 细节保护：图标底边固定向上伸出玻璃框（不撑高 Dock 背景框，不移动运行指示点）；热区覆盖上方伸出区域防止闪烁；拖拽、DND、菜单打开、自动隐藏中自动抑制放大。
  - **与 r4 汉化合并编译**：本包内的 `cz-shelf` **同时包含 r4 的全部 Dock 汉化内容**。
- **B. 最小化 / 还原神奇吸入动画 Genie（移植到 `Crystals`，`cz-crystals`）**
  - 参数与几何严格取自 [`SekiroKenjii/macos-genie`](https://github.com/SekiroKenjii/macos-genie)（`curvature=0.85`、`leadFrac=0.58`、`trailFrac=0.38`、`absorbDepth=0.6`、`tailFade=0.08`）。
  - 使用 **128 个 `AKImage` 条带共享窗口快照**实现漏斗式弯曲吸入与还原，最小化时长 `560ms`、还原 `480ms`，缓动 `EASE_IN_OUT_SINE`；`Shelf` 中 `DOCK_MINIMIZE_MS` 同步调为 `560ms`。
  - 支持 Bottom / Top / Right / Left 四个方向锁定漏斗侧向，每帧动态跟随 Dock 图标位置（支持多显示器与无 Dock 屏幕底部兜底），保留上游背景模糊烘焙与窗口可见性同步逻辑。
  - **数学验证**：C++ 实现与参考仓库原版 JS 实现逐帧/逐组对比，Genie 32 帧最大几何误差 `< 0.0001` 像素，Dock 36 组输入最大误差 `< 0.0002` 像素。
  - **安装安全设计**：安装脚本**只原子替换 `cz-shelf` 和 `cz-crystals` 两个文件，绝不在运行中强杀或重启桌面服务**（避免脱离 `cuarzo-session.env` 会话环境导致顶栏/Dock 掉线的问题），安装后**注销重新登录或重启电脑**即可加载新动画。独立回滚脚本 `/usr/local/sbin/cuarzo-anim-rollback` 可将 `cz-crystals` 恢复原版、`cz-shelf` 恢复为 r4 汉化版。

---

## 二、安装包说明与推荐安装顺序

本次 Release 附带以下可直接下载的预编译包（均支持 `curl` 下载到 `/tmp` 后用 `sha256sum -c` 校验再执行）：

| 文件名 | 大小（约） | SHA-256 | 作用与适用场景 |
| --- | --- | --- | --- |
| `Cuarzo-0.1.1-boot-patch-r8.run` | 18.9 MB | 见 `v0.1.1` Release（本 Release 附 `SHA256SUMS`） | 适用于尚未刷入 `0.1.1 / r8` 的旧 ISO 安装系统（已装 r8 或已正常启动可跳过） |
| `Cuarzo-0.1.2-splash-patch-r2.run` | 287 KB | `ed4c12380514d7d4b079ee93ce5a78faadacee8f92c237e91ea8ccbc171967bf` | 开机动画 r2 重写版（黑底 Logo + 进度条，修复 r1 全部问题） |
| `Cuarzo-0.1.2-desktop-zh-patch-r4.run` | 1.9 MB | `7d3b53fac12c8d5df434592c48f5a8bfa959afe8c2e15942da9fb1c2542e674f` | 桌面全局汉化 + 中文日期合并版（已包含 r3） |
| `Cuarzo-0.1.2-date-zh-patch-r3.run` | 180 KB | `7e2c4816053a8e86ea691639fa0b2ef7f6703bf6fb34b533f8490fafd8fdea07` | 仅中文日期修复（可选，若装 r4 则无需单装） |
| `Cuarzo-0.1.2-native-anim-patch-r5.run` | 1.2 MB | `d93016a082620dcb16db7701ccde03aaf2d8c10e5bee76f6088b496587ebc899` | 原生 Dock 波浪放大 + Genie 最小化动画（`cz-shelf` 已含 r4 Dock 汉化） |
| `Cuarzo-Clean-OS-0.1.2-source.tar.gz` | ~240 KB | 见 `SHA256SUMS` | 完整对应源码包（含全部上游修改文件、标准 `.patch`、开机动画 Rust/C 源码、r8 补丁器 Rust 源码、ISO 构建修复与第三方许可证说明） |

### 推荐安装顺序（全新安装后或补齐全部效果）
1. （仅旧 ISO 且未装过开机基础补丁时）先装 `r8`（见下方链接）。
2. 装开机动画 `r2`：`Cuarzo-0.1.2-splash-patch-r2.run`。
3. 装全局汉化 `r4`：`Cuarzo-0.1.2-desktop-zh-patch-r4.run`（顶栏/桌面/日期/Dock 菜单一次性全有）。
4. 装原生动画 `r5`：`Cuarzo-0.1.2-native-anim-patch-r5.run`（覆盖 `cz-shelf` 为“汉化+放大”合并版，并更新 `cz-crystals` 为 Genie 版，不会破坏顶栏、桌面和日期汉化）。
5. **注销重新登录（或重启电脑）** 让顶栏、Dock、合成器加载新二进制并读取会话环境。

一键安装 r2 / r4 / r5（从本 Release 直接下载，自动校验 SHA-256 并在执行后清理临时文件，在终端中按 `Ctrl+Shift+V` 粘贴）：

```bash
curl -fL --retry 3 -o /tmp/cz-r2.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-splash-patch-r2.run" && echo "ed4c12380514d7d4b079ee93ce5a78faadacee8f92c237e91ea8ccbc171967bf  /tmp/cz-r2.run" | sha256sum -c - && sudo sh /tmp/cz-r2.run; rm -f /tmp/cz-r2.run
```
```bash
curl -fL --retry 3 -o /tmp/cz-r4.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-desktop-zh-patch-r4.run" && echo "7d3b53fac12c8d5df434592c48f5a8bfa959afe8c2e15942da9fb1c2542e674f  /tmp/cz-r4.run" | sha256sum -c - && sudo sh /tmp/cz-r4.run; rm -f /tmp/cz-r4.run
```
```bash
curl -fL --retry 3 -o /tmp/cz-r5.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-native-anim-patch-r5.run" && echo "d93016a082620dcb16db7701ccde03aaf2d8c10e5bee76f6088b496587ebc899  /tmp/cz-r5.run" | sha256sum -c - && sudo sh /tmp/cz-r5.run; rm -f /tmp/cz-r5.run
```

（如尚未安装开机基础补丁 r8，其 Release 下载地址为：`https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.1/Cuarzo-0.1.1-boot-patch-r8.run`。）

### 各功能独立回滚方式
- 原生动画回滚：`sudo /usr/local/sbin/cuarzo-anim-rollback`（只恢复 `cz-shelf` 到 r4 汉化版、`cz-crystals` 到原版，不影响其它桌面组件）。
- 桌面汉化回滚：`sudo /usr/local/sbin/cuarzo-zh-rollback`。
- 开机动画 r2 回滚：执行安装输出中打印的 `/var/lib/cuarzo-backup/splash-r2-*/rollback.sh`。

---

## 三、开源对应源码仓库索引（满足 LGPL-2.1 源码公开义务）

所有修改均在对应上游 base commit 之上生成独立 commit，保留完整 git diff 与历史：

| 组件 | 开源仓库（含修改源码与说明） | 上游 Base Commit | 对应补丁 |
| --- | --- | --- | --- |
| Core（中文日期） | https://github.com/zhouzhehong/Core | `fd54950` | r3（含于 r4） |
| Firmament（顶栏汉化） | https://github.com/zhouzhehong/Firmament | `73fde4c` | r4 |
| Desk（桌面/右键菜单汉化） | https://github.com/zhouzhehong/Desk | `e647627` | r4 |
| Shelf（Dock 汉化 + 波浪放大） | https://github.com/zhouzhehong/Shelf | `00cf058` | r4 + r5（合并源码） |
| Crystals（Genie 最小化） | https://github.com/zhouzhehong/Crystals | `7b3e26e2` | r5 |

发行版构建修复与开机补丁源码位于本仓库分支：https://github.com/zhouzhehong/cuarzo-clean-os/tree/release/v0.1.2

## 四、验证状态与已知边界（如实说明）
- 已完成：全部修改源码编译与动态链接检查通过（`NEEDED` 依赖列表与原版逐项一致、符号绑定 0 未定义）；中文映射完整性校验通过（153 条词条 0 缺失）；动画公式与参考仓库数值等价测试通过；假根目录（Fake Root）安装与回滚原子替换测试通过。
- 开机动画 r2、汉化 r4 已由作者在实体笔记本真机安装验证生效（顶栏显示中文“窗口”等）。
- r5 原生动画二进制在沙箱中完成编译、依赖、数学等价和安装/回滚验证，**真机画面最终效果以安装后注销重登的实际显示为准**。如发现真机画面或交互异常，可随时运行上述回滚脚本一键还原，并欢迎在本仓库提 Issue 附带 `/usr/local/sbin/` 回滚结果与 `journalctl --user -b` 日志。

## 五、许可证与致谢
- 上游 Cuarzo 桌面组件（Core / Firmament / Desk / Shelf / Crystals）沿用 **GNU LGPL v2.1**（完整源码公开，修改日期与差异声明见各 fork 内 `CuarzoCleanOS-Changes.md`）。
- 开机动画脚本布局参考 `isaacrowntree/mintosh`（MIT License）；Plymouth 协议与行为蓝本来自官方 Plymouth 24.004.60。
- 动画公式与参数来源致谢：[`penso/dock`](https://github.com/penso/dock)（Dock 波浪放大与苹果 `Dock.app` 逆向时序公式）、[`SekiroKenjii/macos-genie`](https://github.com/SekiroKenjii/macos-genie)（漏斗形变几何与默认参数）。同样感谢 [`MaxJW/harbour`](https://github.com/MaxJW/harbour) 与 [`vinnytherobot/MacOSDock`](https://github.com/vinnytherobot/MacOSDock) 提供的参考思路。
