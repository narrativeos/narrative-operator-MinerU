//! MinerU Desktop — 本地文档解析桌面应用。
//!
//! 边界约定：本应用只通过 `mineru-kit` 公开 CLI 与 V1 HTTP API 与 Python 侧交互，
//! 不导入任何 Python 私有模块。

mod commands;
mod platform;
mod runtime;
mod services;

use commands::AppState;
use tauri::{Manager, RunEvent};

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            // 开发模式下 resource_dir 指向 src-tauri/；发布模式指向安装资源目录。
            let resource_dir = app.path().resource_dir().ok();
            app.manage(AppState::new(resource_dir));

            let menu = tauri::menu::Menu::with_items(
                app,
                &[
                    &tauri::menu::MenuItem::with_id(app, "show", "Show MinerU", true, None::<&str>)?,
                    &tauri::menu::MenuItem::with_id(app, "stop-services", "Stop Services", true, None::<&str>)?,
                    &tauri::menu::PredefinedMenuItem::separator(app)?,
                    &tauri::menu::MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?,
                ],
            )?;
            let icon = app
                .default_window_icon()
                .cloned()
                .expect("bundled window icon must be available");
            let _tray = tauri::tray::TrayIconBuilder::with_id("main-tray")
                .icon(icon)
                .tooltip("MinerU Desktop")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.set_focus();
                        }
                    }
                    "stop-services" => {
                        let state = app.state::<AppState>();
                        state.services.lock().unwrap().stop(&state.paths);
                    }
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app)?;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::setup_status,
            commands::platform_info,
            commands::run_setup,
            commands::service_status,
            commands::service_logs,
            commands::start_services,
            commands::stop_services,
            commands::get_connection,
            commands::set_connection,
            commands::get_translate_config,
            commands::set_translate_config,
            commands::pick_files,
            commands::save_artifact,
            commands::open_path
        ])
        .build(tauri::generate_context!())
        .expect("error while building MinerU Desktop")
        .run(|app, event| match event {
            RunEvent::Exit => {
                // 退出时清理本地服务进程。
                if let Some(state) = app.try_state::<AppState>() {
                    state.services.lock().unwrap().stop(&state.paths);
                }
            }
            _ => {}
        });
}
