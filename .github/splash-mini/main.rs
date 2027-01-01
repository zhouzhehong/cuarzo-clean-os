/*
 * cuarzo-plymouthd — 基于 Plymouth (24.004.60, GPL-2.0+) 设计的深度重写版开机动画守护进程。
 *
 * 忠实保留的设计契约（对应原作者源码位置）：
 *  - 命令行参数与守护进程语义：src/main.c (`--mode`, `--pid-file`, `--attach-to-session`,
 *    `--no-daemon`, `--debug`, `--debug-file`, `--tty`, `--kernel-command-line`, `--no-boot-log`,
 *    `--ignore-serial-consoles`, `--graphical-boot`, `--help`, `--verbose`)。
 *  - 守护进程 fork/管道同步模型：src/libply/ply-utils.c `ply_create_daemon` / `ply_detach_daemon`
 *    （父进程等待子进程初始化完成后以对应退出码退出，适配 `Type=forking` 的 systemd unit）。
 *  - Unix socket 通信协议与回复规则：src/ply-boot-protocol.h、src/ply-boot-server.c、
 *    src/client/ply-boot-client.c（trimmed abstract socket `/org/freedesktop/plymouthd`，
 *    请求包 2 字节头 `[cmd, '\0']` 或 `[cmd, '\002', arg_len]` + 参数；响应 ACK=`\x06`,
 *    NAK=`\x15`, NO_ANSWER=`\x05`；`Q` 退出完成后回 ACK 并关闭连接退出，`--wait` 依赖 EOF 断开）。
 *  - 配置文件与主题脚本：读取 `/etc/plymouth/plymouthd.conf` `[Daemon]` 段的 `Theme=`，
 *    解析 `<theme>.plymouth` 的 `[script]` `ImageDir`/`ScriptFile`，并按 `cuarzo.script`
 *    的绘制语义（背景色、`logo` 居中与垂直偏移、`track`/`fill` 进度条位置及 `fill.Scale` 宽度）渲染。
 *  - 渲染器与 VT 模式：对应 `src/plugins/renderers/drm` 与 `frame-buffer`（KMS dumb buffer 优先，
 *    fb0 兜底；显示期间设置 `KD_GRAPHICS` 屏蔽控制台文字，退出/停用时释放 DRM master 交还系统）。
 *
 * 底层 ioctl/mmap/socket 系统调用由少量 C 胶水代码 (`shim.c`) 调用内核官方头文件完成，
 * 本文件负责全部控制逻辑、协议解析与像素合成，利用 Rust 内存安全保障边界安全。
 */

use std::collections::HashMap;
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::io::FromRawFd;
use std::path::{Path, PathBuf};
use std::process;
use std::ptr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

// ==================== FFI ====================
extern "C" {
    // process & signal (POSIX, present in musl)
    fn fork() -> i32;
    fn pipe(fds: *mut i32) -> i32;
    fn setsid() -> i32;
    fn getpid() -> i32;
    fn geteuid() -> u32;
    fn chdir(path: *const i8) -> i32;
    fn signal(signum: i32, handler: usize) -> usize;

    // shim.c
    fn cs_last_error() -> *const i8;
    fn cs_drm_open_card(path: *const i8) -> *mut std::ffi::c_void;
    fn cs_drm_dims(ctx: *mut std::ffi::c_void, w: *mut u32, h: *mut u32) -> i32;
    fn cs_drm_back_buffer(ctx: *mut std::ffi::c_void, pitch: *mut u32, size: *mut u64) -> *mut u8;
    fn cs_drm_flip(ctx: *mut std::ffi::c_void) -> i32;
    fn cs_drm_destroy(ctx: *mut std::ffi::c_void, black_screen: i32);

    fn cs_fb_open() -> *mut std::ffi::c_void;
    fn cs_fb_dims(ctx: *mut std::ffi::c_void, w: *mut u32, h: *mut u32) -> i32;
    fn cs_fb_blit_bgra32(ctx: *mut std::ffi::c_void, src: *const u32) -> i32;
    fn cs_fb_destroy(ctx: *mut std::ffi::c_void, black_screen: i32);

    fn cs_vt_open_set(graphics: i32) -> i32;
    fn cs_vt_restore_close(fd: i32);

    fn cs_ply_socket_listen() -> i32;
    fn cs_ply_socket_accept(lfd: i32) -> i32;
    fn cs_ply_peer_uid(fd: i32) -> i64;
    fn cs_ply_read(fd: i32, buf: *mut u8, max_len: i32) -> i32;
    fn cs_ply_write_all(fd: i32, buf: *const u8, len: i32) -> i32;
    fn cs_ply_close(fd: i32);
    fn cs_poll_fds(listen_fd: i32, client_fds: *const i32, nclients: i32, timeout_ms: i32, ready_flags: *mut u8) -> i32;
}

const SIGINT: i32 = 2;
const SIGPIPE: i32 = 13;
const SIGTERM: i32 = 15;
const SIG_IGN: usize = 1;

static TERMINATE_REQUESTED: AtomicBool = AtomicBool::new(false);

extern "C" fn on_term_signal(_sig: i32) {
    TERMINATE_REQUESTED.store(true, Ordering::SeqCst);
}

fn last_c_err() -> String {
    unsafe {
        let p = cs_last_error();
        if p.is_null() { return "unknown".to_string(); }
        std::ffi::CStr::from_ptr(p).to_string_lossy().into_owned()
    }
}

// Protocol constants (src/ply-boot-protocol.h)
const RESP_ACK: u8 = 0x06;
const RESP_NAK: u8 = 0x15;
const RESP_NO_ANSWER: u8 = 0x05;

fn send_resp(fd: i32, b: u8) {
    unsafe { cs_ply_write_all(fd, &b as *const u8, 1); }
}

fn log_info(opts: &DaemonOpts, msg: &str) {
    let line = format!("[cuarzo-plymouthd] {}\n", msg);
    let _ = std::io::stderr().write_all(line.as_bytes());
    if opts.debug || opts.debug_file.is_some() {
        let path = opts.debug_file.clone().unwrap_or_else(|| {
            if opts.mode == "shutdown" || opts.mode == "reboot" {
                "/var/log/plymouth-shutdown-debug.log".to_string()
            } else {
                "/var/log/plymouth-debug.log".to_string()
            }
        });
        if let Some(parent) = Path::new(&path).parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
            let _ = f.write_all(line.as_bytes());
        }
    }
}

// ==================== Command line options (src/main.c:2350-2390) ====================
#[derive(Default, Clone)]
struct DaemonOpts {
    help: bool,
    attach_to_session: bool,
    no_daemon: bool,
    debug: bool,
    verbose: bool,
    debug_file: Option<String>,
    mode: String, // "boot" (default), "shutdown", "reboot", "updates"
    pid_file: String, // default /run/plymouth/pid
    kernel_command_line: Option<String>,
    tty: Option<String>,
    no_boot_log: bool,
    ignore_serial_consoles: bool,
    graphical_boot: bool,
}

impl DaemonOpts {
    fn parse() -> Result<Self, String> {
        let mut o = Self {
            mode: "boot".to_string(),
            pid_file: "/run/plymouth/pid".to_string(),
            ..Default::default()
        };
        let args: Vec<String> = env::args().skip(1).collect();
        let mut i = 0;
        while i < args.len() {
            let a = &args[i];
            if a == "--" {
                break;
            }
            if !a.starts_with('-') {
                i += 1;
                continue;
            }
            let trimmed = a.trim_start_matches('-');
            let (key, inline_val) = match trimmed.split_once('=') {
                Some((k, v)) => (k, Some(v.to_string())),
                None => (trimmed, None),
            };
            let mut take_val = |name: &str| -> Result<String, String> {
                if let Some(v) = inline_val.clone() {
                    Ok(v)
                } else if i + 1 < args.len() {
                    i += 1;
                    Ok(args[i].clone())
                } else {
                    Err(format!("option --{} requires a value", name))
                }
            };
            match key {
                "help" | "h" => o.help = true,
                "attach-to-session" => o.attach_to_session = true,
                "no-daemon" => o.no_daemon = true,
                "debug" => o.debug = true,
                "verbose" => {
                    o.verbose = true;
                    o.debug = true;
                }
                "debug-file" => o.debug_file = Some(take_val("debug-file")?),
                "mode" => o.mode = take_val("mode")?,
                "pid-file" => o.pid_file = take_val("pid-file")?,
                "kernel-command-line" => o.kernel_command_line = Some(take_val("kernel-command-line")?),
                "tty" => o.tty = Some(take_val("tty")?),
                "no-boot-log" => o.no_boot_log = true,
                "ignore-serial-consoles" => o.ignore_serial_consoles = true,
                "graphical-boot" => o.graphical_boot = true,
                _ => return Err(format!("unknown option '{}'", a)),
            }
            i += 1;
        }
        Ok(o)
    }

    fn print_help() {
        println!(
            "Usage: plymouthd [OPTIONS]\n\
             Start the Plymouth boot splash daemon (Cuarzo Rust reimplementation).\n\n\
             Options:\n\
               --help                        Show this help message and exit\n\
               --attach-to-session           Redirect console messages from screen to log\n\
               --no-daemon                   Do not daemonize\n\
               --debug                       Output debugging information\n\
               --debug-file=FILE             File to output debugging information to\n\
               --mode=MODE                   Mode is one of: boot, shutdown, reboot, updates\n\
               --pid-file=FILE               Write the pid of the daemon to a file\n\
               --kernel-command-line=CMDLINE  Fake kernel command line to use\n\
               --tty=TTY                     TTY to use instead of default\n\
               --no-boot-log                 Do not write boot log file\n\
               --ignore-serial-consoles      Ignore serial consoles\n\
               --graphical-boot              Use graphical splashes even if the kernel console is not a VT\n\
               --verbose                     Enable verbose tracing (alias for debug logging)\n"
        );
    }
}

// ==================== Theme & script model ====================
#[derive(Clone, Copy)]
struct Rgb {
    r: f32,
    g: f32,
    b: f32,
}

struct ImageRgba {
    w: usize,
    h: usize,
    // RGBA pixels
    px: Vec<u8>,
}

impl ImageRgba {
    fn load_from_rgba_file(path: &Path) -> Option<Self> {
        let data = fs::read(path).ok()?;
        if data.len() < 8 {
            return None;
        }
        let w = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
        let h = u32::from_le_bytes([data[4], data[5], data[6], data[7]]) as usize;
        if w == 0 || h == 0 || data.len() < 8 + w * h * 4 {
            return None;
        }
        Some(Self {
            w,
            h,
            px: data[8..8 + w * h * 4].to_vec(),
        })
    }

    fn sample(&self, fx: f32, fy: f32) -> (f32, f32, f32, f32) {
        let fx = fx.clamp(0.0, (self.w.saturating_sub(1)) as f32);
        let fy = fy.clamp(0.0, (self.h.saturating_sub(1)) as f32);
        let x0 = fx.floor() as usize;
        let y0 = fy.floor() as usize;
        let x1 = (x0 + 1).min(self.w - 1);
        let y1 = (y0 + 1).min(self.h - 1);
        let tx = fx - x0 as f32;
        let ty = fy - y0 as f32;

        let idx = |x: usize, y: usize| -> usize { (y * self.w + x) * 4 };
        let p00 = idx(x0, y0);
        let p10 = idx(x1, y0);
        let p01 = idx(x0, y1);
        let p11 = idx(x1, y1);

        let interp = |off: usize| -> f32 {
            let a00 = self.px[p00 + off] as f32;
            let a10 = self.px[p10 + off] as f32;
            let a01 = self.px[p01 + off] as f32;
            let a11 = self.px[p11 + off] as f32;
            let top = a00 * (1.0 - tx) + a10 * tx;
            let bot = a01 * (1.0 - tx) + a11 * tx;
            top * (1.0 - ty) + bot * ty
        };
        (interp(0), interp(1), interp(2), interp(3))
    }
}

struct ThemeSpec {
    bg_top: Rgb,
    bg_bottom: Rgb,
    logo: ImageRgba,
    logo_offset_y: f32,
    track: Option<ImageRgba>,
    fill: Option<ImageRgba>,
    bar_offset_y: f32,
    bar_min_fill_w: i32,
    splash_delay: f64,
}

// Minimal INI reader compatible with ply_key_file behaviour (last assignment wins, '#' or ';' comments)
fn read_ini(path: &Path) -> HashMap<String, HashMap<String, String>> {
    let mut map: HashMap<String, HashMap<String, String>> = HashMap::new();
    let txt = match fs::read_to_string(path) {
        Ok(t) => t,
        Err(_) => return map,
    };
    let mut section = String::new();
    for raw in txt.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') || line.starts_with(';') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            section = line[1..line.len() - 1].trim().to_string();
            map.entry(section.clone()).or_default();
        } else if let Some((k, v)) = line.split_once('=') {
            map.entry(section.clone())
                .or_default()
                .insert(k.trim().to_string(), v.trim().to_string());
        }
    }
    map
}

fn extract_quoted_images(script: &str) -> HashMap<String, String> {
    // Extract assignments like `logo = Image("logo.png");`
    let mut out = HashMap::new();
    for stmt in script.split(';') {
        let stmt = stmt.trim();
        if !stmt.contains("Image(") || !stmt.contains('=') {
            continue;
        }
        if let Some((lhs, rhs)) = stmt.split_once('=') {
            let var = lhs.trim().rsplit(|c: char| !c.is_alphanumeric() && c != '_').next().unwrap_or("").trim();
            if let Some(q1) = rhs.find('"') {
                if let Some(q2) = rhs[q1 + 1..].find('"') {
                    let file = &rhs[q1 + 1..q1 + 1 + q2];
                    if !var.is_empty() {
                        out.insert(var.to_string(), file.to_string());
                    }
                }
            }
        }
    }
    out
}

fn extract_color_call(script: &str, func_name: &str) -> Option<Rgb> {
    let idx = script.find(func_name)?;
    let after = &script[idx + func_name.len()..];
    let open = after.find('(')?;
    let close = after[open + 1..].find(')')?;
    let inside = &after[open + 1..open + 1 + close];
    let nums: Vec<f32> = inside.split(',').filter_map(|s| s.trim().parse::<f32>().ok()).collect();
    if nums.len() >= 3 {
        Some(Rgb { r: nums[0].clamp(0.0, 1.0), g: nums[1].clamp(0.0, 1.0), b: nums[2].clamp(0.0, 1.0) })
    } else {
        None
    }
}

fn extract_position_const_offset(script: &str, sprite_var: &str, axis_kw: &str) -> Option<f32> {
    // Find `<sprite_var>.SetPosition( ... )` line, inspect the given coordinate expression (`cy...` or `cx...`)
    let needle = format!("{}.SetPosition(", sprite_var);
    let idx = script.find(&needle)?;
    let rest = &script[idx + needle.len()..];
    let close = rest.find(')')?;
    let args: Vec<&str> = rest[..close].split(',').collect();
    if args.len() < 2 {
        return None;
    }
    let expr = if axis_kw == "y" { args[1] } else { args[0] }.trim();
    // Parse trailing `+ <num>` or `- <num>` constant after GetHeight()/GetWidth()/2 term
    let tokens: Vec<&str> = expr.split_whitespace().collect();
    let mut i = tokens.len();
    while i > 0 {
        if i >= 2 {
            let prev = tokens[i - 2];
            let cur = tokens[i - 1];
            if (prev == "+" || prev == "-") && cur.parse::<f32>().is_ok() {
                let n: f32 = cur.parse().unwrap_or(0.0);
                return Some(if prev == "-" { -n } else { n });
            }
        }
        i -= 1;
    }
    None
}

fn extract_bar_min_width(script: &str) -> Option<i32> {
    // Match `if (w < 3) w = 3;`
    for part in script.split("w <") {
        let tail = part.trim_start();
        let num_str: String = tail.chars().take_while(|c| c.is_ascii_digit()).collect();
        if !num_str.is_empty() {
            if let Ok(v) = num_str.parse::<i32>() {
                return Some(v);
            }
        }
    }
    None
}

fn load_builtin_logo() -> ImageRgba {
    // Embedded mintosh apple alpha as fallback if file missing
    const ALPHA: &[u8] = include_bytes!("logo_alpha.bin");
    let n = 256usize;
    let mut px = vec![0u8; n * n * 4];
    for i in 0..n * n {
        px[i * 4] = 255;
        px[i * 4 + 1] = 255;
        px[i * 4 + 2] = 255;
        px[i * 4 + 3] = ALPHA[i];
    }
    ImageRgba { w: n, h: n, px }
}

fn load_theme(opts: &DaemonOpts) -> ThemeSpec {
    let conf = read_ini(Path::new("/etc/plymouth/plymouthd.conf"));
    let theme_name = conf
        .get("Daemon")
        .and_then(|d| d.get("Theme").cloned())
        .unwrap_or_else(|| "cuarzo".to_string());

    let mut splash_delay = 0.0f64;
    if let Some(d) = conf.get("Daemon") {
        if let Some(sd) = d.get("ShowDelay") {
            if let Ok(v) = sd.parse::<f64>() {
                splash_delay = v.max(0.0);
            }
        }
    }

    let base_dir = PathBuf::from("/usr/share/plymouth/themes").join(&theme_name);
    let plymouth_file = base_dir.join(format!("{}.plymouth", theme_name));
    let pconf = read_ini(&plymouth_file);

    let mut image_dir = base_dir.clone();
    let mut script_file = base_dir.join("cuarzo.script");

    if let Some(sec) = pconf.get("script") {
        if let Some(id) = sec.get("ImageDir") {
            image_dir = PathBuf::from(id);
        }
        if let Some(sf) = sec.get("ScriptFile") {
            let p = PathBuf::from(sf);
            script_file = if p.is_absolute() { p } else { image_dir.join(p) };
        }
    }

    let script_txt = fs::read_to_string(&script_file).unwrap_or_default();
    let bg_top = extract_color_call(&script_txt, "Window.SetBackgroundTopColor")
        .unwrap_or(Rgb { r: 0.0, g: 0.0, b: 0.0 });
    let bg_bottom = extract_color_call(&script_txt, "Window.SetBackgroundBottomColor").unwrap_or(bg_top);

    let images = extract_quoted_images(&script_txt);

    let load_var_img = |var: &str, default_file: &str| -> Option<ImageRgba> {
        let fname = images.get(var).map(|s| s.as_str()).unwrap_or(default_file);
        let rgba_name = format!("{}.rgba", fname.trim_end_matches(".png"));
        ImageRgba::load_from_rgba_file(&image_dir.join(&rgba_name)).or_else(|| {
            ImageRgba::load_from_rgba_file(&PathBuf::from("/usr/share/plymouth/themes/cuarzo").join(&rgba_name))
        })
    };

    let logo = load_var_img("logo", "logo.png").unwrap_or_else(load_builtin_logo);
    let track = load_var_img("track", "track.png");
    let fill = load_var_img("fill", "fill.png");

    let logo_offset_y = extract_position_const_offset(&script_txt, "logo_s", "y").unwrap_or(-40.0);
    let bar_offset_y = extract_position_const_offset(&script_txt, "track_s", "y").unwrap_or(20.0);
    let bar_min_fill_w = extract_bar_min_width(&script_txt).unwrap_or(3);

    log_info(
        opts,
        &format!(
            "theme '{}' loaded from {} (bg=({:.2},{:.2},{:.2}) logo={}x{} logo_dy={} bar_dy={} min_w={})",
            theme_name,
            script_file.display(),
            bg_top.r,
            bg_top.g,
            bg_top.b,
            logo.w,
            logo.h,
            logo_offset_y,
            bar_offset_y,
            bar_min_fill_w
        ),
    );

    ThemeSpec {
        bg_top,
        bg_bottom,
        logo,
        logo_offset_y,
        track,
        fill,
        bar_offset_y,
        bar_min_fill_w,
        splash_delay,
    }
}

// ==================== Framebuffer composition ====================
fn blend_px(dst: &mut u32, r: f32, g: f32, b: f32, a: f32) {
    let a = a.clamp(0.0, 1.0);
    if a <= 0.0005 {
        return;
    }
    let d = *dst;
    let db = (d & 0xff) as f32;
    let dg = ((d >> 8) & 0xff) as f32;
    let dr = ((d >> 16) & 0xff) as f32;
    let nr = (r * a + dr * (1.0 - a)).round().clamp(0.0, 255.0) as u32;
    let ng = (g * a + dg * (1.0 - a)).round().clamp(0.0, 255.0) as u32;
    let nb = (b * a + db * (1.0 - a)).round().clamp(0.0, 255.0) as u32;
    *dst = 0xff000000 | (nr << 16) | (ng << 8) | nb;
}

fn draw_image(canvas: &mut [u32], cw: usize, ch: usize, img: &ImageRgba, x: f32, y: f32, scale_w: Option<f32>) {
    let target_w = scale_w.unwrap_or(img.w as f32).max(1.0);
    let target_h = img.h as f32;
    let x0 = x.floor() as i32 - 1;
    let y0 = y.floor() as i32 - 1;
    let x1 = (x + target_w).ceil() as i32 + 1;
    let y1 = (y + target_h).ceil() as i32 + 1;

    for py in y0..=y1 {
        if py < 0 || py >= ch as i32 {
            continue;
        }
        let fy = ((py as f32 + 0.5 - y) / target_h) * img.h as f32 - 0.5;
        if fy < -0.5 || fy >= img.h as f32 {
            continue;
        }
        for px in x0..=x1 {
            if px < 0 || px >= cw as i32 {
                continue;
            }
            let fx = ((px as f32 + 0.5 - x) / target_w) * img.w as f32 - 0.5;
            if fx < -0.5 || fx >= img.w as f32 {
                continue;
            }
            let (r, g, b, a) = img.sample(fx, fy);
            if a > 0.5 {
                blend_px(&mut canvas[py as usize * cw + px as usize], r, g, b, a / 255.0);
            }
        }
    }
}

fn render_base(theme: &ThemeSpec, buf: &mut [u32], w: usize, h: usize) {
    // Background vertical gradient (cuarzo default: pure black 0,0,0 -> 0,0,0)
    for y in 0..h {
        let t = if h > 1 { y as f32 / (h - 1) as f32 } else { 0.0 };
        let r = (theme.bg_top.r * (1.0 - t) + theme.bg_bottom.r * t) * 255.0;
        let g = (theme.bg_top.g * (1.0 - t) + theme.bg_bottom.g * t) * 255.0;
        let b = (theme.bg_top.b * (1.0 - t) + theme.bg_bottom.b * t) * 255.0;
        let px = 0xff000000 | ((r.round() as u32) << 16) | ((g.round() as u32) << 8) | (b.round() as u32);
        let start = y * w;
        buf[start..start + w].fill(px);
    }

    let cx = w as f32 / 2.0;
    let cy = h as f32 / 2.0;

    // Logo position per cuarzo.script: `logo_s.SetPosition(cx - logo.GetWidth()/2, cy - logo.GetHeight()/2 - 40, 1)`
    let lx = cx - theme.logo.w as f32 / 2.0;
    let ly = cy - theme.logo.h as f32 / 2.0 + theme.logo_offset_y;
    draw_image(buf, w, h, &theme.logo, lx, ly, None);

    // Progress track per cuarzo.script: `bx = cx - track.GetWidth()/2; by = cy + logo.GetHeight()/2 + 20;`
    if let Some(track) = &theme.track {
        let bx = cx - track.w as f32 / 2.0;
        let by = cy + theme.logo.h as f32 / 2.0 + theme.bar_offset_y;
        draw_image(buf, w, h, track, bx, by, None);
    }
}

fn render_fill_only(theme: &ThemeSpec, buf: &mut [u32], w: usize, h: usize, progress: f32) {
    if let Some(track) = &theme.track {
        let cx = w as f32 / 2.0;
        let cy = h as f32 / 2.0;
        let bx = cx - track.w as f32 / 2.0;
        let by = cy + theme.logo.h as f32 / 2.0 + theme.bar_offset_y;
        // Redraw track area first so fill can grow/shrink cleanly without artifacts
        draw_image(buf, w, h, track, bx, by, None);
        if let Some(fill) = &theme.fill {
            let fill_full_w = fill.w as f32;
            let mut fw = (fill_full_w * progress.clamp(0.0, 1.0)) as i32;
            if fw < theme.bar_min_fill_w {
                fw = theme.bar_min_fill_w;
            }
            draw_image(buf, w, h, fill, bx, by, Some(fw as f32));
        }
    }
}

// ==================== Display backend (DRM KMS primary, fb0 fallback) ====================
enum ActiveDisplay {
    Drm {
        ctx: *mut std::ffi::c_void,
        w: usize,
        h: usize,
        scratch: Vec<u32>,
    },
    Fb {
        ctx: *mut std::ffi::c_void,
        w: usize,
        h: usize,
        scratch: Vec<u32>,
    },
}

struct DisplayManager {
    active: Option<ActiveDisplay>,
    tty_fd: i32,
    last_probe_fail: Option<Instant>,
    last_drm_probe: Option<Instant>,
    last_drm_err: String,
    needs_redraw: bool,
}

impl DisplayManager {
    fn new() -> Self {
        Self {
            active: None,
            tty_fd: -1,
            last_probe_fail: None,
            last_drm_probe: None,
            last_drm_err: String::new(),
            needs_redraw: true,
        }
    }

    fn is_active(&self) -> bool {
        self.active.is_some()
    }

    fn is_drm(&self) -> bool {
        matches!(self.active, Some(ActiveDisplay::Drm { .. }))
    }

    fn try_drm(&mut self, opts: &DaemonOpts) -> bool {
        self.last_drm_probe = Some(Instant::now());
        // DRM cards first (mirrors renderers/drm plugin priority over frame-buffer)
        for n in 0..4 {
            let path_str = format!("/dev/dri/card{}", n);
            let cpath = match std::ffi::CString::new(path_str.clone()) {
                Ok(c) => c,
                Err(_) => continue,
            };
            if !Path::new(&path_str).exists() {
                continue;
            }
            let ctx = unsafe { cs_drm_open_card(cpath.as_ptr()) };
            if !ctx.is_null() {
                let mut w = 0u32;
                let mut h = 0u32;
                unsafe { cs_drm_dims(ctx, &mut w, &mut h) };
                if w == 0 || h == 0 {
                    unsafe { cs_drm_destroy(ctx, 0) };
                    continue;
                }
                // Release old fb backend if any (without touching tty cleanup twice)
                if self.active.is_some() {
                    self.release(false);
                }
                self.tty_fd = unsafe { cs_vt_open_set(1) };
                self.active = Some(ActiveDisplay::Drm {
                    ctx,
                    w: w as usize,
                    h: h as usize,
                    scratch: vec![0u32; (w as usize) * (h as usize)],
                });
                self.needs_redraw = true;
                self.last_drm_err.clear();
                log_info(opts, &format!("renderer initialized: DRM KMS {} ({}x{})", path_str, w, h));
                return true;
            } else {
                let err = last_c_err();
                if err != self.last_drm_err {
                    self.last_drm_err = err.clone();
                    log_info(opts, &format!("DRM probe {} failed: {}", path_str, err));
                }
            }
        }
        false
    }

    fn try_fb(&mut self, opts: &DaemonOpts) -> bool {
        if self.last_probe_fail.map(|t| t.elapsed() < Duration::from_millis(1000)).unwrap_or(false) {
            return false;
        }
        let fb_ctx = unsafe { cs_fb_open() };
        if !fb_ctx.is_null() {
            let mut w = 0u32;
            let mut h = 0u32;
            unsafe { cs_fb_dims(fb_ctx, &mut w, &mut h) };
            if w > 0 && h > 0 {
                if self.active.is_some() {
                    self.release(false);
                }
                self.tty_fd = unsafe { cs_vt_open_set(1) };
                self.active = Some(ActiveDisplay::Fb {
                    ctx: fb_ctx,
                    w: w as usize,
                    h: h as usize,
                    scratch: vec![0u32; (w as usize) * (h as usize)],
                });
                self.needs_redraw = true;
                log_info(opts, &format!("renderer initialized: frame-buffer /dev/fb0 ({}x{}) (will keep retrying DRM)", w, h));
                return true;
            }
            unsafe { cs_fb_destroy(fb_ctx, 0) };
        }
        log_info(opts, &format!("fb0 also unavailable right now: {}", last_c_err()));
        self.last_probe_fail = Some(Instant::now());
        false
    }

    // Called every loop tick: acquires display, and upgrades from fb0 to DRM KMS once i915/drm is ready.
    fn maintain(&mut self, opts: &DaemonOpts) {
        if self.active.is_none() {
            if !self.try_drm(opts) {
                self.try_fb(opts);
            }
            return;
        }
        if !self.is_drm() {
            let due = self.last_drm_probe.map(|t| t.elapsed() >= Duration::from_millis(500)).unwrap_or(true);
            if due {
                self.try_drm(opts);
            }
        }
    }

    fn force_redraw(&mut self) {
        self.needs_redraw = true;
    }

    fn present(&mut self, theme: &ThemeSpec, progress: f32) -> bool {
        if !self.needs_redraw {
            return true;
        }
        if let Some(disp) = self.active.as_mut() {
            match disp {
                ActiveDisplay::Drm { ctx, w, h, scratch } => {
                    render_base(theme, scratch, *w, *h);
                    render_fill_only(theme, scratch, *w, *h, progress);
                    unsafe {
                        let mut pitch = 0u32;
                        let mut size = 0u64;
                        let dst = cs_drm_back_buffer(*ctx, &mut pitch, &mut size);
                        if dst.is_null() {
                            return false;
                        }
                        let row_u32 = (*w).min((pitch / 4) as usize);
                        let max_rows = (size as usize / pitch.max(1) as usize).min(*h);
                        for y in 0..max_rows {
                            ptr::copy_nonoverlapping(
                                scratch.as_ptr().add(y * (*w)),
                                dst.add(y * pitch as usize) as *mut u32,
                                row_u32,
                            );
                        }
                    }
                    if unsafe { cs_drm_flip(*ctx) } != 0 {
                        let _ = std::io::stderr().write_all(format!("[cuarzo-plymouthd] drm flip failed: {}\n", last_c_err()).as_bytes());
                        return false;
                    }
                    self.needs_redraw = false;
                    true
                }
                ActiveDisplay::Fb { ctx, w, h, scratch } => {
                    render_base(theme, scratch, *w, *h);
                    render_fill_only(theme, scratch, *w, *h, progress);
                    let ok = unsafe { cs_fb_blit_bgra32(*ctx, scratch.as_ptr()) == 0 };
                    if ok { self.needs_redraw = false; }
                    ok
                }
            }
        } else {
            false
        }
    }

    fn release(&mut self, clear_black: bool) {
        if let Some(disp) = self.active.take() {
            match disp {
                ActiveDisplay::Drm { ctx, .. } => unsafe { cs_drm_destroy(ctx, if clear_black { 1 } else { 0 }) },
                ActiveDisplay::Fb { ctx, .. } => unsafe { cs_fb_destroy(ctx, if clear_black { 1 } else { 0 }) },
            }
        }
        if self.tty_fd >= 0 {
            unsafe { cs_vt_restore_close(self.tty_fd) };
            self.tty_fd = -1;
        }
        self.needs_redraw = true;
    }
}

impl Drop for DisplayManager {
    fn drop(&mut self) {
        self.release(true);
    }
}

// ==================== Boot server socket protocol (src/ply-boot-server.c) ====================
struct ClientConn {
    fd: i32,
    rx: Vec<u8>,
    closed: bool,
}

fn parse_requests_from_buf(buf: &mut Vec<u8>) -> Vec<(u8, Vec<u8>)> {
    let mut out = Vec::new();
    loop {
        if buf.len() < 2 {
            break;
        }
        let cmd = buf[0];
        let flag = buf[1];
        let total_len = if flag == 2 {
            if buf.len() < 3 {
                break;
            }
            let arg_len = buf[2] as usize;
            3 + arg_len
        } else {
            2
        };
        if buf.len() < total_len {
            break;
        }
        let arg: Vec<u8> = if flag == 2 {
            buf[3..total_len].to_vec()
        } else {
            Vec::new()
        };
        out.push((cmd, arg));
        buf.drain(..total_len);
    }
    out
}

fn arg_to_string(arg: &[u8]) -> String {
    let end = arg.iter().position(|&b| b == 0).unwrap_or(arg.len());
    String::from_utf8_lossy(&arg[..end]).to_string()
}

// ==================== Daemonize (src/libply/ply-utils.c `ply_create_daemon`) ====================
fn daemonize_with_pipe() -> Option<i32> {
    // Parent exits inside this function; returns Some(write_fd) in child only.
    unsafe {
        let mut fds = [0i32; 2];
        if pipe(fds.as_mut_ptr()) != 0 {
            return None;
        }
        let pid = fork();
        if pid < 0 {
            cs_ply_close(fds[0]);
            cs_ply_close(fds[1]);
            return None;
        }
        if pid > 0 {
            cs_ply_close(fds[1]);
            let mut byte = 0u8;
            let mut f = File::from_raw_fd(fds[0]);
            let n = f.read(&mut [byte]).unwrap_or(0);
            if n == 1 {
                process::exit(byte as i32);
            } else {
                process::exit(1);
            }
        } else {
            cs_ply_close(fds[0]);
            setsid();
            Some(fds[1])
        }
    }
}

// ==================== Main ====================
fn write_pid_file(path: &str, opts: &DaemonOpts) {
    if let Some(parent) = Path::new(path).parent() {
        let _ = fs::create_dir_all(parent);
    }
    let pid = unsafe { getpid() };
    if let Err(e) = fs::write(path, format!("{}\n", pid)) {
        log_info(opts, &format!("could not write pid file {}: {}", path, e));
    }
}

fn write_preview_ppm(path: &str, theme: &ThemeSpec) {
    let (w, h) = (1920usize, 1080usize);
    let mut buf = vec![0u32; w * h];
    render_base(theme, &mut buf, w, h);
    render_fill_only(theme, &mut buf, w, h, 0.55);
    let mut out = Vec::with_capacity(w * h * 3 + 32);
    out.extend_from_slice(format!("P6\n{} {}\n255\n", w, h).as_bytes());
    for p in &buf {
        out.push(((p >> 16) & 0xff) as u8);
        out.push(((p >> 8) & 0xff) as u8);
        out.push((p & 0xff) as u8);
    }
    let _ = fs::write(path, out);
}

fn main() {
    unsafe { signal(SIGPIPE, SIG_IGN) };

    let opts = match DaemonOpts::parse() {
        Ok(o) => o,
        Err(e) => {
            eprintln!("plymouthd: {} (use --help)", e);
            process::exit(64); // EX_USAGE per main.c
        }
    };

    if opts.help {
        DaemonOpts::print_help();
        process::exit(0);
    }

    // Test-only render helper via env var (does not affect production behaviour)
    if let Ok(out_path) = env::var("CUARZO_TEST_RENDER") {
        let theme = load_theme(&opts);
        write_preview_ppm(&out_path, &theme);
        eprintln!("test render written to {}", out_path);
        return;
    }

    // main.c: root check and chdir("/")
    if unsafe { geteuid() } != 0 {
        eprintln!("plymouthd must be run as root user");
        process::exit(71); // EX_OSERR
    }
    unsafe {
        chdir(b"/\0".as_ptr() as *const i8);
    }

    // Daemonize unless --no-daemon (Type=forking units expect daemonization by default)
    let mut notify_fd: Option<i32> = None;
    if !opts.no_daemon {
        match daemonize_with_pipe() {
            Some(fd) => notify_fd = Some(fd),
            None => process::exit(69), // EX_UNAVAILABLE
        }
    }

    unsafe {
        signal(SIGTERM, on_term_signal as usize);
        signal(SIGINT, on_term_signal as usize);
    }

    let lfd = unsafe { cs_ply_socket_listen() };
    if lfd < 0 {
        log_info(&opts, "plymouthd socket already in use or listen failed, exiting cleanly per main.c");
        if let Some(nfd) = notify_fd {
            unsafe {
                let mut f = File::from_raw_fd(nfd);
                let _ = f.write(&[0u8]);
            }
        }
        process::exit(0); // main.c L2500: ply_detach_daemon(..., EX_OK); return EX_OK;
    }

    write_pid_file(&opts.pid_file, &opts);

    // Signal parent process that daemon is initialized and listening (ply_detach_daemon EX_OK)
    if let Some(nfd) = notify_fd {
        unsafe {
            let mut f = File::from_raw_fd(nfd);
            let _ = f.write(&[0u8]);
        }
    }

    log_info(
        &opts,
        &format!(
            "started mode={} pid_file={} attach_to_session={} no_daemon={}",
            opts.mode, opts.pid_file, opts.attach_to_session, opts.no_daemon
        ),
    );

    let theme = load_theme(&opts);
    let mut disp_mgr = DisplayManager::new();
    let mut clients: Vec<ClientConn> = Vec::new();

    let start_time = Instant::now();
    let mut is_shown = true;
    let mut is_deactivated = false;
    let mut progress: f32 = 0.0;
    let mut target_progress: f32 = 0.0;
    let mut explicit_progress_at: Option<Instant> = None;
    let mut progress_paused = false;
    let mut last_frame = Instant::now() - Duration::from_millis(100);
    let mut last_drawn_fw: i32 = -1;

    let mut should_exit = false;

    while !should_exit {
        if TERMINATE_REQUESTED.load(Ordering::SeqCst) {
            log_info(&opts, "termination signal received, cleaning up and exiting");
            break;
        }

        // Ensure display is active and showing splash (mirrors on_show_splash / device_manager probing)
        let can_render = is_shown && !is_deactivated;
        if can_render {
            disp_mgr.maintain(&opts);
        }

        // Render frames at ~60fps while display is active
        if can_render && disp_mgr.is_active() && last_frame.elapsed() >= Duration::from_millis(16) {
            last_frame = Instant::now();
            if !progress_paused {
                let elapsed = start_time.elapsed().as_secs_f32();
                let natural_target = 0.25 + (1.0 - (-elapsed / 4.5).exp()) * 0.72; // approaches ~0.97
                let effective_target = target_progress.max(natural_target).min(0.99);
                if let Some(last_ev) = explicit_progress_at {
                    if last_ev.elapsed() < Duration::from_secs(2) {
                        progress += (target_progress - progress) * 0.12;
                    } else {
                        progress += (effective_target - progress) * 0.025;
                    }
                } else {
                    progress += (effective_target - progress) * 0.04;
                }
                progress = progress.clamp(0.0, 1.0);
            }
            let fw_now = if let Some(tr) = &theme.track {
                let full = theme.fill.as_ref().map(|f| f.w).unwrap_or(tr.w) as f32;
                ((full * progress.clamp(0.0, 1.0)) as i32).max(theme.bar_min_fill_w)
            } else { -2 };
            if fw_now != last_drawn_fw { disp_mgr.force_redraw(); last_drawn_fw = fw_now; }
            if !disp_mgr.present(&theme, progress) {
                log_info(&opts, &format!("display present failed ({}), releasing device to re-probe", last_c_err()));
                disp_mgr.release(true);
            }
        }

        // Poll socket fds
        let client_fds: Vec<i32> = clients.iter().map(|c| if c.closed { -1 } else { c.fd }).collect();
        let mut ready_flags = vec![0u8; clients.len()];
        let l_ready = unsafe {
            cs_poll_fds(
                lfd,
                client_fds.as_ptr(),
                client_fds.len() as i32,
                16,
                ready_flags.as_mut_ptr(),
            )
        };

        // Accept new connections
        if l_ready != 0 {
            loop {
                let fd = unsafe { cs_ply_socket_accept(lfd) };
                if fd < 0 {
                    break;
                }
                clients.push(ClientConn {
                    fd,
                    rx: Vec::new(),
                    closed: false,
                });
            }
        }

        // Read & process client requests
        for i in 0..clients.len() {
            if clients[i].closed {
                continue;
            }
            if ready_flags.get(i).copied().unwrap_or(0) != 0 {
                let mut tmp = [0u8; 4096];
                let n = unsafe { cs_ply_read(clients[i].fd, tmp.as_mut_ptr(), tmp.len() as i32) };
                if n == 0 || n == -1 {
                    clients[i].closed = true;
                    continue;
                } else if n > 0 {
                    clients[i].rx.extend_from_slice(&tmp[..n as usize]);
                }

                let reqs = parse_requests_from_buf(&mut clients[i].rx);
                for (cmd, arg) in reqs {
                    // Non-root check per ply-boot-server.c
                    let uid = unsafe { cs_ply_peer_uid(clients[i].fd) };
                    if uid != 0 {
                        unsafe { send_resp(clients[i].fd, RESP_NAK) };
                        continue;
                    }

                    match cmd {
                        b'P' => {
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'$' => {
                            log_info(&opts, "got show splash request");
                            is_shown = true;
                            is_deactivated = false;
                            disp_mgr.maintain(&opts);
                            disp_mgr.force_redraw();
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'H' => {
                            log_info(&opts, "got hide splash request");
                            is_shown = false;
                            disp_mgr.release(true);
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'U' | b'u' => {
                            let s = arg_to_string(&arg);
                            if cmd == b'u' {
                                if let Ok(v) = s.trim().parse::<f32>() {
                                    target_progress = (v / 100.0).clamp(0.0, 1.0);
                                    explicit_progress_at = Some(Instant::now());
                                }
                            } else if let Ok(v) = s.trim().parse::<f32>() {
                                let val = if v > 1.0 { v / 100.0 } else { v };
                                target_progress = val.clamp(0.0, 1.0);
                                explicit_progress_at = Some(Instant::now());
                            }
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'Q' => {
                            let retain_splash = arg.first().copied().unwrap_or(0) != 0;
                            log_info(&opts, &format!("got quit request (retain_splash={})", retain_splash));
                            progress = 1.0;
                            is_shown = false;
                            disp_mgr.release(!retain_splash);
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                            clients[i].closed = true;
                            should_exit = true;
                            break;
                        }
                        b'D' => {
                            log_info(&opts, "got deactivate request, releasing display");
                            is_deactivated = true;
                            disp_mgr.release(true);
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'r' => {
                            is_deactivated = false;
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'V' => {
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        b'c' | b'*' | b'W' | b'K' => {
                            unsafe { send_resp(clients[i].fd, RESP_NO_ANSWER) };
                        }
                        b'S' | b'!' | b'R' | b'C' | b'M' | b'm' | b'A' | b'a' | b'l' | b'L' => {
                            if cmd == b'A' {
                                progress_paused = true;
                            } else if cmd == b'a' {
                                progress_paused = false;
                            }
                            unsafe { send_resp(clients[i].fd, RESP_ACK) };
                        }
                        _ => {
                            log_info(&opts, &format!("received unknown command byte 0x{:02x}", cmd));
                            unsafe { send_resp(clients[i].fd, RESP_NAK) };
                        }
                    }
                    if should_exit {
                        break;
                    }
                }
            }
        }

        // Remove disconnected clients (closing their fds; keep listening for others)
        for c in &clients {
            if c.closed {
                unsafe { cs_ply_close(c.fd) };
            }
        }
        clients.retain(|c| !c.closed);
    }

    // Clean shutdown: release DRM master, close all sockets so `plymouth --wait` gets EOF and exits 0
    disp_mgr.release(true);
    for c in &clients {
        unsafe { cs_ply_close(c.fd) };
    }
    unsafe { cs_ply_close(lfd) };
    let _ = fs::remove_file(&opts.pid_file);
    log_info(&opts, "daemon exiting cleanly");
    process::exit(0);
}
