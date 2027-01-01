//! LocalForge Desktop: a small control center for the `localforge` server.

mod config_io;
mod daemon;
mod opencode;
mod tray;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::thread;

use serde::Serialize;
use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager, RunEvent, WindowEvent};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt};

use config_io::{ConfigForm, Preset, Settings};
use daemon::{lock, Daemon, Snapshot};

/// Passed by the login entry. The "start minimized" setting decides what it does.
const MINIMIZED: &str = "--minimized";

pub struct SettingsStore {
    path: PathBuf,
    value: Mutex<Settings>,
}

impl SettingsStore {
    pub fn get(&self) -> Settings {
        lock(&self.value).clone()
    }

    fn set(&self, settings: Settings) -> Result<(), String> {
        let mut value = lock(&self.value);
        config_io::store_settings(&self.path, &settings)?;
        *value = settings;
        Ok(())
    }
}

// -- window -------------------------------------------------------------------------------------------

pub fn show_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

pub fn toggle_window(app: &AppHandle) {
    let Some(window) = app.get_webview_window("main") else { return };
    if window.is_visible().unwrap_or(false) && !window.is_minimized().unwrap_or(false) {
        let _ = window.hide();
    } else {
        show_window(app);
    }
}

pub fn set_autostart(app: &AppHandle, enabled: bool) -> Result<(), String> {
    let launcher = app.autolaunch();
    let active = launcher.is_enabled().unwrap_or(false);
    let changed = match (enabled, active) {
        (true, false) => launcher.enable(),
        (false, true) => launcher.disable(),
        _ => Ok(()),
    };
    let now = launcher.is_enabled().unwrap_or(false);
    tray::set_login_checked(app, now);
    let _ = app.emit("autostart", now);
    changed.map_err(|e| format!("The startup setting could not be changed: {e}"))
}

// -- commands -----------------------------------------------------------------------------------------

/// Runs blocking work away from the main thread, so the window never freezes.
async fn blocking<T: Send + 'static>(work: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(work).await.map_err(|e| e.to_string())?
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ConfigView {
    path: String,
    exists: bool,
    form: ConfigForm,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SettingsView {
    settings: Settings,
    autostart: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct AppInfo {
    version: String,
    localforge_path: Option<String>,
    opencode_app: Option<String>,
    config_path: String,
    config_exists: bool,
    opencode_config_path: String,
    opencode_config_exists: bool,
    /// OpenCode has the LocalForge models.
    opencode_connected: bool,
}

fn config_path(app: &AppHandle) -> PathBuf {
    let settings = app.state::<SettingsStore>().get();
    config_io::find_config(&settings, daemon::find_localforge(&settings).ok().as_deref())
}

fn shown(path: &Path) -> String {
    config_io::normalize_path(&path.to_string_lossy(), cfg!(windows))
}

#[tauri::command]
async fn snapshot(app: AppHandle) -> Result<Snapshot, String> {
    blocking(move || Ok(daemon::snapshot(&app))).await
}

#[tauri::command]
async fn start_server(app: AppHandle) -> Result<(), String> {
    blocking(move || daemon::start(&app)).await
}

#[tauri::command]
async fn stop_server(app: AppHandle) -> Result<(), String> {
    blocking(move || daemon::stop(&app)).await
}

#[tauri::command]
async fn restart_server(app: AppHandle) -> Result<(), String> {
    blocking(move || daemon::restart(&app)).await
}

#[tauri::command]
async fn free_vram(app: AppHandle) -> Result<String, String> {
    blocking(move || daemon::free_vram(&app)).await
}

#[tauri::command]
async fn clear_logs(app: AppHandle) -> Result<(), String> {
    blocking(move || {
        daemon::clear_logs(&app);
        Ok(())
    })
    .await
}

#[tauri::command]
async fn load_config(app: AppHandle) -> Result<ConfigView, String> {
    blocking(move || {
        let path = config_path(&app);
        let form = config_io::form_from_root(&config_io::read_root(&path)?);
        Ok(ConfigView { path: shown(&path), exists: path.is_file(), form })
    })
    .await
}

#[tauri::command]
async fn save_config(app: AppHandle, form: ConfigForm) -> Result<(), String> {
    blocking(move || config_io::save_form(&config_path(&app), &form)).await
}

#[tauri::command]
async fn list_presets() -> Result<Vec<Preset>, String> {
    blocking(|| Ok(config_io::list_presets())).await
}

#[tauri::command]
async fn get_settings(app: AppHandle) -> Result<SettingsView, String> {
    blocking(move || {
        let autostart = app.autolaunch().is_enabled().unwrap_or(false);
        Ok(SettingsView { settings: app.state::<SettingsStore>().get(), autostart })
    })
    .await
}

#[tauri::command]
async fn save_settings(app: AppHandle, settings: Settings) -> Result<(), String> {
    blocking(move || {
        for path in [&settings.localforge_path, &settings.config_path] {
            if !path.is_empty() && !Path::new(path).is_file() {
                return Err(format!("There is no file at {path}."));
            }
        }
        app.state::<SettingsStore>().set(settings)
    })
    .await
}

#[tauri::command]
async fn change_autostart(app: AppHandle, enabled: bool) -> Result<(), String> {
    blocking(move || set_autostart(&app, enabled)).await
}

#[tauri::command]
async fn app_info(app: AppHandle) -> Result<AppInfo, String> {
    blocking(move || {
        let localforge = daemon::find_localforge(&app.state::<SettingsStore>().get()).ok();
        let (config, opencode_config) = (config_path(&app), config_io::opencode_config_path());
        Ok(AppInfo {
            version: app.package_info().version.to_string(),
            localforge_path: localforge.as_deref().map(shown),
            opencode_app: opencode::find_desktop().as_deref().map(shown),
            config_path: shown(&config),
            config_exists: config.is_file(),
            opencode_config_path: shown(&opencode_config),
            opencode_config_exists: opencode_config.is_file(),
            opencode_connected: fs::read_to_string(&opencode_config).is_ok_and(|text| text.contains("\"localforge\"")),
        })
    })
    .await
}

/// Takes a name and not a path, so the page cannot open arbitrary folders.
#[tauri::command]
async fn reveal(app: AppHandle, target: String) -> Result<(), String> {
    blocking(move || {
        let path = match target.as_str() {
            "config" => config_path(&app),
            "opencode" => config_io::opencode_config_path(),
            _ => return Err("Unknown file.".into()),
        };
        if !path.is_file() {
            return Err(format!("{} does not exist yet.", shown(&path)));
        }
        reveal_file(&path).map_err(|e| format!("The folder could not be opened: {e}"))
    })
    .await
}

fn reveal_file(path: &Path) -> std::io::Result<()> {
    #[cfg(windows)]
    let mut child = {
        use std::os::windows::process::CommandExt;
        // Explorer reads its command line itself and needs the quotes exactly here.
        let path = path.to_string_lossy().replace('/', "\\");
        Command::new("explorer.exe").raw_arg(format!("/select,\"{path}\"")).spawn()?
    };
    #[cfg(target_os = "macos")]
    let mut child = Command::new("open").arg("-R").arg(path).spawn()?;
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut child = Command::new("xdg-open").arg(path.parent().unwrap_or(path)).spawn()?;
    thread::spawn(move || child.wait());
    Ok(())
}

#[tauri::command]
async fn sync_opencode(app: AppHandle, refresh: bool) -> Result<String, String> {
    blocking(move || opencode::sync(&app.state::<SettingsStore>().get(), refresh)).await
}

#[tauri::command]
async fn engine_list(app: AppHandle) -> Result<Value, String> {
    blocking(move || opencode::engines(&app.state::<SettingsStore>().get())).await
}

#[tauri::command]
async fn install_engines(app: AppHandle, again: bool) -> Result<bool, String> {
    blocking(move || {
        let sender = app.clone();
        let progress = move |step: Value| {
            let _ = sender.emit("download", serde_json::json!({ "file": opencode::ENGINES, "step": step }));
        };
        // Windows cannot replace an engine that is running.
        let running = again && daemon::is_ours(&app);
        if running {
            daemon::stop(&app)?;
        }
        let done = opencode::install_engines(&app.state::<SettingsStore>().get(), &app.state::<opencode::Downloads>(), again, progress);
        if running {
            daemon::start(&app)?;
        }
        done
    })
    .await
}

#[tauri::command]
async fn install_opencode() -> Result<(), String> {
    blocking(opencode::install_desktop).await
}

#[tauri::command]
async fn model_overview(app: AppHandle) -> Result<Value, String> {
    blocking(move || opencode::models(&app.state::<SettingsStore>().get(), &["list"])).await
}

#[tauri::command]
async fn search_models(app: AppHandle, query: String) -> Result<Value, String> {
    blocking(move || opencode::models(&app.state::<SettingsStore>().get(), &["search", query.trim().trim_start_matches('-')])).await
}

#[tauri::command]
async fn model_files(app: AppHandle, repo: String) -> Result<Value, String> {
    blocking(move || opencode::models(&app.state::<SettingsStore>().get(), &["files", repo.trim().trim_start_matches('-')])).await
}

#[tauri::command]
async fn download_model(app: AppHandle, repo: String, file: String) -> Result<Option<String>, String> {
    blocking(move || {
        let (sender, name) = (app.clone(), file.clone());
        let progress = move |step: Value| {
            let _ = sender.emit("download", serde_json::json!({ "file": name, "step": step }));
        };
        opencode::download(&app.state::<SettingsStore>().get(), &app.state::<opencode::Downloads>(), &repo, &file, progress)
    })
    .await
}

#[tauri::command]
fn cancel_download(app: AppHandle, file: String) {
    app.state::<opencode::Downloads>().cancel(&file);
}

#[tauri::command]
async fn run_doctor(app: AppHandle) -> Result<Value, String> {
    blocking(move || {
        let report = opencode::doctor(&app.state::<SettingsStore>().get())?;
        daemon::remember_hardware(&app, &report);
        Ok(report)
    })
    .await
}

#[tauri::command]
async fn run_bench(app: AppHandle, model: String) -> Result<opencode::BenchResult, String> {
    blocking(move || opencode::bench(&app.state::<SettingsStore>().get(), &model)).await
}

#[tauri::command]
fn cancel_bench() {
    opencode::cancel_bench();
}

#[tauri::command]
async fn open_opencode() -> Result<(), String> {
    blocking(opencode::open_desktop).await
}

// -- start --------------------------------------------------------------------------------------------

fn setup(app: &AppHandle) -> Result<(), Box<dyn std::error::Error>> {
    let path = app.path().app_config_dir()?.join("settings.json");
    let settings = config_io::load_settings(&path);
    app.manage(SettingsStore { path, value: Mutex::new(settings.clone()) });
    app.manage(Daemon::default());
    if let Err(error) = config_io::adopt_config(&config_path(app), daemon::connected_program().as_deref()) {
        eprintln!("{error}");
    }
    app.manage(opencode::Downloads::default());

    let autostart = app.autolaunch().is_enabled().unwrap_or(false);
    let has_tray = match tray::create(app, autostart) {
        Ok(()) => true,
        Err(error) => {
            eprintln!("no system tray: {error}");
            false
        }
    };
    let silent = settings.start_minimized && has_tray && std::env::args().any(|arg| arg == MINIMIZED);
    if !silent {
        show_window(app);
    }

    let worker = app.clone();
    thread::spawn(move || {
        if settings.auto_start_server {
            if let Err(message) = daemon::start(&worker) {
                eprintln!("{message}");
            }
        }
        daemon::poll_forever(&worker);
    });
    let worker = app.clone();
    thread::spawn(move || {
        // After an update OpenCode may still name the old program. Without a change this does nothing.
        if let Err(error) = opencode::sync(&worker.state::<SettingsStore>().get(), true) {
            eprintln!("{error}");
        }
    });
    let worker = app.clone();
    thread::spawn(move || daemon::follow_engine_logs(&worker));
    let worker = app.clone();
    thread::spawn(move || {
        // Without nvidia-smi the GPU is known only from the backend's own check.
        if !daemon::has_live_gpu_numbers() {
            if let Ok(report) = opencode::doctor(&worker.state::<SettingsStore>().get()) {
                daemon::remember_hardware(&worker, &report);
            }
        }
    });
    Ok(())
}

pub fn run() {
    #[cfg(windows)]
    {
        let arguments: Vec<String> = std::env::args().collect();
        if let [_, flag, pid] = &arguments[..] {
            if flag == daemon::console::SEND_BREAK {
                if let Ok(pid) = pid.parse() {
                    daemon::console::send_break(pid);
                }
                return;
            }
        }
    }
    tauri::Builder::default()
        // Must be the first plugin: a second copy ends here.
        .plugin(tauri_plugin_single_instance::init(|app, arguments, _| {
            if !arguments.iter().any(|arg| arg == MINIMIZED) {
                show_window(app);
            }
        }))
        .plugin(tauri_plugin_autostart::init(MacosLauncher::LaunchAgent, Some(vec![MINIMIZED])))
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| setup(app.handle()))
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let app = window.app_handle();
                let has_tray = app.try_state::<tray::TrayMenu>().is_some();
                if has_tray && app.state::<SettingsStore>().get().close_to_tray {
                    let _ = window.hide();
                } else {
                    daemon::quit(app);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            snapshot,
            start_server,
            stop_server,
            restart_server,
            free_vram,
            clear_logs,
            load_config,
            save_config,
            list_presets,
            get_settings,
            save_settings,
            change_autostart,
            app_info,
            reveal,
            sync_opencode,
            engine_list,
            install_engines,
            install_opencode,
            model_overview,
            search_models,
            model_files,
            download_model,
            cancel_download,
            run_doctor,
            run_bench,
            cancel_bench,
            open_opencode
        ])
        .build(tauri::generate_context!())
        .expect("the app could not start")
        .run(|app, event| match event {
            RunEvent::Exit => {
                app.state::<opencode::Downloads>().cancel_all();
                daemon::kill_now(app)
            }
            #[cfg(target_os = "macos")]
            RunEvent::Reopen { .. } => show_window(app),
            _ => {}
        });
}
