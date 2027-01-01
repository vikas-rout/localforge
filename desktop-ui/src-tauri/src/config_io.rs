//! Reads and writes `localforge.yaml` and the app's own `settings.json`.

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_yaml_ng::{Mapping, Value};

/// The backend refuses any other name under `models`.
pub const ROLES: [&str; 2] = ["planner", "builder"];
const ENGINES: [&str; 3] = ["auto", "basalt", "llama-server"];
const EFFORTS: [&str; 4] = ["low", "medium", "high", "xhigh"];
const DEFAULT_RESERVE_MIB: u32 = 1024;
const KEPT_BACKUPS: usize = 5;

/// Built from the repository's `presets/` folder, so installed apps have them too.
const PRESETS: [(&str, &str); 8] = [
    ("8gb-universal", include_str!("../../../presets/8gb-universal.yaml")),
    ("12gb-universal", include_str!("../../../presets/12gb-universal.yaml")),
    ("16gb-universal", include_str!("../../../presets/16gb-universal.yaml")),
    ("16gb-blackwell", include_str!("../../../presets/16gb-blackwell.yaml")),
    ("24gb-universal", include_str!("../../../presets/24gb-universal.yaml")),
    ("macbook-neo", include_str!("../../../presets/macbook-neo.yaml")),
    ("mac-mini", include_str!("../../../presets/mac-mini.yaml")),
    ("apple-silicon", include_str!("../../../presets/apple-silicon.yaml")),
];

// -- app settings -------------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Settings {
    /// Empty means "find it automatically".
    pub localforge_path: String,
    pub config_path: String,
    pub start_minimized: bool,
    pub auto_start_server: bool,
    pub auto_launch_opencode: bool,
    pub close_to_tray: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            localforge_path: String::new(),
            config_path: String::new(),
            start_minimized: true,
            auto_start_server: true,
            auto_launch_opencode: false,
            close_to_tray: true,
        }
    }
}

/// A missing or damaged file gives the defaults.
pub fn load_settings(path: &Path) -> Settings {
    fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or_default()
}

pub fn store_settings(path: &Path, settings: &Settings) -> Result<(), String> {
    let text = serde_json::to_string_pretty(settings).map_err(|e| e.to_string())?;
    write_atomic(path, &text)
}

// -- paths --------------------------------------------------------------------------------------

pub fn home_dir() -> PathBuf {
    let name = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
    env::var_os(name).map(PathBuf::from).unwrap_or_default()
}

/// `~/.config` on every OS, the same as the backend and OpenCode.
fn config_home() -> PathBuf {
    env::var_os("XDG_CONFIG_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home_dir().join(".config"))
}

pub fn opencode_config_path() -> PathBuf {
    config_home().join("opencode").join("opencode.jsonc")
}

/// The source checkout this app was built in, if it still runs from there.
pub fn repo_root() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?;
    exe.ancestors()
        .find(|dir| dir.join("localforge.spec").is_file() && dir.join("src/localforge").is_dir())
        .map(Path::to_path_buf)
}

/// The config the server will use. The file may not exist yet.
pub fn find_config(settings: &Settings, localforge: Option<&Path>) -> PathBuf {
    if !settings.config_path.is_empty() {
        return PathBuf::from(&settings.config_path);
    }
    if let Some(chosen) = env::var_os("LOCALFORGE_CONFIG").filter(|v| !v.is_empty()) {
        return PathBuf::from(chosen);
    }
    let beside = localforge.and_then(Path::parent);
    [beside.map(Path::to_path_buf), beside.and_then(Path::parent).map(Path::to_path_buf), repo_root()]
        .into_iter()
        .flatten()
        .map(|dir| dir.join("localforge.yaml"))
        .find(|path| path.is_file())
        .unwrap_or_else(|| config_home().join("localforge").join("localforge.yaml"))
}

pub fn normalize_path(value: &str, windows: bool) -> String {
    let value = value.trim();
    if windows {
        value.replace('\\', "/")
    } else {
        value.to_string()
    }
}

// -- the form shown in the app --------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelForm {
    pub engine: String,
    pub path: String,
    pub fallback_path: String,
    pub max_context: u32,
    pub is_moe: bool,
    pub temperature: f64,
    /// Empty means the model's own default.
    #[serde(default)]
    pub reasoning_effort: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ConfigForm {
    pub basalt_binary: String,
    pub llama_binary: String,
    pub min_reserve_mib: u32,
    /// Empty means "the folder of the current models".
    #[serde(default)]
    pub models_dir: String,
    pub models: BTreeMap<String, ModelForm>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Preset {
    pub name: String,
    pub description: String,
    pub form: ConfigForm,
}

pub fn parse_root(text: &str) -> Result<Value, String> {
    let root: Value =
        serde_yaml_ng::from_str(text.trim_start_matches('\u{feff}')).map_err(|e| format!("The config file is not valid YAML: {e}"))?;
    match root {
        Value::Null => Ok(Value::Mapping(Mapping::new())),
        Value::Mapping(_) => Ok(root),
        _ => Err("The config file must start with named settings, such as \"models:\".".into()),
    }
}

/// A missing file is an empty config.
pub fn read_root(path: &Path) -> Result<Value, String> {
    if !path.exists() {
        return Ok(Value::Mapping(Mapping::new()));
    }
    let text = fs::read_to_string(path).map_err(|e| format!("Cannot read {}: {e}", path.display()))?;
    parse_root(&text)
}

fn text_at(map: Option<&Value>, key: &str) -> Option<String> {
    map?.get(key)?.as_str().map(str::to_string)
}

pub fn form_from_root(root: &Value) -> ConfigForm {
    let mut models = BTreeMap::new();
    for role in ROLES {
        let Some(model) = root.get("models").and_then(|m| m.get(role)) else { continue };
        let planner = role == "planner";
        let some = Some(model);
        models.insert(
            role.to_string(),
            ModelForm {
                engine: text_at(some, "engine").unwrap_or_else(|| "auto".into()),
                path: text_at(some, "path").unwrap_or_default(),
                fallback_path: text_at(some, "fallback_path").unwrap_or_default(),
                max_context: number_at(some, "max_context").unwrap_or(if planner { 65536 } else { 131072 }),
                is_moe: model.get("is_moe").and_then(Value::as_bool).unwrap_or(false),
                temperature: model.get("temperature").and_then(Value::as_f64).unwrap_or(0.6),
                reasoning_effort: text_at(some, "reasoning_effort").unwrap_or_default(),
            },
        );
    }
    ConfigForm {
        basalt_binary: text_at(root.get("basalt"), "binary").unwrap_or_else(|| "basalt".into()),
        llama_binary: text_at(root.get("llama_server"), "binary").unwrap_or_else(|| "llama-server".into()),
        min_reserve_mib: number_at(root.get("hardware"), "min_reserve_mib").unwrap_or(DEFAULT_RESERVE_MIB),
        models_dir: text_at(Some(root), "models_dir").unwrap_or_default(),
        models,
    }
}

fn number_at(map: Option<&Value>, key: &str) -> Option<u32> {
    map?.get(key)?.as_u64().and_then(|n| u32::try_from(n).ok())
}

fn validate(form: &ConfigForm) -> Result<(), String> {
    for (role, model) in &form.models {
        if !ROLES.contains(&role.as_str()) {
            return Err(format!("LocalForge has no \"{role}\" model. It uses: {}.", ROLES.join(" and ")));
        }
        if !ENGINES.contains(&model.engine.as_str()) {
            return Err(format!("{role}: unknown engine \"{}\".", model.engine));
        }
        if model.max_context < 1024 {
            return Err(format!("{role}: the context must be at least 1024."));
        }
        if !model.reasoning_effort.is_empty() && !EFFORTS.contains(&model.reasoning_effort.as_str()) {
            return Err(format!("{role}: unknown thinking level \"{}\".", model.reasoning_effort));
        }
        if !(0.0..=2.0).contains(&model.temperature) {
            return Err(format!("{role}: the temperature must be between 0 and 2."));
        }
    }
    Ok(())
}

/// The mapping under `key`, created when it is missing or empty.
fn section<'a>(parent: &'a mut Mapping, key: &str) -> Result<&'a mut Mapping, String> {
    if parent.get(key).is_none_or(Value::is_null) {
        parent.insert(Value::from(key), Value::Mapping(Mapping::new()));
    }
    parent
        .get_mut(key)
        .and_then(Value::as_mapping_mut)
        .ok_or_else(|| format!("\"{key}\" in the config file must hold named settings."))
}

/// Writes a value, or leaves the key out while it only repeats the default.
fn set_or_default(root: &mut Mapping, name: &str, key: &str, value: Value, default: Value) -> Result<(), String> {
    let present = root.get(name).and_then(|s| s.get(key)).is_some();
    if value == default && !present {
        return Ok(());
    }
    section(root, name)?.insert(Value::from(key), value);
    Ok(())
}

/// Puts the form into the document and keeps every setting the form does not show.
pub fn apply_form(root: &mut Value, form: &ConfigForm) -> Result<(), String> {
    validate(form)?;
    let root = root.as_mapping_mut().ok_or("The config file must hold named settings.")?;
    for (name, binary, default) in
        [("basalt", &form.basalt_binary, "basalt"), ("llama_server", &form.llama_binary, "llama-server")]
    {
        let binary = normalize_path(binary, cfg!(windows));
        let binary = if binary.is_empty() { default.to_string() } else { binary };
        set_or_default(root, name, "binary", Value::from(binary), Value::from(default))?;
    }
    set_or_default(
        root,
        "hardware",
        "min_reserve_mib",
        Value::from(form.min_reserve_mib),
        Value::from(DEFAULT_RESERVE_MIB),
    )?;

    let folder = normalize_path(&form.models_dir, cfg!(windows));
    if folder.is_empty() {
        root.remove("models_dir");
    } else {
        root.insert(Value::from("models_dir"), Value::from(folder));
    }

    let models = section(root, "models")?;
    for role in ROLES {
        let Some(model) = form.models.get(role) else {
            models.remove(role);
            continue;
        };
        let entry = section(models, role)?;
        entry.insert(Value::from("engine"), Value::from(model.engine.as_str()));
        for (key, path) in [("path", &model.path), ("fallback_path", &model.fallback_path)] {
            let path = normalize_path(path, cfg!(windows));
            if path.is_empty() {
                entry.remove(key);
            } else {
                entry.insert(Value::from(key), Value::from(path));
            }
        }
        entry.insert(Value::from("max_context"), Value::from(model.max_context));
        entry.insert(Value::from("is_moe"), Value::from(model.is_moe));
        entry.insert(Value::from("temperature"), Value::from(model.temperature));
        if model.reasoning_effort.is_empty() {
            entry.remove("reasoning_effort");
        } else {
            entry.insert(Value::from("reasoning_effort"), Value::from(model.reasoning_effort.as_str()));
        }
    }
    Ok(())
}

/// Saves the form. The previous file is kept as `localforge.yaml.<seconds>.bak`.
pub fn save_form(path: &Path, form: &ConfigForm) -> Result<(), String> {
    let before = if path.exists() {
        Some(fs::read_to_string(path).map_err(|e| format!("Cannot read {}: {e}", path.display()))?)
    } else {
        None
    };
    let old = before.as_deref().map_or_else(|| Ok(Value::Mapping(Mapping::new())), parse_root)?;
    let mut root = old.clone();
    apply_form(&mut root, form)?;
    if before.is_some() && root == old {
        return Ok(());
    }
    let header: String = before
        .as_deref()
        .unwrap_or("")
        .trim_start_matches('\u{feff}')
        .lines()
        .take_while(|line| line.starts_with('#'))
        .map(|line| format!("{line}\n"))
        .collect();
    let body = serde_yaml_ng::to_string(&root).map_err(|e| e.to_string())?;
    let text = format!("{header}{body}");
    if parse_root(&text)? != root {
        return Err("The new config could not be checked, so nothing was saved.".into());
    }
    if before.is_some() {
        backup(path)?;
    }
    write_atomic(path, &text)
}

fn backup(path: &Path) -> Result<(), String> {
    let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
    let target = path.with_file_name(format!("{name}.{stamp}.bak"));
    fs::copy(path, &target).map_err(|e| format!("Cannot back up {}: {e}", path.display()))?;

    // Only files with this exact name pattern were made here; any other .bak belongs to the user.
    let Some(folder) = path.parent() else { return Ok(()) };
    let mut stamps: Vec<u64> = fs::read_dir(folder)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|entry| {
            let file = entry.file_name().to_string_lossy().into_owned();
            let digits = file.strip_prefix(&format!("{name}."))?.strip_suffix(".bak")?;
            (digits.len() == 10).then(|| digits.parse().ok()).flatten()
        })
        .collect();
    stamps.sort_unstable();
    for old in stamps.iter().rev().skip(KEPT_BACKUPS) {
        let _ = fs::remove_file(folder.join(format!("{name}.{old}.bak")));
    }
    Ok(())
}

/// Writes a neighbouring file first, so a crash never leaves half a file.
pub fn write_atomic(path: &Path, text: &str) -> Result<(), String> {
    let path = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let fail = |e: std::io::Error| format!("Cannot write {}: {e}", path.display());
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder).map_err(fail)?;
    }
    let mut part = path.clone().into_os_string();
    part.push(".part");
    let part = PathBuf::from(part);
    let written = fs::File::create(&part).and_then(|mut file| {
        file.write_all(text.as_bytes())?;
        file.sync_all()
    });
    written.and_then(|()| fs::rename(&part, &path)).map_err(|e| {
        let _ = fs::remove_file(&part);
        fail(e)
    })
}

pub fn list_presets() -> Vec<Preset> {
    let mut found: BTreeMap<String, String> = BTreeMap::new();
    // Presets added to a source checkout show up without a rebuild.
    let folder = repo_root().map(|root| root.join("presets"));
    for entry in folder.and_then(|dir| fs::read_dir(dir).ok()).into_iter().flatten().flatten() {
        let path = entry.path();
        if path.extension().is_some_and(|ext| ext == "yaml") {
            if let (Some(stem), Ok(text)) = (path.file_stem(), fs::read_to_string(&path)) {
                found.insert(stem.to_string_lossy().into_owned(), text);
            }
        }
    }
    let mut ordered: Vec<(String, String)> = PRESETS
        .iter()
        .map(|(name, text)| (name.to_string(), found.remove(*name).unwrap_or_else(|| text.to_string())))
        .collect();
    ordered.extend(found);
    ordered
        .into_iter()
        .filter_map(|(name, text)| {
            let form = form_from_root(&parse_root(&text).ok()?);
            let description = text.lines().next().unwrap_or("").trim_start_matches(['#', ' ']).to_string();
            Some(Preset { name, description, form })
        })
        .collect()
}

/// Address of the router, from the config file and the same variables the backend reads.
pub fn router_url(root: &Value) -> String {
    let variable = |name: &str| env::var(name).ok().filter(|v| !v.is_empty());
    let server = root.get("server");
    let host = variable("LOCALFORGE_HOST").or_else(|| text_at(server, "host")).unwrap_or_else(|| "127.0.0.1".into());
    let port = variable("LOCALFORGE_PORT")
        .and_then(|v| v.parse().ok())
        .or_else(|| number_at(server, "port"))
        .unwrap_or(8080);
    join_url(&host, port)
}

fn join_url(host: &str, port: u32) -> String {
    match host {
        "0.0.0.0" | "::" => format!("http://127.0.0.1:{port}"),
        host if host.contains(':') => format!("http://[{host}]:{port}"),
        host => format!("http://{host}:{port}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE: &str = "# my notes\nserver:\n  port: 9000\nmodels:\n  planner:\n    engine: llama-server\n    path: \"C:/m/p.gguf\"\n    max_context: 32768\n    temperature: 0.3\n    mmproj: C:/m/v.gguf\nstudio:\n  variables:\n    CHECKPOINT: a.safetensors\n";

    fn scratch(name: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!("localforge-desktop-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn saving_keeps_unknown_settings_header_and_backup() {
        let dir = scratch("save");
        let path = dir.join("localforge.yaml");
        fs::write(&path, SAMPLE).unwrap();
        fs::write(dir.join("localforge.yaml.bak"), "mine").unwrap();

        let mut form = form_from_root(&parse_root(SAMPLE).unwrap());
        form.models.get_mut("planner").unwrap().temperature = 0.5;
        form.models.get_mut("planner").unwrap().reasoning_effort = "high".into();
        form.models_dir = "/big/models".into();
        form.llama_binary = "/opt/llama/llama-server".into();
        save_form(&path, &form).unwrap();

        let text = fs::read_to_string(&path).unwrap();
        assert!(text.starts_with("# my notes\n"));
        let root = parse_root(&text).unwrap();
        assert_eq!(root["server"]["port"], Value::from(9000));
        assert_eq!(root["models"]["planner"]["mmproj"], Value::from("C:/m/v.gguf"));
        assert_eq!(root["studio"]["variables"]["CHECKPOINT"], Value::from("a.safetensors"));
        assert!(root.get("basalt").is_none(), "defaults are not written");
        assert_eq!(form_from_root(&root), form);

        assert_eq!(fs::read_to_string(dir.join("localforge.yaml.bak")).unwrap(), "mine");
        let count = || fs::read_dir(&dir).unwrap().count();
        assert_eq!(count(), 3);
        save_form(&path, &form).unwrap();
        assert_eq!(count(), 3, "saving without a change writes nothing");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn creates_a_missing_file_and_rejects_bad_input() {
        let dir = scratch("new");
        let path = dir.join("deep/localforge.yaml");
        let preset = list_presets().into_iter().find(|p| p.name == "16gb-blackwell").unwrap();
        save_form(&path, &preset.form).unwrap();
        assert_eq!(form_from_root(&read_root(&path).unwrap()), preset.form);

        let mut bad = preset.form.clone();
        let model = bad.models["builder"].clone();
        bad.models.insert("reviewer".into(), model);
        assert!(save_form(&path, &bad).unwrap_err().contains("reviewer"));
        fs::write(&path, "models: [").unwrap();
        assert!(save_form(&path, &preset.form).is_err());
        assert_eq!(fs::read_to_string(&path).unwrap(), "models: [");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn presets_paths_and_urls() {
        let presets = list_presets();
        assert!(presets.len() >= 8);
        assert!(presets.iter().all(|p| p.form.models.len() == 2 && !p.description.is_empty()));
        assert_eq!(normalize_path(" C:\\AI\\m.gguf ", true), "C:/AI/m.gguf");
        assert_eq!(normalize_path("/a\\b", false), "/a\\b");
        assert_eq!(join_url("0.0.0.0", 8080), "http://127.0.0.1:8080");
        assert_eq!(join_url("::1", 1), "http://[::1]:1");
    }

    #[test]
    fn damaged_settings_fall_back_to_defaults() {
        let dir = scratch("settings");
        let path = dir.join("settings.json");
        fs::write(&path, "{ nope").unwrap();
        assert_eq!(load_settings(&path), Settings::default());
        fs::write(&path, r#"{"closeToTray": false}"#).unwrap();
        let settings = load_settings(&path);
        assert!(!settings.close_to_tray && settings.auto_start_server);
        store_settings(&path, &settings).unwrap();
        assert_eq!(load_settings(&path), settings);
        fs::remove_dir_all(dir).unwrap();
    }
}
