//! Supervises `localforge serve`, collects its logs and polls live telemetry.
//!
//! Lock rule: never call into the tray or a window while holding `inner`, `logs` or `last`. Those
//! calls wait for the main thread, which takes the same locks.

use std::collections::{HashMap, VecDeque};
use std::env;
use std::fs;
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant, SystemTime};

use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};

use crate::config_io::{self, Settings};
use crate::{opencode, tray, SettingsStore};

const MAX_LOG_LINES: usize = 500;
const STATUS_TIMEOUT: Duration = Duration::from_millis(1500);

pub fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

// -- child processes ------------------------------------------------------------------------------

/// A child process that takes its whole process tree with it when it is dropped.
pub struct Managed {
    child: Child,
    #[cfg(windows)]
    job: Option<job::Job>,
}

impl Managed {
    pub fn spawn(mut command: Command) -> io::Result<Self> {
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            command.process_group(0);
        }
        let child = command.stdin(Stdio::null()).spawn()?;
        Ok(Self {
            #[cfg(windows)]
            job: job::Job::adopt(&child),
            child,
        })
    }

    fn exit_code(&mut self) -> Option<i32> {
        match self.child.try_wait() {
            Ok(Some(status)) => Some(status.code().unwrap_or(-1)),
            _ => None,
        }
    }

    /// Asks politely and waits, so the server can stop its engine and remove its temporary files.
    fn ask_to_exit(&mut self, patience: Duration) {
        if self.exit_code().is_some() {
            return;
        }
        #[cfg(unix)]
        // SAFETY: plain signal to a child that has not been reaped yet.
        let asked = unsafe { libc::kill(self.child.id() as libc::pid_t, libc::SIGTERM) } == 0;
        #[cfg(windows)]
        let asked = console::ask_helper(self.child.id());
        let deadline = Instant::now() + patience;
        while asked && self.exit_code().is_none() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(50));
        }
    }

    fn kill_tree(&mut self) {
        #[cfg(windows)]
        {
            match self.job.take() {
                // Closing the job ends every process in it.
                Some(job) => drop(job),
                None if self.exit_code().is_none() => {
                    use std::os::windows::process::CommandExt;
                    let _ = Command::new("taskkill")
                        .args(["/PID", &self.child.id().to_string(), "/T", "/F"])
                        .creation_flags(CREATE_NO_WINDOW)
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .status();
                }
                None => {}
            }
        }
        #[cfg(unix)]
        // SAFETY: the child leads its own process group, so this reaches only its descendants.
        unsafe {
            libc::killpg(self.child.id() as libc::pid_t, libc::SIGKILL);
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for Managed {
    fn drop(&mut self) {
        self.kill_tree();
    }
}

#[cfg(windows)]
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Ctrl+Break for a child that has only a hidden console. The event also reaches the process that sends
/// it, so a short-lived second copy of this program does it and ends with the event.
#[cfg(windows)]
pub mod console {
    use std::os::windows::process::CommandExt;
    use std::process::Command;

    use windows_sys::Win32::System::Console::{AttachConsole, FreeConsole, GenerateConsoleCtrlEvent, CTRL_BREAK_EVENT};

    pub const SEND_BREAK: &str = "--send-break";

    pub fn ask_helper(pid: u32) -> bool {
        let Ok(program) = std::env::current_exe() else { return false };
        // The exit code says nothing, because the event normally ends the helper too.
        Command::new(program).args([SEND_BREAK, &pid.to_string()]).creation_flags(super::CREATE_NO_WINDOW).status().is_ok()
    }

    /// Runs in the helper only.
    pub fn send_break(pid: u32) {
        // SAFETY: plain calls without pointers.
        unsafe {
            FreeConsole();
            if AttachConsole(pid) != 0 {
                GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, 0);
            }
        }
    }
}

#[cfg(windows)]
mod job {
    use std::ffi::c_void;
    use std::mem::{size_of, zeroed};
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use std::ptr::null;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    /// Ends the server and its engines even if this app crashes: Windows closes the handle.
    pub struct Job(isize);

    impl Job {
        pub fn adopt(child: &Child) -> Option<Self> {
            // SAFETY: the handles are valid for the calls, and `info` is a plain C struct.
            unsafe {
                let handle = CreateJobObjectW(null(), null());
                if handle.is_null() {
                    return None;
                }
                let job = Job(handle as isize);
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let limited = SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION as *const c_void,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                ) != 0;
                (limited && AssignProcessToJobObject(handle, child.as_raw_handle() as HANDLE) != 0).then_some(job)
            }
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            // SAFETY: this is the only owner of the handle.
            unsafe { CloseHandle(self.0 as HANDLE) };
        }
    }
}

pub struct Captured {
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
}

/// Runs a command to the end, with a time limit and an optional cancel flag.
pub fn run_captured(mut command: Command, limit: Duration, cancel: Option<&AtomicBool>) -> Result<Captured, String> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut process = Managed::spawn(command).map_err(|e| e.to_string())?;
    let out = collect(process.child.stdout.take());
    let err = collect(process.child.stderr.take());
    let deadline = Instant::now() + limit;
    let code = loop {
        if let Some(code) = process.exit_code() {
            break code;
        }
        if cancel.is_some_and(|flag| flag.load(Ordering::Relaxed)) {
            return Err("Cancelled.".into());
        }
        if Instant::now() > deadline {
            return Err(format!("No answer after {} seconds.", limit.as_secs()));
        }
        thread::sleep(Duration::from_millis(50));
    };
    Ok(Captured { code, stdout: out.join().unwrap_or_default(), stderr: err.join().unwrap_or_default() })
}

/// Runs a command without a time limit and hands over each JSON line as it comes. None when it was stopped.
pub fn run_lines(mut command: Command, cancel: &AtomicBool, line: impl Fn(Value) + Send + 'static) -> Result<Option<Captured>, String> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut process = Managed::spawn(command).map_err(|e| e.to_string())?;
    let err = collect(process.child.stderr.take());
    let pipe = process.child.stdout.take();
    let out = thread::spawn(move || {
        let mut last = String::new();
        for text in pipe.into_iter().flat_map(|pipe| BufReader::new(pipe).lines()).map_while(Result::ok) {
            if let Ok(value) = serde_json::from_str(&text) {
                line(value);
            }
            last = text;
        }
        last
    });
    let code = loop {
        if let Some(code) = process.exit_code() {
            break code;
        }
        if cancel.load(Ordering::Relaxed) {
            return Ok(None);
        }
        thread::sleep(Duration::from_millis(100));
    };
    Ok(Some(Captured { code, stdout: out.join().unwrap_or_default(), stderr: err.join().unwrap_or_default() }))
}

fn collect<R: Read + Send + 'static>(pipe: Option<R>) -> thread::JoinHandle<String> {
    thread::spawn(move || {
        let mut bytes = Vec::new();
        if let Some(mut pipe) = pipe {
            let _ = pipe.read_to_end(&mut bytes);
        }
        String::from_utf8_lossy(&bytes).into_owned()
    })
}

// -- finding programs -----------------------------------------------------------------------------

pub fn exe_name(name: &str) -> String {
    if cfg!(windows) { format!("{name}.exe") } else { name.to_string() }
}

/// PATH, plus the usual folders that apps started from a desktop do not get.
fn search_dirs() -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = env::var_os("PATH").map(|p| env::split_paths(&p).collect()).unwrap_or_default();
    let mut extra = vec![config_io::home_dir().join(".local/bin")];
    if cfg!(unix) {
        extra.extend(["/opt/homebrew/bin", "/usr/local/bin"].map(PathBuf::from));
    }
    for dir in extra {
        if !dirs.contains(&dir) {
            dirs.push(dir);
        }
    }
    dirs
}

pub fn which(name: &str) -> Option<PathBuf> {
    let file = exe_name(name);
    search_dirs().into_iter().map(|dir| dir.join(&file)).find(|path| path.is_file())
}

/// `localforge init-opencode` writes its own path there, so it is known once OpenCode is connected.
fn program_in_opencode(text: &str) -> Option<PathBuf> {
    text.split("\"command\"").skip(1).find_map(|part| {
        let list = part.get(part.find('[')?..=part.find(']')?)?;
        let command: Vec<String> = serde_json::from_str(list).ok()?;
        let program = PathBuf::from(command.first()?);
        (command.len() == 2 && command[1] == "mcp" && program.file_stem()? == "localforge").then_some(program)
    })
}

/// The program that OpenCode was connected to, even if it is gone.
pub fn connected_program() -> Option<PathBuf> {
    program_in_opencode(&fs::read_to_string(config_io::opencode_config_path()).ok()?)
}

pub fn find_localforge(settings: &Settings) -> Result<PathBuf, String> {
    if !settings.localforge_path.is_empty() {
        let chosen = PathBuf::from(&settings.localforge_path);
        return if chosen.is_file() {
            Ok(chosen)
        } else {
            Err(format!("The LocalForge program was not found at {}. Choose it again in Settings, under Engines.", chosen.display()))
        };
    }
    let file = exe_name("localforge");
    let beside = env::current_exe().ok().and_then(|exe| Some(exe.parent()?.join(&file)));
    let scripts = if cfg!(windows) { ".venv/Scripts" } else { ".venv/bin" };
    let checkout = config_io::repo_root().into_iter().flat_map(|r| [r.join("dist").join(&file), r.join(scripts).join(&file)]);
    beside
        .into_iter()
        .chain(checkout)
        .find(|path| path.is_file())
        .or_else(|| which("localforge"))
        .or_else(|| {
            let text = std::fs::read_to_string(config_io::opencode_config_path()).ok()?;
            program_in_opencode(&text).filter(|path| path.is_file())
        })
        .ok_or_else(|| "The LocalForge program was not found. Install LocalForge Desktop again, or choose the program in Settings, under Engines.".to_string())
}

/// Folders that must come first in PATH so the engines start with their own libraries.
fn engine_dirs(config: &serde_yaml_ng::Value) -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    for (section, program) in [("basalt", "basalt"), ("llama_server", "llama-server")] {
        let binary = config.get(section).and_then(|s| s.get("binary")).and_then(|b| b.as_str()).unwrap_or(program);
        let path = Path::new(binary);
        if path.is_file() {
            dirs.extend(path.parent().map(Path::to_path_buf));
        } else if cfg!(windows) && binary == program {
            dirs.extend(winget_package_dir(program));
        }
    }
    dirs
}

/// WinGet puts links in PATH that start a program without its DLL folder. Returns the real folder,
/// but only when PATH has nothing better than such a link.
fn winget_package_dir(program: &str) -> Option<PathBuf> {
    let found = which(program)?;
    if !found.parent()?.ends_with("WinGet/Links") {
        return None;
    }
    if let Ok(real) = fs::canonicalize(&found) {
        if real.is_file() && !real.parent()?.ends_with("WinGet/Links") {
            return real.parent().map(plain_path);
        }
    }
    let packages = PathBuf::from(env::var_os("LOCALAPPDATA")?).join("Microsoft/WinGet/Packages");
    let key = program.split('-').next().unwrap_or(program);
    fs::read_dir(packages)
        .ok()?
        .flatten()
        .filter(|entry| entry.file_name().to_string_lossy().to_lowercase().contains(key))
        .find_map(|entry| dir_with(&entry.path(), &exe_name(program), 4))
}

/// `canonicalize` adds a `\\?\` prefix on Windows that not every program accepts.
fn plain_path(path: &Path) -> PathBuf {
    let text = path.to_string_lossy();
    PathBuf::from(text.strip_prefix(r"\\?\").unwrap_or(&text))
}

fn dir_with(dir: &Path, file: &str, depth: u8) -> Option<PathBuf> {
    if dir.join(file).is_file() {
        return Some(dir.to_path_buf());
    }
    if depth == 0 {
        return None;
    }
    fs::read_dir(dir).ok()?.flatten().filter(|e| e.path().is_dir()).find_map(|e| dir_with(&e.path(), file, depth - 1))
}

/// `localforge <subcommand> [--config ...]`, with the engine folders first in PATH.
pub fn localforge_command(settings: &Settings, subcommand: &str, arguments: &[&str]) -> Result<Command, String> {
    let program = find_localforge(settings)?;
    let config = config_io::find_config(settings, Some(&program));
    let root = config_io::read_root(&config)?;
    let paths = env::join_paths(engine_dirs(&root).into_iter().chain(search_dirs())).map_err(|e| e.to_string())?;

    let mut command = Command::new(&program);
    command.arg(subcommand);
    if config.is_file() {
        command.arg("--config").arg(&config);
    }
    command.args(arguments).env("PATH", paths).env("PYTHONUNBUFFERED", "1").env("PYTHONIOENCODING", "utf-8");
    // Not the program folder: Windows would lock it against updates.
    command.current_dir(config.parent().filter(|dir| dir.is_dir()).map(Path::to_path_buf).unwrap_or_else(config_io::home_dir));
    Ok(command)
}

// -- data sent to the window ------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum ServerState {
    #[default]
    Stopped,
    Starting,
    Running,
    Stopping,
    Failed,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Gpu {
    pub name: String,
    pub vendor: String,
    pub total_mib: u64,
    pub used_mib: u64,
    pub free_mib: u64,
    pub compute_cap: f64,
    pub is_blackwell: bool,
    pub unified: bool,
    /// False when the numbers are from the last model load and not from this moment.
    pub live: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Telemetry {
    pub state: ServerState,
    /// A server that was started outside this app. It can be watched but not stopped here.
    pub external: bool,
    pub message: Option<String>,
    pub url: String,
    pub version: Option<String>,
    pub engine: Option<String>,
    pub active_role: Option<String>,
    pub active_model: Option<String>,
    pub max_context: Option<u64>,
    pub inflight: u64,
    pub vram_held: bool,
    pub warnings: Vec<String>,
    pub tier: Option<String>,
    pub gpu: Option<Gpu>,
    pub ram_total_mib: u64,
    pub ram_used_mib: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct LogLine {
    pub id: u64,
    pub source: String,
    pub level: &'static str,
    pub text: String,
}

#[derive(Serialize)]
pub struct Snapshot {
    pub telemetry: Telemetry,
    pub logs: Vec<LogLine>,
}

#[derive(Default)]
struct Logs {
    next_id: u64,
    lines: VecDeque<LogLine>,
}

#[derive(Default)]
struct Inner {
    state: ServerState,
    external: bool,
    message: Option<String>,
    url: String,
    child: Option<Managed>,
    /// Changes with every start and stop, so an old watcher can tell that it is out of date.
    generation: u64,
}

#[derive(Default)]
pub struct Daemon {
    /// Held for a whole start or stop.
    operation: Mutex<()>,
    inner: Mutex<Inner>,
    logs: Mutex<Logs>,
    last: Mutex<Telemetry>,
    doctor_hardware: Mutex<Option<Value>>,
    quitting: AtomicBool,
    opencode_opened: AtomicBool,
}

// -- HTTP -----------------------------------------------------------------------------------------

fn agent(timeout: Duration) -> ureq::Agent {
    // No proxy: the router is always on this computer.
    ureq::Agent::config_builder().timeout_global(Some(timeout)).proxy(None).build().into()
}

enum Probe {
    LocalForge(Value),
    SomethingElse,
    Nothing,
}

fn probe(url: &str) -> Probe {
    match agent(STATUS_TIMEOUT).get(&format!("{url}/v1/localforge/status")).call() {
        Ok(mut reply) => match reply.body_mut().read_json::<Value>() {
            Ok(status) if status.get("version").is_some() => Probe::LocalForge(status),
            _ => Probe::SomethingElse,
        },
        Err(ureq::Error::StatusCode(_)) => Probe::SomethingElse,
        Err(_) => Probe::Nothing,
    }
}

/// Unloads the model through the router's own hand-over, which never cuts off a running answer.
fn unload_model(url: &str, wait_sec: u64, limit: Duration) -> Result<(), String> {
    let post = |path: &str, body: Value| {
        agent(limit).post(&format!("{url}/internal/vram/{path}")).header("x-localforge", "1").send_json(body)
    };
    let mut reply = match post("acquire", json!({ "timeout_sec": wait_sec, "ttl_sec": 30 })) {
        Ok(reply) => reply,
        Err(ureq::Error::StatusCode(409)) => {
            return Err("The model is still writing an answer. Try again when it is done, or stop the server.".into())
        }
        Err(ureq::Error::StatusCode(code)) => return Err(format!("The server refused to free VRAM (error {code}).")),
        Err(_) => return Err("The server did not answer.".into()),
    };
    let token = reply.body_mut().read_json::<Value>().ok().and_then(|v| Some(v.get("token")?.as_str()?.to_string()));
    let token = token.ok_or("The server gave an unexpected answer.")?;
    post("release", json!({ "token": token })).map_err(|_| "The model was unloaded, but the hold on VRAM ends only in 30 seconds.")?;
    Ok(())
}

pub fn free_vram(app: &AppHandle) -> Result<String, String> {
    let url = current_url(app);
    let Probe::LocalForge(status) = probe(&url) else {
        return Err("The server is not running, so it holds no VRAM.".into());
    };
    unload_model(&url, 10, Duration::from_secs(40))?;
    poll(app, true);
    Ok(if status["active_role"].is_null() {
        "No model was loaded. VRAM is already free.".into()
    } else {
        "Model unloaded. It loads again with the next message.".into()
    })
}

fn current_url(app: &AppHandle) -> String {
    let settings = app.state::<SettingsStore>().get();
    let config = config_io::find_config(&settings, find_localforge(&settings).ok().as_deref());
    config_io::router_url(&config_io::read_root(&config).unwrap_or(serde_yaml_ng::Value::Null))
}

// -- start and stop ---------------------------------------------------------------------------------

pub fn start(app: &AppHandle) -> Result<(), String> {
    let daemon = app.state::<Daemon>();
    let _operation = lock(&daemon.operation);
    start_locked(app, &daemon)
}

/// A server that this app started is on.
pub fn is_ours(app: &AppHandle) -> bool {
    lock(&app.state::<Daemon>().inner).child.is_some()
}

pub fn stop(app: &AppHandle) -> Result<(), String> {
    let daemon = app.state::<Daemon>();
    let _operation = lock(&daemon.operation);
    stop_locked(app, &daemon)
}

pub fn restart(app: &AppHandle) -> Result<(), String> {
    let daemon = app.state::<Daemon>();
    let _operation = lock(&daemon.operation);
    stop_locked(app, &daemon)?;
    start_locked(app, &daemon)
}

pub fn quit(app: &AppHandle) {
    let daemon = app.state::<Daemon>();
    if daemon.quitting.swap(true, Ordering::SeqCst) {
        return;
    }
    let app = app.clone();
    thread::spawn(move || {
        if let Some(window) = app.get_webview_window("main") {
            let _ = window.hide();
        }
        let _ = stop(&app);
        app.exit(0);
    });
}

/// Last resort while the process ends. Takes no operation lock and never touches the tray.
pub fn kill_now(app: &AppHandle) {
    let daemon = app.state::<Daemon>();
    daemon.quitting.store(true, Ordering::SeqCst);
    let child = {
        let mut inner = lock(&daemon.inner);
        inner.generation += 1;
        inner.child.take()
    };
    if let Some(mut child) = child {
        child.ask_to_exit(Duration::from_secs(5));
    }
}

fn start_locked(app: &AppHandle, daemon: &Daemon) -> Result<(), String> {
    if daemon.quitting.load(Ordering::SeqCst) {
        return Err("LocalForge is closing.".into());
    }
    if lock(&daemon.inner).child.is_some() {
        return Ok(());
    }
    let url = current_url(app);
    lock(&daemon.inner).url = url.clone();
    match probe(&url) {
        Probe::LocalForge(_) => {
            set_state(app, daemon, ServerState::Running, true, None);
            open_opencode_once(app);
            return Ok(());
        }
        Probe::SomethingElse => {
            let message = format!("Another program already uses {url}. Close it, or change server.port in localforge.yaml.");
            set_state(app, daemon, ServerState::Failed, false, Some(message.clone()));
            return Err(message);
        }
        Probe::Nothing => {}
    }
    match launch(app, daemon) {
        Ok(generation) => {
            publish(app);
            let app = app.clone();
            thread::spawn(move || watch(&app, generation, &url));
            Ok(())
        }
        Err(message) => {
            set_state(app, daemon, ServerState::Failed, false, Some(message.clone()));
            Err(message)
        }
    }
}

fn launch(app: &AppHandle, daemon: &Daemon) -> Result<u64, String> {
    let settings = app.state::<SettingsStore>().get();
    let mut command = localforge_command(&settings, "serve", &[])?;
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let program = command.get_program().to_string_lossy().into_owned();
    let mut managed = Managed::spawn(command).map_err(|e| format!("Cannot start {program}: {e}"))?;
    push_logs(app, "app", vec![format!("INFO starting {program}")]);
    read_lines(app, managed.child.stdout.take());
    read_lines(app, managed.child.stderr.take());

    let mut inner = lock(&daemon.inner);
    inner.generation += 1;
    inner.state = ServerState::Starting;
    inner.external = false;
    inner.message = None;
    inner.child = Some(managed);
    Ok(inner.generation)
}

fn stop_locked(app: &AppHandle, daemon: &Daemon) -> Result<(), String> {
    let (child, external) = {
        let mut inner = lock(&daemon.inner);
        let child = inner.child.take();
        if child.is_some() {
            inner.generation += 1;
            inner.state = ServerState::Stopping;
            inner.message = None;
        }
        (child, inner.external)
    };
    let Some(mut child) = child else {
        if external {
            return Err("This server was started outside LocalForge Desktop. Stop it where it was started.".into());
        }
        set_state(app, daemon, ServerState::Stopped, false, None);
        return Ok(());
    };
    publish(app);
    // The server waits for running answers, so do not wait long when there is one.
    let busy = lock(&daemon.last).inflight > 0;
    child.ask_to_exit(Duration::from_secs(if busy { 3 } else { 15 }));
    drop(child);
    push_logs(app, "app", vec!["INFO server stopped".into()]);
    set_state(app, daemon, ServerState::Stopped, false, None);
    Ok(())
}

/// Follows one started process until it is ready, stopped or gone.
fn watch(app: &AppHandle, generation: u64, url: &str) {
    let daemon = app.state::<Daemon>();
    let started = Instant::now();
    let mut ready = false;
    let mut slow = false;
    loop {
        thread::sleep(Duration::from_millis(if ready { 700 } else { 300 }));
        let exit = {
            let mut inner = lock(&daemon.inner);
            if inner.generation != generation {
                return;
            }
            let Some(child) = inner.child.as_mut() else { return };
            child.exit_code()
        };
        if let Some(code) = exit {
            // The last lines may still be on their way through the pipe.
            thread::sleep(Duration::from_millis(300));
            let reason = last_problem(&daemon).unwrap_or_else(|| format!("It ended with code {code}."));
            let gone = {
                let mut inner = lock(&daemon.inner);
                if inner.generation != generation {
                    return;
                }
                inner.state = ServerState::Failed;
                inner.message = Some(format!("The server stopped. {reason}"));
                inner.child.take()
            };
            drop(gone);
            publish(app);
            return;
        }
        if ready {
            continue;
        }
        if matches!(probe(url), Probe::LocalForge(_)) {
            ready = true;
            if update(&daemon, generation, ServerState::Running, None) {
                publish(app);
                open_opencode_once(app);
            }
        } else if !slow && started.elapsed() > Duration::from_secs(45) {
            slow = true;
            let note = "This takes longer than usual. The Logs page shows what LocalForge is doing.".to_string();
            if update(&daemon, generation, ServerState::Starting, Some(note)) {
                publish(app);
            }
        }
    }
}

fn update(daemon: &Daemon, generation: u64, state: ServerState, message: Option<String>) -> bool {
    let mut inner = lock(&daemon.inner);
    let current = inner.generation == generation;
    if current {
        inner.state = state;
        inner.message = message;
    }
    current
}

fn set_state(app: &AppHandle, daemon: &Daemon, state: ServerState, external: bool, message: Option<String>) {
    {
        let mut inner = lock(&daemon.inner);
        inner.state = state;
        inner.external = external;
        inner.message = message;
    }
    publish(app);
}

fn open_opencode_once(app: &AppHandle) {
    let daemon = app.state::<Daemon>();
    if !app.state::<SettingsStore>().get().auto_launch_opencode || daemon.opencode_opened.swap(true, Ordering::SeqCst) {
        return;
    }
    if let Err(message) = opencode::open_desktop() {
        push_logs(app, "app", vec![format!("WARNING {message}")]);
    }
}

// -- logs -------------------------------------------------------------------------------------------

fn read_lines<R: Read + Send + 'static>(app: &AppHandle, pipe: Option<R>) {
    let Some(pipe) = pipe else { return };
    let app = app.clone();
    thread::spawn(move || {
        let mut reader = BufReader::new(pipe);
        let mut line = Vec::new();
        while reader.read_until(b'\n', &mut line).is_ok_and(|count| count > 0) {
            push_logs(&app, "server", vec![String::from_utf8_lossy(&line).into_owned()]);
            line.clear();
        }
    });
}

fn push_logs(app: &AppHandle, source: &str, texts: Vec<String>) {
    let daemon = app.state::<Daemon>();
    let fresh: Vec<LogLine> = {
        let mut logs = lock(&daemon.logs);
        let fresh: Vec<LogLine> = texts
            .iter()
            .map(|text| clean_line(text))
            .filter(|text| !text.is_empty())
            .map(|text| {
                logs.next_id += 1;
                LogLine { id: logs.next_id, source: source.to_string(), level: level_of(&text), text }
            })
            .collect();
        logs.lines.extend(fresh.iter().cloned());
        let excess = logs.lines.len().saturating_sub(MAX_LOG_LINES);
        logs.lines.drain(..excess);
        fresh
    };
    if !fresh.is_empty() {
        let _ = app.emit("logs", fresh);
    }
}

/// Removes colour codes and the line end.
fn clean_line(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.trim_end().chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\u{1b}' {
            if chars.next_if_eq(&'[').is_some() {
                while chars.next().is_some_and(|c| !c.is_ascii_alphabetic()) {}
            }
        } else if c == '\t' || !c.is_control() {
            out.push(c);
        }
    }
    out
}

fn level_of(text: &str) -> &'static str {
    let first = text.split_whitespace().next().unwrap_or("").trim_end_matches(':');
    // llama-server writes lines such as "0.00.123.456 E message".
    let second = text.split_whitespace().nth(1).unwrap_or("");
    let stamped = first.starts_with(|c: char| c.is_ascii_digit());
    match first.to_ascii_uppercase().as_str() {
        "ERROR" | "CRITICAL" | "FATAL" | "TRACEBACK" => return "ERROR",
        "WARNING" | "WARN" => return "WARN",
        "INFO" | "DEBUG" => return "INFO",
        _ => {}
    }
    if stamped && second == "E" {
        return "ERROR";
    }
    if stamped && second == "W" {
        return "WARN";
    }
    let lower = text.to_ascii_lowercase();
    if lower.contains("error:") || lower.contains("exception:") || lower.contains("failed to ") {
        "ERROR"
    } else if lower.contains("warning:") {
        "WARN"
    } else {
        "INFO"
    }
}

fn last_problem(daemon: &Daemon) -> Option<String> {
    let logs = lock(&daemon.logs);
    let server = || logs.lines.iter().rev().take_while(|l| l.source != "app").filter(|l| l.source == "server");
    let line = server().find(|l| l.level == "ERROR").or_else(|| server().next())?;
    Some(line.text.trim_start_matches("error: ").trim_start_matches("ERROR: ").to_string())
}

pub fn clear_logs(app: &AppHandle) {
    lock(&app.state::<Daemon>().logs).lines.clear();
}

struct Tail {
    offset: u64,
    partial: Vec<u8>,
}

/// Follows the engine logs that the backend writes to `~/.localforge/logs`.
pub fn follow_engine_logs(app: &AppHandle) {
    let folder = config_io::home_dir().join(".localforge").join("logs");
    let mut tails: HashMap<PathBuf, Tail> = HashMap::new();
    let mut first_scan = true;
    loop {
        for entry in fs::read_dir(&folder).into_iter().flatten().flatten() {
            let path = entry.path();
            let Ok(info) = entry.metadata() else { continue };
            if path.extension().is_none_or(|ext| ext != "log") {
                continue;
            }
            let tail = tails.entry(path.clone()).or_insert_with(|| {
                let recent = info.modified().ok().and_then(|t| SystemTime::now().duration_since(t).ok());
                let recent = recent.is_some_and(|age| age < Duration::from_secs(600));
                let skip = if first_scan { info.len().saturating_sub(if recent { 8192 } else { 0 }) } else { 0 };
                Tail { offset: skip, partial: Vec::new() }
            });
            if let Ok(lines) = read_new_lines(&path, tail) {
                if !lines.is_empty() {
                    let name = path.file_stem().unwrap_or_default().to_string_lossy().into_owned();
                    push_logs(app, &name, lines);
                }
            }
        }
        first_scan = false;
        thread::sleep(Duration::from_millis(700));
    }
}

fn read_new_lines(path: &Path, tail: &mut Tail) -> io::Result<Vec<String>> {
    let mut file = fs::File::open(path)?;
    // Not the folder entry: Windows updates the size there late.
    let length = file.metadata()?.len();
    if length < tail.offset {
        // The engine was started again and began a new log.
        tail.offset = 0;
        tail.partial.clear();
    }
    if length == tail.offset {
        return Ok(Vec::new());
    }
    file.seek(SeekFrom::Start(tail.offset))?;
    let mut bytes = Vec::new();
    let count = file.take(256 * 1024).read_to_end(&mut bytes)?;
    tail.offset += count as u64;
    tail.partial.extend(bytes);
    let Some(end) = tail.partial.iter().rposition(|b| *b == b'\n') else { return Ok(Vec::new()) };
    let rest = tail.partial.split_off(end + 1);
    let whole = std::mem::replace(&mut tail.partial, rest);
    Ok(String::from_utf8_lossy(&whole).lines().map(str::to_string).collect())
}

// -- telemetry ----------------------------------------------------------------------------------------

/// Polls for as long as the app runs: every 2 s while the window is visible, otherwise every 5 s.
pub fn poll_forever(app: &AppHandle) {
    let mut last = Instant::now();
    let mut was_visible = false;
    loop {
        let visible = app
            .get_webview_window("main")
            .is_some_and(|w| w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false));
        let due = last.elapsed() >= Duration::from_secs(if visible { 2 } else { 5 });
        if due || (visible && !was_visible) {
            last = Instant::now();
            poll(app, visible);
        }
        was_visible = visible;
        thread::sleep(Duration::from_millis(500));
    }
}

fn poll(app: &AppHandle, with_hardware: bool) {
    let daemon = app.state::<Daemon>();
    let (owned, generation) = {
        let inner = lock(&daemon.inner);
        (inner.child.is_some(), inner.generation)
    };
    let url = if owned { lock(&daemon.inner).url.clone() } else { current_url(app) };
    let status = match probe(&url) {
        Probe::LocalForge(status) => Some(status),
        _ => None,
    };
    // Notice a server that somebody else started or stopped, but never during our own start or stop.
    if let Ok(_operation) = daemon.operation.try_lock() {
        let mut inner = lock(&daemon.inner);
        inner.url = url.clone();
        // The answer is out of date if a start or stop came in between.
        if inner.child.is_none() && inner.generation == generation {
            match (&status, inner.external) {
                (Some(_), false) => {
                    inner.external = true;
                    inner.state = ServerState::Running;
                    inner.message = None;
                }
                (None, true) => {
                    inner.external = false;
                    inner.state = ServerState::Stopped;
                }
                _ => {}
            }
        }
    }

    let mut next = lock(&daemon.last).clone();
    apply_status(&mut next, status.as_ref());
    if with_hardware {
        if let Ok(mut memory) = sysinfo::System::new() {
            memory.refresh_memory();
            next.ram_total_mib = memory.total_memory() / (1024 * 1024);
            next.ram_used_mib = next.ram_total_mib.saturating_sub(memory.available_memory() / (1024 * 1024));
        }
        next.gpu = nvidia_gpu()
            .or_else(|| gpu_from_profile(status.as_ref()?.get("hardware")?))
            .or_else(|| gpu_from_profile(lock(&daemon.doctor_hardware).as_ref()?));
    }
    // The backend picks the tier while no model is loaded, so use what it saw at that moment.
    let at_load = status.as_ref().and_then(|s| s["hardware"]["free_mib"].as_u64());
    next.tier = at_load.or_else(|| next.gpu.as_ref().map(|g| g.free_mib)).map(|free| tier_for(free).to_string());
    *lock(&daemon.last) = next;
    publish(app);
}

fn apply_status(next: &mut Telemetry, status: Option<&Value>) {
    let empty = Value::Null;
    let status = status.unwrap_or(&empty);
    let text = |key: &str| status[key].as_str().map(str::to_string);
    next.version = text("version");
    next.engine = text("engine");
    next.active_role = text("active_role");
    next.active_model = text("active_model");
    next.max_context = status["max_context"].as_u64();
    next.inflight = status["inflight"].as_u64().unwrap_or(0);
    next.vram_held = status["vram_held_by_studio"].as_bool().unwrap_or(false);
    next.warnings =
        status["warnings"].as_array().into_iter().flatten().filter_map(|w| w.as_str().map(str::to_string)).collect();
}

pub fn remember_hardware(app: &AppHandle, report: &Value) {
    *lock(&app.state::<Daemon>().doctor_hardware) = report.get("hardware").cloned();
}

fn telemetry(daemon: &Daemon) -> Telemetry {
    let mut current = lock(&daemon.last).clone();
    let inner = lock(&daemon.inner);
    current.state = inner.state;
    current.external = inner.external;
    current.message = inner.message.clone();
    current.url = inner.url.clone();
    if inner.state != ServerState::Running {
        apply_status(&mut current, None);
    }
    current
}

/// Sends the current state to the window and the tray.
fn publish(app: &AppHandle) {
    let daemon = app.state::<Daemon>();
    let current = telemetry(&daemon);
    let _ = app.emit("telemetry", &current);
    if !daemon.quitting.load(Ordering::SeqCst) {
        tray::refresh(app, &current);
    }
}

pub fn current(app: &AppHandle) -> Telemetry {
    telemetry(&app.state::<Daemon>())
}

pub fn snapshot(app: &AppHandle) -> Snapshot {
    let daemon = app.state::<Daemon>();
    let logs = lock(&daemon.logs).lines.iter().cloned().collect();
    Snapshot { telemetry: telemetry(&daemon), logs }
}

/// The same limits as `compute_budget` in the backend's hardware.py.
fn tier_for(free_mib: u64) -> &'static str {
    match free_mib {
        18000.. => "high",
        10000.. => "standard",
        6500.. => "compact",
        _ => "minimal",
    }
}

fn nvidia_gpu() -> Option<Gpu> {
    let mut command = Command::new(which("nvidia-smi")?);
    command.args([
        "--query-gpu=name,memory.total,memory.used,memory.free,compute_cap",
        "--format=csv,noheader,nounits",
    ]);
    let done = run_captured(command, Duration::from_secs(5), None).ok()?;
    parse_nvidia(&done.stdout)
}

pub fn has_live_gpu_numbers() -> bool {
    nvidia_gpu().is_some()
}

/// The card with the most memory, which is also the one the backend uses.
fn parse_nvidia(text: &str) -> Option<Gpu> {
    text.lines()
        .filter_map(|line| {
            // From the right, because a product name may contain a comma.
            let fields: Vec<&str> = line.rsplitn(5, ',').map(str::trim).collect();
            let [cap, free, used, total, name] = fields[..] else { return None };
            let compute_cap = cap.parse().unwrap_or(0.0);
            Some(Gpu {
                name: name.to_string(),
                vendor: "nvidia".into(),
                total_mib: total.parse().ok()?,
                used_mib: used.parse().ok()?,
                free_mib: free.parse().ok()?,
                compute_cap,
                is_blackwell: compute_cap >= 12.0,
                unified: false,
                live: true,
            })
        })
        .reduce(|best, card| if card.total_mib > best.total_mib { card } else { best })
}

fn gpu_from_profile(profile: &Value) -> Option<Gpu> {
    if !profile["gpu_available"].as_bool()? {
        return None;
    }
    let number = |key: &str| profile[key].as_u64().unwrap_or(0);
    Some(Gpu {
        name: profile["name"].as_str().unwrap_or("GPU").to_string(),
        vendor: profile["vendor"].as_str().unwrap_or("").to_string(),
        total_mib: number("total_mib"),
        used_mib: number("used_mib"),
        free_mib: number("free_mib"),
        compute_cap: profile["compute_cap"].as_f64().unwrap_or(0.0),
        is_blackwell: profile["is_blackwell"].as_bool().unwrap_or(false),
        unified: profile["unified_memory"].as_bool().unwrap_or(false),
        live: false,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_the_program_in_the_opencode_config() {
        let text = r#"{ // mine
          "mcp": {"servers": {"x": {"command": ["node", "mcp"]}, "localforge": {"command": ["/opt/lf/localforge", "mcp"]}}}}"#;
        assert_eq!(program_in_opencode(text), Some(PathBuf::from("/opt/lf/localforge")));
        assert_eq!(program_in_opencode(r#"{"command": ["python", "-m", "localforge.cli", "mcp"]}"#), None);
        assert_eq!(program_in_opencode("\"command\" ] ["), None);
    }

    #[test]
    fn reads_nvidia_rows() {
        let gpu = parse_nvidia("Small, 8192, 1, 8191, 8.9\nBig, Edition, 16311, 15384, 600, 12.0\n").unwrap();
        assert_eq!((gpu.name.as_str(), gpu.total_mib, gpu.free_mib), ("Big, Edition", 16311, 600));
        assert!(gpu.is_blackwell && gpu.live);
        assert!(parse_nvidia("NVIDIA-SMI has failed").is_none());
    }

    #[test]
    fn tiers_match_the_backend() {
        assert_eq!([18000, 17999, 9999, 6499].map(tier_for), ["high", "standard", "compact", "minimal"]);
    }

    #[test]
    fn log_lines_are_cleaned_and_graded() {
        assert_eq!(clean_line("\u{1b}[31mERROR: no\u{1b}[0m\r\n"), "ERROR: no");
        for (text, level) in [
            ("INFO localforge.engines: starting llama-server", "INFO"),
            ("WARNING localforge.engines: slow", "WARN"),
            ("error: config file not found", "ERROR"),
            ("0.01.234.567 E common_init: failed", "ERROR"),
            ("0.01.234.567 W using CPU", "WARN"),
            ("LocalForge 0.1.0 on http://127.0.0.1:8080/v1", "INFO"),
        ] {
            assert_eq!(level_of(text), level, "{text}");
        }
    }

    #[test]
    fn follows_a_log_that_grows_and_restarts() {
        let path = env::temp_dir().join(format!("localforge-desktop-tail-{}.log", std::process::id()));
        let mut tail = Tail { offset: 0, partial: Vec::new() };
        fs::write(&path, "one\ntw").unwrap();
        assert_eq!(read_new_lines(&path, &mut tail).unwrap(), ["one"]);
        fs::write(&path, "one\ntwo\n").unwrap();
        assert_eq!(read_new_lines(&path, &mut tail).unwrap(), ["two"]);
        fs::write(&path, "new\n").unwrap();
        assert_eq!(read_new_lines(&path, &mut tail).unwrap(), ["new"]);
        fs::remove_file(path).unwrap();
    }

    #[test]
    fn status_without_a_server_clears_the_old_values() {
        let mut telemetry = Telemetry::default();
        apply_status(&mut telemetry, Some(&json!({"version": "1", "engine": "basalt", "active_role": "builder", "inflight": 2})));
        assert_eq!((telemetry.engine.as_deref(), telemetry.inflight), (Some("basalt"), 2));
        apply_status(&mut telemetry, None);
        assert_eq!((telemetry.engine, telemetry.inflight), (None, 0));
    }

    #[test]
    fn a_command_can_time_out_and_be_cancelled() {
        let sleeper = || {
            let mut command = Command::new(if cfg!(windows) { "ping" } else { "sleep" });
            command.args(if cfg!(windows) { vec!["-n", "30", "127.0.0.1"] } else { vec!["30"] });
            command
        };
        let started = Instant::now();
        assert!(run_captured(sleeper(), Duration::from_millis(300), None).is_err());
        let cancel = AtomicBool::new(true);
        assert_eq!(run_captured(sleeper(), Duration::from_secs(20), Some(&cancel)).err().unwrap(), "Cancelled.");
        assert!(started.elapsed() < Duration::from_secs(10));
    }
}
