// Findy 桌面端（Tauri 2）
//
// 设计要点（对应 docs/architecture/pi5_desktop_target_architecture.md 方案 A）：
// - 窗口直接加载 Pi 上的 Findy 网页，**前端零改动**；
// - 桌面端只是客户端：不采集、不做 CV、不写库，Pi 独立运行；
// - 地址来源优先级：环境变量 FINDY_PI_URL > 命令行参数 > 默认 http://127.0.0.1:8765；
// - 托盘菜单：打开窗口 / 在浏览器打开 / 重启连接 / 退出；
// - 单实例：再次启动时聚焦已有窗口，避免开一堆窗口各占一份网络。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::sync::Mutex;

use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Manager, WebviewUrl, WebviewWindowBuilder,
};
use tauri_plugin_autostart::MacosLauncher;

const DEFAULT_URL: &str = "http://127.0.0.1:8765";
const WINDOW_LABEL: &str = "main";

struct AppState {
    base_url: Mutex<String>,
}

fn normalize(url: &str) -> String {
    let trimmed = url.trim().trim_end_matches('/');
    if trimmed.is_empty() {
        DEFAULT_URL.to_string()
    } else if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
        trimmed.to_string()
    } else {
        format!("http://{trimmed}")
    }
}

/// 解析 Findy 地址：环境变量 > 命令行 > 默认值。
fn resolve_base_url() -> String {
    if let Ok(value) = std::env::var("FINDY_PI_URL") {
        if !value.trim().is_empty() {
            return normalize(&value);
        }
    }
    if let Some(arg) = std::env::args().nth(1) {
        if !arg.starts_with('-') {
            return normalize(&arg);
        }
    }
    DEFAULT_URL.to_string()
}

fn open_main_window(app: &tauri::AppHandle, base_url: &str) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
        let _ = window.show();
        let _ = window.set_focus();
        return Ok(());
    }
    let url = format!("{base_url}/");
    // url::ParseError 可直接映射成 tauri::Error::InvalidUrl
    let parsed = url.parse().map_err(tauri::Error::InvalidUrl)?;
    WebviewWindowBuilder::new(app, WINDOW_LABEL, WebviewUrl::External(parsed))
        .title("Findy")
        .inner_size(1180.0, 780.0)
        .min_inner_size(760.0, 560.0)
        .center()
        .build()?;
    Ok(())
}

fn main() {
    let base_url = resolve_base_url();
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                let _ = window.show();
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))

        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            None,
        ))
        .manage(AppState {
            base_url: Mutex::new(base_url.clone()),
        })
        .setup(move |app| {
            let app_handle = app.handle().clone();
            open_main_window(&app_handle, &base_url)?;

            // 托盘
            let open_item = MenuItem::with_id(app, "open", "打开 Findy", true, None::<&str>)?;
            let browser_item = MenuItem::with_id(app, "browser", "在浏览器中打开", true, None::<&str>)?;
            let reload_item = MenuItem::with_id(app, "reload", "重新连接", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let separator = PredefinedMenuItem::separator(app)?;
            let menu = Menu::with_items(
                app,
                &[&open_item, &browser_item, &reload_item, &separator, &quit_item],
            )?;

            // 图标缺失时降级为"无托盘但窗口可用"，不让整个应用起不来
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
                        let url = state.base_url.lock().map(|v| v.clone()).unwrap_or_default();
                        let _ = std::process::Command::new("cmd")
                            .args(["/C", "start", "", &format!("{url}/")])
                            .spawn();
                    }
                    "reload" => {
                        if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                            let _ = window.eval("location.reload()");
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

            Ok(())
        })
        .on_window_event(|window, event| {
            // 关闭窗口不退出应用，缩到托盘（桌面端常见行为）
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("Findy 桌面端启动失败");
}