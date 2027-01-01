//! One-off `localforge` commands, and finding and opening OpenCode Desktop.

use std::collections::HashMap;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::Serialize;
use serde_json::Value;

use crate::config_io::Settings;
use crate::daemon::{localforge_command, lock, run_captured, run_lines, Captured};

static BENCH_BUSY: AtomicBool = AtomicBool::new(false);
static BENCH_CANCEL: AtomicBool = AtomicBool::new(false);

#[derive(Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BenchResult {
    pub model: String,
    pub first_token_sec: f64,
    pub tokens: u64,
    pub tokens_per_sec: f64,
}

/// The useful part of what a failed command printed.
fn problem(done: &Captured) -> String {
    let line = |text: &str| text.lines().rev().find(|l| !l.trim().is_empty()).map(|l| l.trim().to_string());
    let text = line(&done.stderr).or_else(|| line(&done.stdout)).unwrap_or_else(|| format!("It ended with code {}.", done.code));
    let text = text.trim_start_matches("error: ");
    // The router answers with {"error": {"message": ...}}.
    serde_json::from_str::<Value>(text)
        .ok()
        .and_then(|v| Some(v.get("error")?.get("message")?.as_str()?.to_string()))
        .unwrap_or_else(|| text.to_string())
}

fn run(settings: &Settings, name: &str, arguments: &[&str], limit: u64, cancel: Option<&AtomicBool>) -> Result<String, String> {
    let done = run_captured(localforge_command(settings, name, arguments)?, Duration::from_secs(limit), cancel)?;
    if done.code == 0 { Ok(done.stdout) } else { Err(problem(&done)) }
}

/// `refresh` only updates names and limits, and does nothing when OpenCode is not connected.
/// A running OpenCode reads its settings again. Gives the sentence that says so.
pub fn sync(settings: &Settings, refresh: bool) -> Result<String, String> {
    let text = run(settings, "init-opencode", if refresh { &["--refresh"] } else { &[] }, 120, None)?;
    Ok(text.lines().last().filter(|line| line.contains("OpenCode ")).unwrap_or_default().to_string())
}

// -- engines ----------------------------------------------------------------------------------------

/// The key of the engine setup among the downloads.
pub const ENGINES: &str = "engines";

pub fn engines(settings: &Settings) -> Result<Value, String> {
    let text = run(settings, "setup", &["--check", "--json"], 60, None)?;
    serde_json::from_str(&text).map_err(|e| format!("The list of engines could not be read: {e}"))
}

/// Gives false when it was stopped.
pub fn install_engines(settings: &Settings, downloads: &Downloads, again: bool, progress: impl Fn(Value) + Send + 'static) -> Result<bool, String> {
    let mut arguments = vec!["--engines", "--yes", "--json"];
    if again {
        arguments.push("--reinstall");
    }
    match downloads.run(ENGINES, || localforge_command(settings, "setup", &arguments), progress)? {
        None => Ok(false),
        Some(done) if done.code == 0 => Ok(true),
        Some(done) => Err(problem(&done)),
    }
}

/// OpenCode Desktop from the Windows package manager, which checks the file itself.
pub fn install_desktop() -> Result<(), String> {
    if !cfg!(windows) {
        return Err("Get OpenCode Desktop from opencode.ai/download, then press Check again.".into());
    }
    let program = crate::daemon::which("winget").ok_or("Get OpenCode Desktop from opencode.ai/download, then press Check again.")?;
    let mut command = Command::new(program);
    command.args(["install", "--id", "Anomaly.OpenCode.Desktop", "--exact", "--source", "winget", "--silent", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]);
    let done = run_captured(command, Duration::from_secs(900), None)?;
    if done.code == 0 || find_desktop().is_some() {
        Ok(())
    } else {
        Err("OpenCode could not be installed. Get it from opencode.ai/download.".into())
    }
}

pub fn models(settings: &Settings, arguments: &[&str]) -> Result<Value, String> {
    let arguments: Vec<&str> = arguments.iter().copied().chain(["--json"]).collect();
    let text = run(settings, "models", &arguments, 120, None)?;
    serde_json::from_str(&text).map_err(|e| format!("The model list could not be read: {e}"))
}

// -- downloads ------------------------------------------------------------------------------------

/// One entry for each running download. Setting the flag stops it; what is saved stays for a resume.
#[derive(Default)]
pub struct Downloads(Mutex<HashMap<String, Arc<AtomicBool>>>);

impl Downloads {
    pub fn cancel(&self, file: &str) {
        if let Some(flag) = lock(&self.0).get(file) {
            flag.store(true, Ordering::SeqCst);
        }
    }

    /// Runs one command that can be cancelled under `name`, and never twice at a time.
    fn run(&self, name: &str, command: impl FnOnce() -> Result<Command, String>, progress: impl Fn(Value) + Send + 'static) -> Result<Option<Captured>, String> {
        let flag = Arc::new(AtomicBool::new(false));
        {
            let mut running = lock(&self.0);
            if running.contains_key(name) {
                return Err("This is already being downloaded.".into());
            }
            running.insert(name.to_string(), flag.clone());
        }
        let done = command().and_then(|command| run_lines(command, &flag, progress));
        lock(&self.0).remove(name);
        done
    }

    pub fn cancel_all(&self) {
        lock(&self.0).values().for_each(|flag| flag.store(true, Ordering::SeqCst));
    }
}

/// Runs to the end of the download. Gives the path of the model, or nothing when it was stopped.
pub fn download(
    settings: &Settings,
    downloads: &Downloads,
    repo: &str,
    file: &str,
    progress: impl Fn(Value) + Send + 'static,
) -> Result<Option<String>, String> {
    // Values that start with a dash would be read as options.
    if [repo, file].iter().any(|value| value.is_empty() || value.starts_with('-')) {
        return Err("This is not a model file.".into());
    }
    let command = || localforge_command(settings, "models", &["download", repo, file, "--json"]);
    let Some(done) = downloads.run(file, command, progress)? else { return Ok(None) };
    if done.code != 0 {
        return Err(problem(&done));
    }
    let last = done.stdout.lines().last().and_then(|line| serde_json::from_str::<Value>(line).ok());
    let path = last.and_then(|v| Some(v.get("path")?.as_str()?.to_string()));
    path.map(Some).ok_or_else(|| "The download ended without a file.".to_string())
}

pub fn doctor(settings: &Settings) -> Result<Value, String> {
    let text = run(settings, "doctor", &["--json"], 90, None)?;
    serde_json::from_str(&text).map_err(|e| format!("The report could not be read: {e}"))
}

pub fn bench(settings: &Settings, model: &str) -> Result<BenchResult, String> {
    if !crate::config_io::ROLES.contains(&model) {
        return Err(format!("There is no \"{model}\" model."));
    }
    if BENCH_BUSY.swap(true, Ordering::SeqCst) {
        return Err("A benchmark is already running.".into());
    }
    BENCH_CANCEL.store(false, Ordering::SeqCst);
    // Loading a large model alone may take ten minutes.
    let output = run(settings, "bench", &["--model", model], 1200, Some(&BENCH_CANCEL));
    BENCH_BUSY.store(false, Ordering::SeqCst);
    parse_bench(&output?).ok_or_else(|| "The benchmark result could not be read.".to_string())
}

pub fn cancel_bench() {
    BENCH_CANCEL.store(true, Ordering::SeqCst);
}

fn parse_bench(text: &str) -> Option<BenchResult> {
    let line = text.lines().find(|l| l.starts_with("model="))?;
    let value = |key: &str| line.split_whitespace().find_map(|part| part.strip_prefix(key)?.strip_prefix('='));
    Some(BenchResult {
        model: value("model")?.to_string(),
        first_token_sec: value("first_token")?.trim_end_matches('s').parse().ok()?,
        tokens: value("tokens")?.parse().ok()?,
        tokens_per_sec: value("speed")?.parse().ok()?,
    })
}

// -- OpenCode Desktop -------------------------------------------------------------------------------

#[cfg(windows)]
pub fn find_desktop() -> Option<PathBuf> {
    use std::{env, fs};

    let folder = |name: &str| env::var_os(name).map(PathBuf::from);
    let is_opencode = |path: &std::path::Path, extension: &str| {
        let stem = path.file_stem().unwrap_or_default().to_string_lossy().to_lowercase();
        path.extension().is_some_and(|e| e.eq_ignore_ascii_case(extension)) && matches!(stem.as_str(), "opencode" | "opencode-desktop" | "opencode desktop")
    };
    let entries = |dir: PathBuf| fs::read_dir(dir).into_iter().flatten().flatten().map(|e| e.path());

    let local = folder("LOCALAPPDATA");
    let roots = [local.as_ref().map(|d| d.join("Programs")), local.clone(), folder("ProgramFiles")];
    for dir in roots.into_iter().flatten().flat_map(entries) {
        let named = dir.file_name().is_some_and(|n| n.to_string_lossy().to_lowercase().contains("opencode"));
        if named && dir.is_dir() {
            if let Some(exe) = entries(dir).find(|p| is_opencode(p, "exe")) {
                return Some(exe);
            }
        }
    }
    let menus = [folder("APPDATA"), folder("ProgramData")];
    menus.into_iter().flatten().find_map(|d| entries(d.join("Microsoft/Windows/Start Menu/Programs")).find(|p| is_opencode(p, "lnk")))
}

#[cfg(target_os = "macos")]
pub fn find_desktop() -> Option<PathBuf> {
    let home = crate::config_io::home_dir().join("Applications");
    [PathBuf::from("/Applications"), home]
        .into_iter()
        .flat_map(|dir| ["OpenCode.app", "OpenCode Desktop.app"].map(|name| dir.join(name)))
        .find(|path| path.is_dir())
}

#[cfg(all(unix, not(target_os = "macos")))]
pub fn find_desktop() -> Option<PathBuf> {
    ["opencode-desktop", "OpenCode", "opencode"].into_iter().find_map(crate::daemon::which)
}

pub fn open_desktop() -> Result<(), String> {
    let path = find_desktop().ok_or("OpenCode Desktop was not found. Install it from opencode.ai, then try again.")?;

    #[cfg(windows)]
    let mut command = if path.extension().is_some_and(|e| e.eq_ignore_ascii_case("lnk")) {
        let mut shell = Command::new("explorer.exe");
        shell.arg(&path);
        shell
    } else {
        Command::new(&path)
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut open = Command::new("open");
        open.arg("-a").arg(&path);
        open
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = if path.file_name().is_some_and(|n| n == "opencode") {
        // The plain command is a terminal program.
        let terminal = ["x-terminal-emulator", "gnome-terminal", "konsole", "xterm"].into_iter().find_map(crate::daemon::which);
        let terminal = terminal.ok_or("Only the OpenCode terminal program is installed, and no terminal was found.")?;
        let separator = if terminal.ends_with("gnome-terminal") { "--" } else { "-e" };
        let mut shell = Command::new(terminal);
        shell.arg(separator).arg(&path);
        shell
    } else {
        Command::new(&path)
    };

    command.current_dir(crate::config_io::home_dir()).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let mut child = command.spawn().map_err(|e| format!("OpenCode could not be opened: {e}"))?;
    // Collects the exit status, so no dead process stays behind on Linux and macOS.
    std::thread::spawn(move || child.wait());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_bench_line() {
        let text = "model=builder first_token=1.25s tokens=256 speed=61.3 tok/s\nfirst_token includes loading\n";
        let expected = BenchResult { model: "builder".into(), first_token_sec: 1.25, tokens: 256, tokens_per_sec: 61.3 };
        assert_eq!(parse_bench(text), Some(expected));
        assert_eq!(parse_bench("nothing"), None);
    }

    #[test]
    fn shows_the_message_inside_a_router_error() {
        let failed = |stderr: &str| problem(&Captured { code: 1, stdout: String::new(), stderr: stderr.into() });
        assert_eq!(failed("error: {\"error\": {\"message\": \"no model\", \"type\": \"x\"}}\n"), "no model");
        assert_eq!(failed("error: no router\n"), "no router");
        assert_eq!(failed(""), "It ended with code 1.");
    }
}
