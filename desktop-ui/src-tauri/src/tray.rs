//! System tray (menu bar on macOS) icon and menu.

use std::sync::Mutex;
use std::thread;

use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Wry};

use crate::daemon::{self, lock, ServerState, Telemetry};
use crate::{opencode, set_autostart, show_window, toggle_window};

const TRAY_ID: &str = "main";

pub struct TrayMenu {
    status: MenuItem<Wry>,
    toggle: MenuItem<Wry>,
    free: MenuItem<Wry>,
    login: CheckMenuItem<Wry>,
    shown: Mutex<String>,
}

fn title_case(word: &str) -> String {
    let mut chars = word.chars();
    chars.next().map(|c| c.to_uppercase().collect::<String>() + chars.as_str()).unwrap_or_default()
}

fn label(telemetry: &Telemetry) -> String {
    match telemetry.state {
        ServerState::Running => format!("Running • {}", telemetry.active_role.as_deref().map_or("Idle".into(), title_case)),
        ServerState::Starting => "Starting…".into(),
        ServerState::Stopping => "Stopping…".into(),
        ServerState::Stopped => "Stopped".into(),
        ServerState::Failed => "Stopped • Needs attention".into(),
    }
}

pub fn create(app: &AppHandle, autostart: bool) -> tauri::Result<()> {
    let item = |id: &str, text: &str, enabled: bool| MenuItem::with_id(app, id, text, enabled, None::<&str>);
    let status = item("status", "Stopped", false)?;
    let open = item("open", "Open Dashboard", true)?;
    let toggle = item("toggle", "Start LocalForge Server", true)?;
    let code = item("opencode", "Open OpenCode Desktop", true)?;
    let free = item("free", "Emergency Free VRAM", false)?;
    let login = CheckMenuItem::with_id(app, "login", "Launch at Login", true, autostart, None::<&str>)?;
    let quit = item("quit", "Quit LocalForge", true)?;
    let line = || PredefinedMenuItem::separator(app);
    let menu = Menu::with_items(
        app,
        &[&status, &line()?, &open, &toggle, &code, &free, &line()?, &login, &line()?, &quit],
    )?;

    let builder = TrayIconBuilder::with_id(TRAY_ID);
    #[cfg(target_os = "macos")]
    let builder = builder.icon_templated(tauri::include_image!("icons/tray-template.png"));
    #[cfg(not(target_os = "macos"))]
    let builder = builder.icon(tauri::include_image!("icons/32x32.png"));

    builder
        .tooltip("LocalForge: Stopped")
        .menu(&menu)
        // macOS opens the menu on a click, like every other menu bar icon there.
        .show_menu_on_left_click(cfg!(target_os = "macos"))
        .on_menu_event(|app, event| {
            let (app, id) = (app.clone(), event.id().0.clone());
            // Never on the main thread: some of these wait for the server.
            thread::spawn(move || on_menu(&app, &id));
        })
        .on_tray_icon_event(|tray, event| {
            let left_up = matches!(
                event,
                TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. }
            );
            if left_up && !cfg!(target_os = "macos") {
                toggle_window(tray.app_handle());
            }
        })
        .build(app)?;
    app.manage(TrayMenu { status, toggle, free, login, shown: Mutex::new(String::new()) });
    Ok(())
}

fn on_menu(app: &AppHandle, id: &str) {
    let result = match id {
        "open" => {
            show_window(app);
            Ok(())
        }
        "toggle" => match daemon::current(app).state {
            ServerState::Running | ServerState::Starting => daemon::stop(app),
            _ => daemon::start(app),
        },
        "opencode" => opencode::open_desktop(),
        "free" => daemon::free_vram(app).map(|_| ()),
        "login" => {
            use tauri_plugin_autostart::ManagerExt;
            let enabled = app.autolaunch().is_enabled().unwrap_or(false);
            set_autostart(app, !enabled)
        }
        "quit" => {
            daemon::quit(app);
            Ok(())
        }
        _ => Ok(()),
    };
    if let Err(message) = result {
        show_window(app);
        let _ = app.emit("problem", message);
    }
}

pub fn set_login_checked(app: &AppHandle, enabled: bool) {
    if let Some(menu) = app.try_state::<TrayMenu>() {
        let _ = menu.login.set_checked(enabled);
    }
}

pub fn refresh(app: &AppHandle, telemetry: &Telemetry) {
    let Some(menu) = app.try_state::<TrayMenu>() else { return };
    let text = label(telemetry);
    let key = format!("{text}|{}", telemetry.external);
    if std::mem::replace(&mut *lock(&menu.shown), key.clone()) == key {
        return;
    }
    let on = matches!(telemetry.state, ServerState::Running | ServerState::Starting);
    let _ = menu.status.set_text(&text);
    let _ = menu.toggle.set_text(if on { "Stop LocalForge Server" } else { "Start LocalForge Server" });
    let _ = menu.toggle.set_enabled(!telemetry.external && telemetry.state != ServerState::Stopping);
    let _ = menu.free.set_enabled(telemetry.state == ServerState::Running);
    if let Some(tray) = app.tray_by_id(TRAY_ID) {
        let _ = tray.set_tooltip(Some(format!("LocalForge: {text}")));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels() {
        let mut telemetry = Telemetry { state: ServerState::Running, ..Default::default() };
        assert_eq!(label(&telemetry), "Running • Idle");
        telemetry.active_role = Some("builder".into());
        assert_eq!(label(&telemetry), "Running • Builder");
        telemetry.state = ServerState::Stopped;
        assert_eq!(label(&telemetry), "Stopped");
    }
}
