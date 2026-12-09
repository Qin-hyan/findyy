// Findy 桌面端（Tauri 2）
//
// 设计要点（对应 docs/architecture/pi5_desktop_target_architecture.md 方案 A）：
// - 窗口加载 Pi 上的 Findy 网页，**前端零改动**；
// - 桌面端只是客户端：不采集、不做 CV、不写库，Pi 独立运行；
// - **连接自动化**（2026-12-05 重做）：
//     1. 先读环境变量 FINDY_PI_URL / 命令行参数；
//     2. 再读上次成功的地址（%APPDATA%\Findy\config.json）；
//     3. 再试 mDNS 名称 findy.local:8765（Pi 侧装了 avahi 才有效）；
//     4. 再试本机 127.0.0.1:8765；
//     5. 最后并发扫描本机所在网段（/24）的 8765 端口并请求 /api/health；
//   找到即记住并跳转；找不到则显示连接页，支持手动输入地址 + 每 6 秒自动重试。
// - 托盘：打开窗口 / 在浏览器打开 / 重新扫描 / 退出；关闭窗口缩到托盘。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::{IpAddr, SocketAddr, TcpStream};
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Manager, WebviewUrl, WebviewWindowBuilder,
};
use tauri_plugin_autostart::MacosLauncher;

const DEFAULT_PORT: u16 = 8765;
const WINDOW_LABEL: &str = "main";
const SHELL_PAGE: &str = "index.html";

#[derive(Default, Serialize, Deserialize)]
struct AppConfig {
    last_url: Option<String>,
}

struct AppState {
    base_url: Mutex<Option<String>>,
    config_path: PathBuf,
}

fn config_path() -> PathBuf {
    let base = std::env::var("APPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|_| std::env::temp_dir());
    base.join("Findy").join("config.json")
}

fn load_config(path: &PathBuf) -> AppConfig {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str::<AppConfig>(&text).ok())
        .unwrap_or_default()
}

fn save_config(path: &PathBuf, url: &str) {
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let cfg = AppConfig {
        last_url: Some(url.to_string()),
    };
    if let Ok(text) = serde_json::to_string_pretty(&cfg) {
        let _ = std::fs::write(path, text);
    }
}

fn normalize(url: &str) -> String {
    let trimmed = url.trim().trim_end_matches('/');
    if trimmed.is_empty() {
        return String::new();
    }
    if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
        trimmed.to_string()
    } else {
        format!("http://{trimmed}")
    }
}

/// 用最短的 HTTP 请求确认对方是不是 Findy（/api/health 返回 ok）。
fn probe(base: &str, timeout_ms: u64) -> bool {
    let raw = base.trim_start_matches("http://").trim_start_matches("https://");
    let hostport = raw.split('/').next().unwrap_or(raw);
    let addr = if hostport.contains(':') {
        hostport.to_string()
    } else {
        format!("{hostport}:{DEFAULT_PORT}")
    };
    let Ok(sock) = addr.parse::<SocketAddr>() else {
        return false;
    };
    let timeout = Duration::from_millis(timeout_ms);
    let Ok(mut stream) = TcpStream::connect_timeout(&sock, timeout) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let request = format!(
        "GET /api/health HTTP/1.1\r\nHost: {}\r\nConnection: close\r\nUser-Agent: findy-desktop\r\n\r\n",
        hostport
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut buffer = [0u8; 256];
    match stream.read(&mut buffer) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buffer[..n]);
            head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}

/// 本机所在 /24 网段。
///
/// 枚举本机所有非回环 IPv4 的 /24 网段。
///
/// 为什么不能只用 UDP connect：本机装了 VPN 虚拟网卡时默认路由指向它（172.30.x），
/// 真实 Wi-Fi 网段（10.204.x）会被漏掉——实测导致"扫不到树莓派"。
/// 因此主路径用 **隐藏的** ipconfig（CREATE_NO_WINDOW，不会弹黑窗）枚举全部网卡，
/// 失败时再退回 UDP connect 技巧。
fn local_prefixes() -> Vec<[u8; 3]> {
    let mut out: Vec<[u8; 3]> = Vec::new();

    // 1) 主路径：调用隐藏的 ipconfig 枚举**所有**网卡。
    //    只用 UDP connect 会漏：本机装了 VPN 虚拟网卡（172.30.x）时默认路由指向它，
    //    真实 Wi-Fi 网段（例如 10.204.x）根本不会被扫到——这正是"扫不到树莓派"的原因。
    //    注意：必须加 CREATE_NO_WINDOW，否则 GUI 程序会弹黑窗（踩过的坑）。
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        if let Ok(output) = std::process::Command::new("ipconfig")
            .creation_flags(CREATE_NO_WINDOW)
            .output()
        {
            let text = String::from_utf8_lossy(&output.stdout);
            for line in text.lines() {
                // 只接受 IPv4 地址行（ipconfig 里一定含 ASCII 的 "IPv4"），
                // 这样能自然排除子网掩码/网关/适配器名等干扰行。
                if !line.contains("IPv4") {
                    continue;
                }
                let Some(idx) = line.find(':') else { continue };
                let value = line[idx + 1..].trim();
                if value.contains('(') || value.contains(')') {
                    continue;
                }
                let Ok(ip) = value.parse::<IpAddr>() else { continue };
                let IpAddr::V4(v4) = ip else { continue };
                let o = v4.octets();
                if o[0] == 127 || (o[0] == 169 && o[1] == 254) {
                    continue;
                }
                let prefix = [o[0], o[1], o[2]];
                if !out.contains(&prefix) {
                    out.push(prefix);
                }
            }
        }
    }

    // 2) 兜底：UDP connect 得到的默认出口 IP（非 Windows 或 ipconfig 失败时）
    if out.is_empty() {
        for probe_addr in ["8.8.8.8:80", "10.255.255.255:80"] {
            let Ok(sock) = std::net::UdpSocket::bind("0.0.0.0:0") else {
                continue;
            };
            let Ok(target) = probe_addr.parse::<SocketAddr>() else {
                continue;
            };
            if sock.connect(target).is_err() {
                continue;
            }
            if let Ok(local) = sock.local_addr() {
                if let IpAddr::V4(v4) = local.ip() {
                    let o = v4.octets();
                    let prefix = [o[0], o[1], o[2]];
                    if o[0] != 127 && !(o[0] == 169 && o[1] == 254) && !out.contains(&prefix) {
                        out.push(prefix);
                    }
                }
            }
        }
    }
    out
}

/// 把日志追加到 %APPDATA%\Findy\desktop.log，便于远程排查（GUI 看不到控制台）。
fn log_line(msg: &str) {
    let Some(dir) = config_path().parent().map(|p| p.to_path_buf()) else {
        return;
    };
    let _ = std::fs::create_dir_all(&dir);
    let path = dir.join("desktop.log");
    if let Ok(mut file) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
        use std::io::Write;
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(file, "[{}] {}", stamp, msg);
    }
}

/// 并发扫描本机所在 /24 网段，返回第一个响应的 Findy 地址。
fn scan_network(timeout_ms: u64) -> Option<String> {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Mutex};

    let prefixes = local_prefixes();
    log_line(&format!("扫描网段: {:?}", prefixes));
    if prefixes.is_empty() {
        return None;
    }

    // 目标列表（每个网段 254 个地址）。
    // 优先扫常见家庭/办公网段（192.168 / 10.x），最后才扫 172.16-31（多为 VPN/虚拟网卡），
    // 这样常见情况下 1–2 秒就能找到，不必等全部扫完。
    let mut ordered = prefixes.clone();
    ordered.sort_by_key(|p| match (p[0], p[1]) {
        (192, 168) => 0,
        (10, _) => 1,
        (172, b) if (16..=31).contains(&b) => 3,
        _ => 2,
    });
    let mut targets: Vec<String> = Vec::new();
    for prefix in ordered {
        for host in 1u8..=254u8 {
            targets.push(format!(
                "http://{}.{}.{}.{}:{}",
                prefix[0], prefix[1], prefix[2], host, DEFAULT_PORT
            ));
        }
    }

    // 有界并发：500+ 线程同时 connect 会把本机/对端连接打爆，实测反而全部失败。
    const WORKERS: usize = 64;
    let cursor = Arc::new(AtomicUsize::new(0));
    let found: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let total = targets.len();
    let targets = Arc::new(targets);

    let mut handles = Vec::new();
    for _ in 0..WORKERS.min(total) {
        let cursor = Arc::clone(&cursor);
        let found = Arc::clone(&found);
        let targets = Arc::clone(&targets);
        handles.push(std::thread::spawn(move || loop {
            if found.lock().map(|g| g.is_some()).unwrap_or(false) {
                return;
            }
            let idx = cursor.fetch_add(1, Ordering::Relaxed);
            if idx >= targets.len() {
                return;
            }
            let url = &targets[idx];
            if probe(url, timeout_ms) {
                if let Ok(mut guard) = found.lock() {
                    if guard.is_none() {
                        *guard = Some(url.clone());
                    }
                }
                return;
            }
        }));
    }
    for handle in handles {
        let _ = handle.join();
    }
    let result = found.lock().ok().and_then(|guard| guard.clone());
    log_line(&format!("扫描结果: {:?}", result));
    result
}
fn candidates(extra: Option<String>) -> Vec<String> {
    let mut list: Vec<String> = Vec::new();
    if let Some(arg) = extra {
        let url = normalize(&arg);
        if !url.is_empty() {
            list.push(url);
        }
    }
    if let Ok(value) = std::env::var("FINDY_PI_URL") {
        let url = normalize(&value);
        if !url.is_empty() {
            list.push(url);
        }
    }
    let cfg = load_config(&config_path());
    if let Some(last) = cfg.last_url {
        list.push(normalize(&last));
    }
    // 远程访问：Tailscale/ZeroTier 会给 Pi 一个稳定主机名（MagicDNS）或固定 IP。
    // 这些名字在异地也能解析，因此放在本机网段扫描之前优先尝试。
    list.push(format!("http://findy-pi:{DEFAULT_PORT}"));
    list.push(format!("http://findy-pi.local:{DEFAULT_PORT}"));
    list.push(format!("http://findy.local:{DEFAULT_PORT}"));
    list.push(format!("http://127.0.0.1:{DEFAULT_PORT}"));
    list.dedup();
    list
}

/// 依次探测候选地址，返回第一个可用的。
fn resolve_url(extra: Option<String>, fast_only: bool) -> Option<String> {
    for url in candidates(extra) {
        if url.is_empty() {
            continue;
        }
        let timeout = if url.contains("127.0.0.1") || url.contains("findy.local") {
            800
        } else {
            1200
        };
        if probe(&url, timeout) {
            return Some(url);
        }
    }
    if fast_only {
        return None;
    }
    scan_network(260)
}

/// 用系统默认浏览器打开链接，且**不弹黑窗**。
///
/// `cmd /C start` 在 GUI 程序里会创建控制台窗口；这里加 CREATE_NO_WINDOW
/// （0x08000000）抑制，避免用户看到命令行闪一下。
fn open_in_browser(url: &str) {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let _ = std::process::Command::new("cmd")
            .args(["/C", "start", "", url])
            .creation_flags(CREATE_NO_WINDOW)
            .spawn();
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = std::process::Command::new("xdg-open").arg(url).spawn();
    }
}

fn navigate(window: &tauri::WebviewWindow, url: &str) -> bool {
    match url.parse() {
        Ok(parsed) => window.navigate(parsed).is_ok(),
        Err(_) => false,
    }
}

// ---------------------------------------------------------------------------
// 局域网自动发现：树莓派每 5 秒广播自己的地址，桌面端收到即自动连接。
// 这样换热点/换网段（IP 变了）也不用用户手输地址。
// ---------------------------------------------------------------------------
const BEACON_PORT: u16 = 47823;
const DISCOVER_PROBE: &[u8] = b"FINDY_DISCOVER?";

/// 从广播包 JSON 里取出 url；不是 Findy 的包返回 None。
fn parse_beacon(text: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(text).ok()?;
    if value.get("app")?.as_str()? != "findy" {
        return None;
    }
    let url = value.get("url")?.as_str()?.trim();
    if url.is_empty() {
        return None;
    }
    Some(normalize(url))
}

/// 后台监听广播，并在启动后主动发几次探测包（防止错过广播周期）。
fn spawn_beacon_listener(app: tauri::AppHandle) {
    std::thread::spawn(move || {
        log_line("广播监听线程启动");
        let mut bound = false;
        let socket = match std::net::UdpSocket::bind(("0.0.0.0", BEACON_PORT)) {
            Ok(sock) => {
                bound = true;
                log_line(&format!("已绑定广播端口 {}", BEACON_PORT));
                sock
            }
            Err(err) => {
                // 端口被占（例如另一个实例还在）→ 用临时端口发探测，靠单播应答也能连上
                log_line(&format!("绑定广播端口失败({})，改用临时端口主动探测", err));
                match std::net::UdpSocket::bind(("0.0.0.0", 0)) {
                    Ok(sock) => sock,
                    Err(err2) => {
                        log_line(&format!("临时端口也绑定失败：{}", err2));
                        return;
                    }
                }
            }
        };
        let _ = socket.set_broadcast(true);
        let _ = socket.set_read_timeout(Some(std::time::Duration::from_millis(500)));

        // 先喊 10 声探测包：树莓派收到会单播回复，不依赖广播能否送达
        for _ in 0..10 {
            let _ = socket.send_to(DISCOVER_PROBE, ("255.255.255.255", BEACON_PORT));
            std::thread::sleep(std::time::Duration::from_millis(300));
        }
        log_line("探测包已发送，开始等待广播/应答");

        let mut buf = [0u8; 2048];
        let mut last_scan = std::time::Instant::now();
        loop {
            match socket.recv_from(&mut buf) {
                Ok((len, addr)) => {
                    let text = String::from_utf8_lossy(&buf[..len]).trim().to_string();
                    if let Some(url) = parse_beacon(&text) {
                        log_line(&format!("收到广播 {} -> {}", addr, url));
                        if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                            let state = window.state::<AppState>();
                            let ok_probe = probe(&url, 1500);
                            let ok_nav = if ok_probe { navigate(&window, &url) } else { false };
                            log_line(&format!("探测={} 导航={}", ok_probe, ok_nav));
                            if ok_probe {
                                save_config(&state.config_path, &url);
                                if let Ok(mut guard) = state.base_url.lock() {
                                    *guard = Some(url.clone());
                                }
                            }
                            if ok_nav {
                                return;
                            }
                        }
                    }
                }
                Err(ref err)
                    if err.kind() == std::io::ErrorKind::WouldBlock
                        || err.kind() == std::io::ErrorKind::TimedOut => {}
                Err(err) => {
                    log_line(&format!("接收广播出错：{}", err));
                    return;
                }
            }

            // 5 秒还没结果 → 主动扫一遍本机所有网段（兜底，兼容 UDP 被防火墙拦的情况）
            if last_scan.elapsed() > std::time::Duration::from_secs(2) {
                last_scan = std::time::Instant::now();
                log_line("广播未命中，执行网段扫描兜底");
                if let Some(url) = scan_network(500) {
                    log_line(&format!("扫描找到 {}", url));
                    if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                        let state = window.state::<AppState>();
                        save_config(&state.config_path, &url);
                        if let Ok(mut guard) = state.base_url.lock() {
                            *guard = Some(url.clone());
                        }
                        if navigate(&window, &url) {
                            log_line("扫描后导航成功");
                            return;
                        }
                    }
                } else {
                    log_line("网段扫描未找到 Findy 服务");
                }
                if !bound {
                    // 临时端口收不到广播，只能靠扫描/页面手动输入
                }
            }
        }
    });
}
#[tauri::command]
fn discover(state: tauri::State<AppState>) -> Option<String> {
    let found = resolve_url(None, false);
    if let Some(url) = found.clone() {
        save_config(&state.config_path, &url);
        if let Ok(mut guard) = state.base_url.lock() {
            *guard = Some(url.clone());
        }
    }
    found
}

#[tauri::command]
fn connect(window: tauri::WebviewWindow, state: tauri::State<AppState>, url: String) -> bool {
    let normalized = normalize(&url);
    if normalized.is_empty() || !probe(&normalized, 1500) {
        return false;
    }
    save_config(&state.config_path, &normalized);
    if let Ok(mut guard) = state.base_url.lock() {
        *guard = Some(normalized.clone());
    }
    navigate(&window, &normalized)
}

#[tauri::command]
fn saved_url(state: tauri::State<AppState>) -> Option<String> {
    load_config(&state.config_path).last_url
}

fn open_main_window(app: &tauri::AppHandle) -> tauri::Result<tauri::WebviewWindow> {
    if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
        return Ok(window);
    }
    WebviewWindowBuilder::new(app, WINDOW_LABEL, WebviewUrl::App(SHELL_PAGE.into()))
        .title("Findy")
        .inner_size(1180.0, 780.0)
        .min_inner_size(760.0, 560.0)
        .center()
        .build()
}

fn main() {
    let arg_url = std::env::args().nth(1);
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                let _ = window.show();
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_autostart::init(MacosLauncher::LaunchAgent, None))
        .manage(AppState {
            base_url: Mutex::new(None),
            config_path: config_path(),
        })
        .invoke_handler(tauri::generate_handler![discover, connect, saved_url])
        .setup(move |app| {
            let app_handle = app.handle().clone();
            let window = open_main_window(&app_handle)?;
            log_line("app 启动");

            // 局域网广播发现：树莓派每 5 秒广播，换了网段也能自动连上。
            // 必须在窗口创建后启动（拿到 window 才能导航）。
            spawn_beacon_listener(app_handle.clone());

            // 后台先做一次"快速候选"连接，成功就直接跳转；失败留给页面做扫描/手动输入
            let handle_for_task = app_handle.clone();
            let arg_for_task = arg_url.clone();
            std::thread::spawn(move || {
                let found = resolve_url(arg_for_task, true);
                log_line(&format!("快速候选探测结果: {:?}", found));
                if let Some(url) = found {
                    if let Some(win) = handle_for_task.get_webview_window(WINDOW_LABEL) {
                        let ok = navigate(&win, &url);
                        log_line(&format!("导航到 {} 成功={}", url, ok));
                    }
                    let state = handle_for_task.state::<AppState>();
                    save_config(&state.config_path, &url);
                }
            });

            let open_item = MenuItem::with_id(app, "open", "打开 Findy", true, None::<&str>)?;
            let browser_item =
                MenuItem::with_id(app, "browser", "在浏览器中打开", true, None::<&str>)?;
            let rediscover_item =
                MenuItem::with_id(app, "rediscover", "重新扫描并连接", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let separator = PredefinedMenuItem::separator(app)?;
            let menu = Menu::with_items(
                app,
                &[&open_item, &browser_item, &rediscover_item, &separator, &quit_item],
            )?;

            let Some(icon) = app.default_window_icon().cloned() else {
                return Ok(());
            };

            TrayIconBuilder::with_id("findy-tray")
                .icon(icon)
                .tooltip("Findy · 物品记忆")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(move |app, event| match event.id().as_ref() {
                    "open" => {
                        if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                            let _ = window.show();
                            let _ = window.set_focus();
                        }
                    }
                    "browser" => {
                        let state = app.state::<AppState>();
                        let url = state
                            .base_url
                            .lock()
                            .ok()
                            .and_then(|v| v.clone())
                            .or_else(|| load_config(&state.config_path).last_url);
                        if let Some(url) = url {
                            open_in_browser(&format!("{url}/"));
                        }
                    }
                    "rediscover" => {
                        if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                            let _ = window.navigate(
                                SHELL_PAGE
                                    .parse()
                                    .unwrap_or_else(|_| "about:blank".parse().unwrap()),
                            );
                        }
                    }
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        let app = tray.app_handle();
                        if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                            let _ = window.show();
                            let _ = window.set_focus();
                        }
                    }
                })
                .build(app)?;

            let _ = window.show();
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("Findy 桌面端启动失败");
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn normalize_adds_scheme_and_trims_slash() {
        assert_eq!(normalize("10.0.0.5:8765"), "http://10.0.0.5:8765");
        assert_eq!(normalize("http://a.b:1/"), "http://a.b:1");
        assert_eq!(normalize("  "), "");
    }

    #[test]
    fn probe_detects_findy_health_endpoint() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n");
            }
        });
        assert!(probe(&format!("http://127.0.0.1:{port}"), 1500), "应识别为 Findy");
    }

    #[test]
    fn probe_rejects_non_200() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n");
            }
        });
        assert!(!probe(&format!("http://127.0.0.1:{port}"), 1500), "非 200 不算 Findy");
    }

    #[test]
    fn probe_fails_on_closed_port() {
        // 绑定后立刻释放，得到一个大概率没人监听的端口
        let port = {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            listener.local_addr().unwrap().port()
        };
        assert!(!probe(&format!("http://127.0.0.1:{port}"), 400));
    }

    #[test]
    #[ignore = "需要局域网里有真实 Findy 服务才跑"]
    fn probe_finds_real_findy_url() {
        let url = "http://10.0.0.244:8765";
        for t in [200u64, 300, 500, 800, 1500, 3000] {
            println!("probe timeout={}ms -> {}", t, probe(url, t));
        }
        assert!(probe(url, 1500), "应能探测到真实 Findy 服务");
    }

    #[test]
    #[ignore = "需要局域网里有真实 Findy 服务才跑"]
    fn scan_finds_real_findy_on_lan() {
        let prefixes = local_prefixes();
        println!("网段: {:?}", prefixes);
        assert!(!prefixes.is_empty(), "应至少枚举出一个网段");
        let found = scan_network(800);
        println!("找到: {:?}", found);
        assert!(found.is_some(), "同网段应能扫到 Findy 服务");
    }

    #[test]
    fn parse_beacon_accepts_findy_payload() {
        let text = r#"{"app":"findy","v":1,"url":"http://10.0.0.9:8765","port":8765}"#;
        assert_eq!(parse_beacon(text).as_deref(), Some("http://10.0.0.9:8765"));
    }

    #[test]
    fn parse_beacon_rejects_other_payloads() {
        assert!(parse_beacon(r#"{"app":"other","url":"http://x:1"}"#).is_none());
        assert!(parse_beacon(r#"{"app":"findy","url":""}"#).is_none());
        assert!(parse_beacon("not json").is_none());
    }

    #[test]
    fn local_prefixes_excludes_loopback_and_link_local() {
        // 不依赖子进程（旧实现用 ipconfig，会在 GUI 上弹黑窗）
        for prefix in local_prefixes() {
            assert_ne!(prefix[0], 127, "不应包含回环网段");
            assert!(!(prefix[0] == 169 && prefix[1] == 254), "不应包含链路本地网段");
        }
    }

    #[test]
    fn candidates_include_saved_and_local_defaults() {
        let list = candidates(None);
        assert!(list.iter().any(|u| u.contains("127.0.0.1")), "应包含本机默认地址");
        assert!(list.iter().any(|u| u.contains("findy.local")), "应包含 mDNS 名称");
    }
}