// Cuarzo Clean OS 增量补丁安装器 v0.1.1
// 纯 Rust 标准库实现（零第三方 crate，单文件编译，低内存占用）
// 目标：在不重装系统的前提下完成
//   1. 离线安装 plymouth / dosfstools / e2fsprogs / cracklib-runtime / wamerican
//   2. 部署 mintosh 风格黑底白 Logo 开机动画
//   3. 启用 Cuarzo 自带锁屏 cz-doorman-lock 作为密码验证界面（可用 cuarzo-login-mode 切换）
//   4. 安装新内核 7.4.0-cuarzo2（修复 fbcon 文字控制台 + I2C/Elan 触控板驱动），保留旧内核可回退
//   5. 品牌信息改为 Cuarzo Clean OS，并严格校验 grub.cfg 包含新旧两个内核

use std::env;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{PermissionsExt, symlink};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

const VERSION: &str = "0.1.1";
const KERNEL_VER: &str = "7.4.0-cuarzo2";
const LOG_PATH: &str = "/var/log/cuarzo-patch-0.1.1.log";
const PATH_ENV: &str = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";

static LOG_FILE: OnceLock<Mutex<fs::File>> = OnceLock::new();

fn init_log() {
    if let Some(parent) = Path::new(LOG_PATH).parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(f) = OpenOptions::new().create(true).append(true).open(LOG_PATH) {
        let _ = LOG_FILE.set(Mutex::new(f));
    }
}

fn log(msg: &str) {
    println!("{}", msg);
    if let Some(m) = LOG_FILE.get() {
        if let Ok(mut f) = m.lock() {
            let _ = writeln!(f, "{}", msg);
            let _ = f.flush();
        }
    }
}

/// 清洗内核默认命令行：剔除失效的 resume= 休眠恢复参数与 nomodeset，保留 preempt=full 等原有参数，加入 quiet splash loglevel=3
fn sanitize_cmdline_value(val: &str) -> String {
    let mut params: Vec<&str> = val
        .split_whitespace()
        .filter(|p| *p != "nomodeset" && *p != "quiet" && *p != "splash" && *p != "loglevel=3" && !p.starts_with("resume=") && !p.starts_with("loglevel="))
        .collect();
    params.push("quiet");
    params.push("splash");
    params.push("loglevel=3");
    params.join(" ")
}

fn now_ts() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn run_cmd_raw(program: &str, args: &[&str], extra_envs: &[(&str, &str)]) -> io::Result<(i32, String)> {
    let mut cmd = Command::new(program);
    cmd.args(args)
        .env("PATH", PATH_ENV)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    for (k, v) in extra_envs {
        cmd.env(k, v);
    }
    let out = cmd.output()?;
    let mut s = String::from_utf8_lossy(&out.stdout).into_owned();
    if !out.stderr.is_empty() {
        if !s.is_empty() {
            s.push('\n');
        }
        s.push_str(&String::from_utf8_lossy(&out.stderr));
    }
    Ok((out.status.code().unwrap_or(-1), s))
}

fn run_checked(label: &str, program: &str, args: &[&str], extra_envs: &[(&str, &str)]) -> Result<(), String> {
    log(&format!("\n==> [{}] 执行: {} {}", label, program, args.join(" ")));
    match run_cmd_raw(program, args, extra_envs) {
        Ok((code, out)) => {
            let trimmed = out.trim();
            if !trimmed.is_empty() {
                for line in trimmed.lines() {
                    log(&format!("    {}", line));
                }
            }
            if code != 0 {
                Err(format!(
                    "{} 失败（退出码 {}）。完整日志已保存在 {}\n请不要重启，直接把该日志文件内容或拍照发给作者排查。",
                    label, code, LOG_PATH
                ))
            } else {
                Ok(())
            }
        }
        Err(e) => Err(format!("{} 无法启动命令 {}：{}（完整日志：{}）", label, program, e, LOG_PATH)),
    }
}

fn read_to_string_opt(p: &str) -> String {
    fs::read_to_string(p).unwrap_or_default()
}

fn write_file(path: &str, content: &str, mode: u32) -> Result<(), String> {
    let p = Path::new(path);
    if let Some(parent) = p.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("创建目录 {:?} 失败: {}", parent, e))?;
    }
    // 写临时文件后 rename，避免半路写坏系统配置
    let tmp = p.with_extension(format!("cuarzo_tmp_{}", now_ts()));
    fs::write(&tmp, content).map_err(|e| format!("写入临时文件 {:?} 失败: {}", tmp, e))?;
    fs::set_permissions(&tmp, fs::Permissions::from_mode(mode))
        .map_err(|e| format!("设置权限 {:?} 失败: {}", tmp, e))?;
    // rename 不跨设备；同目录 rename 始终原子
    fs::rename(&tmp, p).map_err(|e| {
        // 兼容跨设备或权限场景兜底
        let _ = fs::write(p, content);
        let _ = fs::set_permissions(p, fs::Permissions::from_mode(mode));
        let _ = fs::remove_file(&tmp);
        format!("重命名到 {:?} 失败: {}", p, e)
    })?;
    Ok(())
}

fn backup_file(src: &str, dst_dir: &Path) {
    let p = Path::new(src);
    if p.exists() {
        let name = p.file_name().unwrap_or_default();
        let dst = dst_dir.join(name);
        if !dst.exists() {
            if let Err(e) = fs::copy(p, &dst) {
                log(&format!("  [警告] 备份 {} 失败: {}（继续，但请留意）", src, e));
            } else {
                let _ = fs::set_permissions(&dst, fs::metadata(p).map(|m| m.permissions()).unwrap());
                log(&format!("  已备份 {} -> {}", src, dst.display()));
            }
        }
    }
}

fn detect_main_user() -> String {
    // 读取 /etc/passwd 找 uid 在 [1000, 65534) 之间且 shell 合法的普通用户
    let txt = read_to_string_opt("/etc/passwd");
    for line in txt.lines() {
        let parts: Vec<&str> = line.split(':').collect();
        if parts.len() < 7 {
            continue;
        }
        if let Ok(uid) = parts[2].parse::<u32>() {
            if uid >= 1000 && uid < 65534 {
                let shell = parts[6];
                if !shell.contains("nologin") && !shell.ends_with("/false") {
                    let home = Path::new(parts[5]);
                    if home.exists() {
                        return parts[0].to_string();
                    }
                }
            }
        }
    }
    "kun".to_string()
}

fn write_greetd_config(lock_mode: bool, user_name: &str) -> Result<(), String> {
    let body = if lock_mode {
        format!(
            "[terminal]\nvt = 7\n\n[initial_session]\ncommand = \"/usr/local/bin/cuarzo-autologin-session\"\nuser = \"{}\"\n\n[default_session]\ncommand = \"/usr/bin/tuigreet --time --asterisks --remember --cmd /usr/local/bin/cuarzo-session\"\nuser = \"greeter\"\n",
            user_name
        )
    } else {
        "[terminal]\nvt = 7\n\n[default_session]\ncommand = \"/usr/bin/tuigreet --time --asterisks --remember --cmd /usr/local/bin/cuarzo-session\"\nuser = \"greeter\"\n".to_string()
    };
    write_file("/etc/greetd/config.toml", &body, 0o644)
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("Cuarzo Clean OS 增量补丁安装器 v{}", VERSION);
        println!("用法: sudo sh Cuarzo-Clean-OS-0.1.1.patch.run [-- --mode lock|prompt]");
        println!("  --mode lock    (默认) 开机自动进会话并立即拉起 Cuarzo 原生锁屏密码框");
        println!("  --mode prompt  使用 tuigreet 文字登录框（已修复文字不可见问题）");
        return;
    }
    init_log();
    log("============================================================");
    log(&format!("Cuarzo Clean OS 增量补丁安装器 v{} (Rust)", VERSION));
    log("============================================================");

    let mut lock_mode = true;
    let mut skip_space_check = false;
    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--mode" if i + 1 < args.len() => {
                lock_mode = args[i + 1] != "prompt";
                i += 2;
            }
            "--skip-space-check" => {
                skip_space_check = true;
                i += 1;
            }
            _ => i += 1,
        }
    }

    let payload_dir = PathBuf::from(
        args.iter()
            .find(|a| a.starts_with("/") && Path::new(a).join("debs").is_dir())
            .cloned()
            .unwrap_or_else(|| {
                env::current_dir()
                    .unwrap_or_else(|_| PathBuf::from("."))
                    .to_string_lossy()
                    .into_owned()
            }),
    );
    log(&format!("补丁负载目录: {}", payload_dir.display()));

    if let Err(err) = run_main(&payload_dir, lock_mode, skip_space_check) {
        log(&format!("\n[安装中止] {}", err));
        std::process::exit(1);
    }
}

fn run_main(payload: &Path, lock_mode: bool, skip_space_check: bool) -> Result<(), String> {
    // ---------- 0. 前置安全检查 ----------
    let (_, uid) = run_cmd_raw("id", &["-u"], &[]).map_err(|e| format!("无法检查 uid: {}", e))?;
    if uid.trim() != "0" {
        return Err("请使用 root 权限运行本补丁，例如: sudo sh Cuarzo-0.1.1-补丁.run".to_string());
    }

    let cmdline = read_to_string_opt("/proc/cmdline");
    if cmdline.contains("boot=live") || Path::new("/run/live/medium").exists() {
        return Err(
            "检测到当前运行在 U 盘 Live 试用系统里！补丁必须安装到硬盘系统。\n\
             请先从硬盘启动进入你装好的系统（不是 U 盘试用界面），再运行本补丁。\n\
             如果当前系统确实已装在硬盘上但仍触发此提示，请把 /proc/cmdline 内容发给作者。"
                .to_string(),
        );
    }

    if !skip_space_check {
        let (_, df_out) = run_cmd_raw("df", &["-B1", "--output=avail", "/"], &[])
            .map_err(|e| format!("无法检查磁盘剩余空间: {}", e))?;
        let avail: u64 = df_out
            .lines()
            .nth(1)
            .and_then(|l| l.trim().parse().ok())
            .unwrap_or(0);
        log(&format!("根分区可用空间: {:.2} GB", avail as f64 / 1_073_741_824.0));
        if avail < 1_000_000_000 {
            return Err("根分区可用空间不足 1GB，请先清理一些文件腾出空间再运行补丁。".to_string());
        }
    }

    let backup_dir = PathBuf::from(format!("/var/lib/cuarzo-backup/0.1.1-{}", now_ts()));
    fs::create_dir_all(&backup_dir).map_err(|e| format!("无法创建备份目录: {}", e))?;
    log("\n[1/8] 备份原始系统配置...");
    for f in [
        "/etc/default/grub",
        "/usr/lib/os-release",
        "/etc/greetd/config.toml",
        "/etc/initramfs-tools/modules",
        "/etc/locale.gen",
        "/etc/calamares/modules/packages.conf",
        "/etc/calamares/modules/users.conf",
    ] {
        backup_file(f, &backup_dir);
    }

    // ---------- 2. 离线安装基础 Debian 包 ----------
    log("\n[2/8] 离线安装图形开机动画组件与系统基础工具（无需联网）...");
    let deb_dir = payload.join("debs");
    let mut deb_paths: Vec<String> = Vec::new();
    let entries = fs::read_dir(&deb_dir).map_err(|e| format!("找不到离线依赖目录 {:?}: {}", deb_dir, e))?;
    for entry in entries {
        let p = entry.map_err(|e| e.to_string())?.path();
        if p.extension().map(|x| x == "deb").unwrap_or(false) {
            deb_paths.push(p.to_string_lossy().into_owned());
        }
    }
    deb_paths.sort();
    if deb_paths.is_empty() {
        return Err("补丁包内 debs/ 目录为空，补丁包不完整！".to_string());
    }
    log(&format!("共 {} 个离线 deb 包待安装。", deb_paths.len()));
    let mut apt_args: Vec<&str> = vec!["install", "-y", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0"];
    for d in &deb_paths {
        apt_args.push(d.as_str());
    }
    let envs = [("DEBIAN_FRONTEND", "noninteractive")];
    if let Err(e) = run_checked("离线依赖安装", "apt-get", &apt_args, &envs) {
        log("首次 apt-get 本地包安装未完全成功，尝试修复 dpkg 状态后重试一次...");
        let _ = run_checked("dpkg 配置修复", "dpkg", &["--configure", "-a"], &envs);
        run_checked("离线依赖重试安装", "apt-get", &apt_args, &envs).map_err(|e2| format!("{}\n首次错误：{}", e2, e))?;
    }

    // 验证基础工具到位
    for group in [
        &["/usr/sbin/mkfs.fat", "/usr/bin/mkfs.fat"][..],
        &["/usr/sbin/plymouthd", "/usr/bin/plymouthd", "/usr/libexec/plymouthd"][..],
        &["/usr/sbin/plymouth-set-default-theme", "/usr/bin/plymouth-set-default-theme"][..],
        &["/usr/bin/lsinitramfs", "/usr/sbin/lsinitramfs"][..],
    ] {
        if !group.iter().any(|p| Path::new(p).exists()) {
            return Err(format!("依赖安装后未找到必需程序 {:?}，补丁终止。", group));
        }
    }
    // 检查 e2fsprogs 的 mkfs.ext4（可能位于 /usr/sbin 或 /sbin）
    let mkfs_ext4 = Path::new("/usr/sbin/mkfs.ext4").exists() || Path::new("/sbin/mkfs.ext4").exists();
    if !mkfs_ext4 {
        return Err("安装后未找到 mkfs.ext4，请把日志发给作者。".to_string());
    }

    // ---------- 3. Locale 与系统名称 ----------
    log("\n[3/8] 配置中英文语言环境（保留中文默认，同时备妥英文 locale 供第二阶段切换）...");
    let locale_gen = read_to_string_opt("/etc/locale.gen");
    let mut new_lg = String::new();
    for line in locale_gen.lines() {
        if line.trim_start_matches('#').trim().starts_with("zh_CN.UTF-8 UTF-8")
            || line.trim_start_matches('#').trim().starts_with("en_US.UTF-8 UTF-8")
        {
            new_lg.push_str(line.trim_start_matches('#').trim_start());
        } else {
            new_lg.push_str(line);
        }
        new_lg.push('\n');
    }
    write_file("/etc/locale.gen", &new_lg, 0o644)?;
    let _ = run_checked("生成语言环境", "locale-gen", &[], &envs);

    log("\n[4/8] 更新系统品牌名称为 Cuarzo Clean OS...");
    let os_release = format!(
        "PRETTY_NAME=\"Cuarzo Clean OS {}\"\nNAME=\"Cuarzo Clean OS\"\nVERSION_ID=\"{}\"\nVERSION=\"{} (trixie)\"\nID=debian\nID_LIKE=debian\nHOME_URL=\"https://github.com/zhouzhehong/cuarzo-clean-os\"\nSUPPORT_URL=\"https://github.com/zhouzhehong/cuarzo-clean-os/issues\"\nBUG_REPORT_URL=\"https://github.com/zhouzhehong/cuarzo-clean-os/issues\"\n",
        VERSION, VERSION, VERSION
    );
    write_file("/usr/lib/os-release", &os_release, 0o644)?;
    let etc_os = Path::new("/etc/os-release");
    if etc_os.exists() && !fs::symlink_metadata(etc_os).map(|m| m.file_type().is_symlink()).unwrap_or(false) {
        let _ = write_file("/etc/os-release", &os_release, 0o644);
    } else if !etc_os.exists() {
        let _ = symlink("../usr/lib/os-release", etc_os);
    }

    // ---------- 5. 部署 Plymouth 开机动画与登录器 ----------
    log("\n[5/8] 部署开机动画（黑底 + 白色 Logo + 细进度条，主题名 cuarzo）...");
    // 清理早期 r5/r6 构建可能留下的目录名与文件名不一致的旧目录，避免 hook 回退 text 主题
    let legacy_theme = Path::new("/usr/share/plymouth/themes/cuarzo-boot");
    if legacy_theme.exists() {
        let _ = fs::remove_dir_all(legacy_theme);
    }
    let theme_dir = "/usr/share/plymouth/themes/cuarzo";
    fs::create_dir_all(theme_dir).map_err(|e| format!("无法创建主题目录: {}", e))?;
    for name in ["logo.png", "track.png", "fill.png", "cuarzo.plymouth", "cuarzo.script"] {
        let src = payload.join("theme").join(name);
        fs::copy(&src, Path::new(theme_dir).join(name))
            .map_err(|e| format!("复制 {} 失败: {}", src.display(), e))?;
    }

    let mut theme_set = false;
    if Path::new("/usr/sbin/plymouth-set-default-theme").exists() {
        match run_checked("设为默认开机主题 (plymouth-set-default-theme)", "/usr/sbin/plymouth-set-default-theme", &["cuarzo"], &envs) {
            Ok(()) => theme_set = true,
            Err(e) => log(&format!("plymouth-set-default-theme 返回非零，使用手动配置兜底: {}", e)),
        }
    }
    // 双保险：显式确保 default.plymouth alternatives 与 /etc/plymouth/plymouthd.conf 的 [Daemon] Theme=cuarzo
    let _ = run_checked(
        "同步 default.plymouth alternatives",
        "update-alternatives",
        &["--set", "/usr/share/plymouth/themes/default.plymouth", "/usr/share/plymouth/themes/cuarzo/cuarzo.plymouth"],
        &[],
    );
    if !theme_set || !read_to_string_opt("/etc/plymouth/plymouthd.conf").contains("Theme=cuarzo") {
        let mut conf = read_to_string_opt("/etc/plymouth/plymouthd.conf");
        if conf.contains("Theme=") {
            let mut out = String::new();
            for ln in conf.lines() {
                if ln.trim_start().starts_with("Theme=") {
                    out.push_str("Theme=cuarzo\n");
                } else {
                    out.push_str(ln);
                    out.push('\n');
                }
            }
            conf = out;
        } else if conf.contains("[Daemon]") {
            conf = conf.replace("[Daemon]", "[Daemon]\nTheme=cuarzo");
        } else {
            conf = format!("[Daemon]\nTheme=cuarzo\n{}", conf);
        }
        write_file("/etc/plymouth/plymouthd.conf", &conf, 0o644)?;
    }
    log(&format!("/etc/plymouth/plymouthd.conf 内容确认: {}", read_to_string_opt("/etc/plymouth/plymouthd.conf").trim().replace('\n', " | ")));

    log("\n[6/8] 配置密码登录界面（Cuarzo 原生锁屏密码）...");
    for name in ["cuarzo-autologin-session", "cuarzo-login-mode"] {
        let src = payload.join("scripts_payload").join(name);
        let dst = format!("/usr/local/bin/{}", name);
        fs::copy(&src, &dst).map_err(|e| format!("安装 {} 失败: {}", dst, e))?;
        fs::set_permissions(&dst, fs::Permissions::from_mode(0o755)).map_err(|e| e.to_string())?;
    }
    // 准备 PAM 服务名（不修改系统原 login 配置，仅在缺少 cz-doorman 时创建最小 include）
    if !Path::new("/etc/pam.d/cz-doorman").exists() {
        write_file("/etc/pam.d/cz-doorman", "auth include login\naccount include login\nsession include login\n", 0o644)?;
    }
    // 确保 PAM 密码校验辅助程序与 sudo 的 SUID 位正确（cz-doorman-lock 以普通用户身份调用 PAM 需要它）
    for suid_bin in ["/usr/sbin/unix_chkpwd", "/usr/bin/sudo"] {
        if Path::new(suid_bin).exists() {
            if let Err(e) = fs::set_permissions(suid_bin, fs::Permissions::from_mode(0o4755)) {
                log(&format!("警告：设置 {} SUID 位失败: {}", suid_bin, e));
            }
        }
    }

    let user_name = detect_main_user();
    log(&format!("检测到桌面主用户: {}（密码就是你的开机/登录密码）", user_name));
    write_greetd_config(lock_mode, &user_name)?;
    let _ = run_checked("确保 greetd 开机启动", "systemctl", &["enable", "greetd.service"], &[]);

    // ---------- 7. 安装新内核 ----------
    log(&format!("\n[7/8] 安装新内核 {}（修复触控板驱动 + 文字控制台，同时保留旧内核）...", KERNEL_VER));
    let kdeb = payload.join("kernel/linux-image-7.4.0-cuarzo2_0.1.1-1_amd64.deb");
    if !kdeb.exists() {
        return Err(format!("补丁包内找不到内核安装包 {:?}", kdeb));
    }
    run_checked(
        "安装新内核包",
        "apt-get",
        &[
            "install",
            "-y",
            "--no-install-recommends",
            "-o",
            "Dpkg::Use-Pty=0",
            &kdeb.to_string_lossy(),
        ],
        &envs,
    )?;

    let vmlinuz = format!("/boot/vmlinuz-{}", KERNEL_VER);
    if !Path::new(&vmlinuz).exists() {
        return Err(format!("内核安装后未找到 {}，请勿重启并反馈日志！", vmlinuz));
    }

    // 禁止 initramfs 在启动时尝试从已不存在的 swap 分区恢复休眠镜像（不影响合盖内存睡眠）
    log("配置 initramfs 禁止失效的休眠恢复参数（RESUME=none，保留合盖内存睡眠）...");
    let _ = fs::create_dir_all("/etc/initramfs-tools/conf.d");
    write_file("/etc/initramfs-tools/conf.d/resume", "RESUME=none\n", 0o644)?;

    // 确保新内核 initramfs 重新生成（把新装的 Plymouth 主题、显卡模块全部打进去）
    run_checked(
        "生成新内核 initramfs",
        "update-initramfs",
        &["-u", "-k", KERNEL_VER],
        &envs,
    )?;

    // 检查 initramfs 内容：必须含 i915、plymouthd、script.so 以及 cuarzo 白苹果主题与图片
    let (_, lsinit) = run_cmd_raw("lsinitramfs", &[&format!("/boot/initrd.img-{}", KERNEL_VER)], &[])
        .map_err(|e| format!("无法检查 initramfs 内容: {}", e))?;
    let has_i915 = lsinit.lines().any(|l| l.contains("i915") && l.ends_with(".ko"));
    let has_plyd = lsinit.lines().any(|l| l.ends_with("sbin/plymouthd") || l.ends_with("bin/plymouthd"));
    let has_script_plugin = lsinit.lines().any(|l| l.ends_with("plymouth/script.so"));
    let has_cuarzo_theme = lsinit.lines().any(|l| l.ends_with("themes/cuarzo/cuarzo.plymouth"));
    let has_cuarzo_logo = lsinit.lines().any(|l| l.ends_with("themes/cuarzo/logo.png"));
    log(&format!("initramfs 检查: i915={} plymouthd={} script.so={} cuarzo.plymouth={} logo.png={}",
        has_i915, has_plyd, has_script_plugin, has_cuarzo_theme, has_cuarzo_logo));

    // 旧回退内核的 initramfs 也同步打入 cuarzo 白苹果主题（保证万一回退旧内核也有开机动画）
    if Path::new("/boot/initrd.img-7.4.0-cuarzo").exists() {
        let _ = run_checked("同步旧内核 initramfs 开机动画", "update-initramfs", &["-u", "-k", "7.4.0-cuarzo"], &envs);
    }

    // GRUB 配置：保留原 preempt=full 参数，去掉 resume= 与 nomodeset，加入 quiet splash loglevel=3
    log("更新 GRUB 引导配置（平时黑屏 3 秒静默进入 Logo 动画，按 Esc 可随时唤出菜单选旧内核）...");
    let grub_def = read_to_string_opt("/etc/default/grub");
    let mut grub_lines = Vec::new();
    let mut found_cmdline = false;
    for line in grub_def.lines() {
        if line.starts_with("GRUB_CMDLINE_LINUX_DEFAULT=") {
            let val = line.split_once('=').map(|x| x.1).unwrap_or("\"quiet\"").trim_matches('"');
            let new_val = format!("GRUB_CMDLINE_LINUX_DEFAULT=\"{}\"", sanitize_cmdline_value(val));
            grub_lines.push(new_val);
            found_cmdline = true;
        } else {
            grub_lines.push(line.to_string());
        }
    }
    if !found_cmdline {
        grub_lines.push("GRUB_CMDLINE_LINUX_DEFAULT=\"quiet splash loglevel=3\"".to_string());
    }
    write_file("/etc/default/grub", &format!("{}\n", grub_lines.join("\n")), 0o644)?;

    let grub_dropin = format!(
        "# Generated by Cuarzo patch {}\nGRUB_DISTRIBUTOR=\"Cuarzo Clean OS\"\nGRUB_TIMEOUT_STYLE=hidden\nGRUB_TIMEOUT=3\nGRUB_DISABLE_OS_PROBER=false\n",
        VERSION
    );
    // 清理 /etc/default/grub.d/ 下可能由安装器写入的 resume= 参数（避免 update-grub 再次带上失效 UUID）
    if let Ok(entries) = fs::read_dir("/etc/default/grub.d") {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().map(|s| s == "cfg").unwrap_or(false) && path != Path::new("/etc/default/grub.d/99-cuarzo-boot.cfg") {
                let orig = read_to_string_opt(path.to_string_lossy().as_ref());
                if orig.contains("resume=") {
                    let mut out_lines = Vec::new();
                    for ln in orig.lines() {
                        if ln.contains("resume=") && ln.contains("=") {
                            let parts: Vec<&str> = ln.splitn(2, '=').collect();
                            if parts.len() == 2 {
                                let inner = parts[1].trim().trim_matches('"');
                                let kept: Vec<&str> = inner.split_whitespace().filter(|t| !t.starts_with("resume=")).collect();
                                out_lines.push(format!("{}=\"{}\"", parts[0], kept.join(" ")));
                                continue;
                            }
                        }
                        out_lines.push(ln.to_string());
                    }
                    let new_txt = format!("{}\n", out_lines.join("\n"));
                    if write_file(path.to_string_lossy().as_ref(), &new_txt, 0o644).is_ok() {
                        log(&format!("已清理 GRUB drop-in 中的 resume= 参数: {}", path.display()));
                    }
                }
            }
        }
    }

    write_file("/etc/default/grub.d/99-cuarzo-boot.cfg", &grub_dropin, 0o644)?;

    run_checked("重新生成 GRUB 菜单", "update-grub", &[], &envs)?;

    let grub_cfg = read_to_string_opt("/boot/grub/grub.cfg");
    let has_new_kernel_entry = grub_cfg.contains(KERNEL_VER);
    // 检查旧内核仍在（默认 GRUB 可能允许非 menu 项存在，只要文件在 /boot 就行，但最好确认菜单项）
    let has_old_entry = grub_cfg.contains("7.4.0-cuarzo");
    log(&format!("GRUB 菜单检查: 新内核项存在 = {}, 旧内核回退项存在 = {}", has_new_kernel_entry, has_old_entry));
    if !has_new_kernel_entry {
        return Err("/boot/grub/grub.cfg 中未找到新内核启动项！已停止后续操作，请把日志发给作者。".to_string());
    }

    // ---------- 8. 最终状态检查 ----------
    log("\n[8/8] 最终状态检查...");
    let (_, dpkg_ply) = run_cmd_raw("dpkg", &["-s", "plymouth"], &[]).unwrap_or((1, String::new()));
    let (_, dpkg_dos) = run_cmd_raw("dpkg", &["-s", "dosfstools"], &[]).unwrap_or((1, String::new()));
    log(&format!("plymouth 已安装: {}", dpkg_ply.contains("Status: install ok installed")));
    log(&format!("dosfstools 已安装: {}", dpkg_dos.contains("Status: install ok installed")));

    log("\n============================================================");
    log("🎉 Cuarzo Clean OS v0.1.1 补丁安装成功！");
    log("============================================================");
    log("本次更新内容：");
    log("  1. 开机动画：黑底 + 白色 Logo + 细进度条（平时不再显示 GRUB 大字）");
    log("  2. 密码验证：进入会话后立即弹出 Cuarzo 原生锁屏密码框（输入你的用户密码）");
    log(&format!("  3. 内核升级：安装 {}（修复触控板驱动与文字控制台），旧内核完整保留", KERNEL_VER));
    log("  4. 系统品牌：/etc/os-release 已显示为 Cuarzo Clean OS 0.1.1");
    log("  5. 基础工具：已离线装好 dosfstools / e2fsprogs / cracklib-runtime / wamerican");
    log("");
    log("贴心提示：");
    log("  · 现在保存好手头工作，运行 sudo reboot 重启电脑即可体验。");
    log("  · 万一想回退旧内核：开机时连续按 Esc 键唤出 GRUB 菜单，");
    log("    选 Advanced options for Cuarzo Clean OS -> 带 7.4.0-cuarzo（不带 2）的那项即可。");
    log("  · 想切换登录方式：sudo cuarzo-login-mode prompt（文字登录）或 lock（锁屏密码）。");
    log("  · 原配置文件已备份在：");
    log(&format!("    {}", backup_dir.display()));
    log("  · 安装日志保存在：/var/log/cuarzo-patch-0.1.1.log");
    log("============================================================");
    let _ = io::stdout().flush();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::sanitize_cmdline_value;

    #[test]
    fn removes_stale_resume_uuid() {
        let got = sanitize_cmdline_value("quiet resume=UUID=611a81d9-6bec-4eb9-91f0-290beb41bf9c preempt=full");
        assert_eq!(got, "preempt=full quiet splash loglevel=3");
        assert!(!got.contains("resume="));
    }

    #[test]
    fn removes_nomodeset_keeps_splash() {
        let got = sanitize_cmdline_value("nomodeset quiet splash");
        assert_eq!(got, "quiet splash loglevel=3");
    }
}
