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
/// **不要用 `ipconfig` 子进程**：桌面端是 windows_subsystem="windows" 的 GUI 程序，
/// 启动控制台子进程会在用户屏幕上弹黑窗（实测每 6 秒闪一次）。
/// 这里改用 UDP connect 技巧：connect() 不会真的发包，但路由表会给出本机出口 IP，
/// 也就是默认路由所在网卡，正好是我们要扫的网段。
fn local_prefixes() -> Vec<[u8; 3]> {
    let mut out: Vec<[u8; 3]> = Vec::new();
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
    out
}

/// 并发扫描本机所在 /24 网段，返回第一个响应的 Findy 地址。
fn scan_network(timeout_ms: u64) -> Option<String> {
    let prefixes = local_prefixes();
    if prefixes.is_empty() {
        return None;
    }
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    let mut handles = Vec::new();
    for prefix in prefixes {
        for host in 1u8..=254u8 {
            let tx = tx.clone();
            let url = format!("http://{}.{}.{}.{}:{}", prefix[0], prefix[1], prefix[2], host, DEFAULT_PORT);
            handles.push(std::thread::spawn(move || {
                if probe(&url, timeout_ms) {
                    let _ = tx.send(url);
                }
            }));
        }
    }
    drop(tx);
    let found = rx.recv_timeout(Duration::from_millis(timeout_ms + 1200)).ok();
    for h in handles {
        let _ = h.join();
    }
    found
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
        let socket = match std::net::UdpSocket::bind(("0.0.0.0", BEACON_PORT)) {
            Ok(sock) => sock,
            Err(_) => return,
        };
        let _ = socket.set_read_timeout(Some(std::time::Duration::from_millis(500)));
        let _ = socket.set_broadcast(true);

        // 先喊几声：即使树莓派的广播被路由器丢了，也能靠应答建立连接
        let probe_socket = std::net::UdpSocket::bind(("0.0.0.0", 0));
        for _ in 0..10 {
            if let Ok(probe) = &probe_socket {
                let _ = probe.send_to(DISCOVER_PROBE, ("255.255.255.255", BEACON_PORT));
            }
            std::thread::sleep(std::time::Duration::from_millis(400));
        }

        let mut buf = [0u8; 2048];
        loop {
            match socket.recv_from(&mut buf) {
                Ok((len, _addr)) => {
                    let text = String::from_utf8_lossy(&buf[..len]).to_string();
                    if let Some(url) = parse_beacon(&text) {
                        if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                            let state = window.state::<AppState>();
                            save_config(&state.config_path, &url);
                            if let Ok(mut guard) = state.base_url.lock() {
                                *guard = Some(url.clone());
                            }
                            if navigate(&window, &url) {
                                // 连上就停：避免反复刷新已加载的页面
                                return;
                            }
                        }
                    }
                }
                Err(ref err)
                    if err.kind() == std::io::ErrorKind::WouldBlock
                        || err.kind() == std::io::ErrorKind::TimedOut => {}
                Err(_) => return,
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

            // 后台先做一次"快速候选"连接，成功就直接跳转；失败留给页面做扫描/手动输入
            let handle_for_task = app_handle.clone();
            let arg_for_task = arg_url.clone();
            std::thread::spawn(move || {
                if let Some(url) = resolve_url(arg_for_task, true) {
                    if let Some(win) = handle_for_task.get_webview_window(WINDOW_LABEL) {
                        let _ = navigate(&win, &url);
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