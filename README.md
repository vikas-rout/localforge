# LocalForge

**One local daemon and four small MCP tools that turn [OpenCode](https://opencode.ai) into a private AI studio on the hardware you already have.**

LocalForge sits between OpenCode and your local engines. It loads the right model for each step, shares one GPU between coding and image generation, and keeps tool overhead tiny so a small context window goes to your code.

- **Two models, one GPU.** A *planner* and a *builder* swap in and out of VRAM on demand. A swap never interrupts a running answer.
- **Four tools, about 550 tokens.** The whole MCP schema stays under 2,200 characters, enforced by a test.
- **Any hardware.** NVIDIA, AMD, Apple Silicon, Intel or CPU only. Context size follows the memory that is free right now.
- **Offline and private.** Everything listens on `127.0.0.1`. There is no telemetry.

## What it does

| | Feature | How it helps |
|---|---|---|
| 1 | **Hash-anchored edits** (`ast_map`, `hashline_edit`) | Outlines instead of whole files. Every edit names a line and its hash, so a stale edit is refused, all or nothing. `localforge undo` reverts the newest one. |
| 2 | **Compact verification** (`verify_build`) | Finds the project's test or build command and reduces its output to 60 lines or fewer. |
| 3 | **Loop breaking** | Each failure gets a stable `error_fingerprint`. When the same failure repeats, the model is told to change its approach. |
| 4 | **VRAM-swapping studio** (`generate_asset`) | Unloads the LLM, runs ComfyUI, saves into `assets/`, frees ComfyUI, and reloads the LLM on the next message. |
| 5 | **Hardware guard** | Detects the GPU and scales context, KV precision and the VRAM reserve. |

The router also moves `<think>` blocks into `reasoning_content` and repairs trailing commas in tool-call JSON.

## Hardware compatibility

| Hardware | Engine | Preset |
|---|---|---|
| NVIDIA Blackwell (compute capability 12.0+), 16 GB | Basalt NVFP4 builder, `llama-server` planner | `16gb-blackwell` |
| NVIDIA with CUDA, AMD with ROCm or Vulkan, 24 GB+ | `llama-server` (Basalt optional on Blackwell) | `24gb-universal` |
| NVIDIA with CUDA, AMD with ROCm or Vulkan, 16 GB | `llama-server` | `16gb-universal` |
| Any GPU with 12 GB | `llama-server` | `12gb-universal` |
| Any GPU with 8 GB, Intel with SYCL or Vulkan, CPU only | `llama-server` | `8gb-universal` |
| Mac with 24 GB+ unified memory | `llama-server` with Metal | `apple-silicon` |
| Mac mini base model, or any Mac with 16 GB | `llama-server` with Metal | `mac-mini` |
| MacBook Neo, or any Mac with 8 GB | `llama-server` with Metal | `macbook-neo` |

`localforge doctor` shows what was detected and which preset fits. If Basalt is missing, unsupported or fails to start, the builder falls back to `llama-server` with its `fallback_path` GGUF.

> **Test status.** Detection, tier scaling and engine selection are tested against simulated hardware profiles and fake engines. Real-GPU runs with each vendor have not been part of the automated tests. Reports are welcome.

**Context by free memory** (never above the model's `max_context`):

| Free VRAM | Dense model | Mixture-of-experts | Basalt KV |
|---|---|---|---|
| 18,000 MiB or more | 131,072 | 131,072 | `int8` |
| 10,000 - 17,999 MiB | 65,536 | 131,072 | `int8` |
| 6,500 - 9,999 MiB | 32,768 | 65,536 | `nvfp4` |
| under 6,500 MiB | 16,384 | 16,384 | `nvfp4` |

## Quickstart

### With the app

1. Get the installer for your system from the [latest release](https://github.com/vikas-rout/localforge/releases/latest) and run it. It contains LocalForge. On Windows it also downloads the engines that suit your computer while it installs; on macOS and Linux, press *Install* on the *Home* page.
2. Follow the steps on the *Home* page: get a model, connect OpenCode.

You need no Python, no CUDA toolkit and no manual downloads. An NVIDIA card needs its normal driver, version 580 or newer.

### Without the app

Put `localforge.exe` from the [latest release](https://github.com/vikas-rout/localforge/releases/latest) in a folder (or install from source, below) and run:

```powershell
.\localforge.exe setup     # engines, a model and OpenCode; asks before the model download
.\localforge.exe serve
```

`setup --yes` asks nothing, `setup --engines` installs only the engines, `setup --model none` leaves the model to you. Everything the app can change is also a command:

```powershell
.\localforge.exe models                                        # what is here and what fits
.\localforge.exe use Ornith-1.5-9B-Q4_K_M.gguf                 # choose a model
.\localforge.exe config set models.builder.name "My coder"     # rename it in OpenCode
.\localforge.exe config show                                   # all settings
```

### What setup installs

| Computer | Engines |
|---|---|
| NVIDIA with compute capability 12.0 (x64) | Basalt and llama.cpp for CUDA 13, about 760 MB |
| Other NVIDIA cards | llama.cpp for CUDA 13 or 12, or Vulkan for old cards and drivers |
| AMD, Intel, or no graphics card | llama.cpp for Vulkan, about 30 MB |
| Apple Silicon | llama.cpp for Metal, about 18 MB |

Files come from the GitHub releases of [llama.cpp](https://github.com/ggml-org/llama.cpp), [Basalt](https://github.com/jesdga95/basalt) and [uv](https://github.com/astral-sh/uv), with pinned versions and checksums. uv then fetches the Python that Basalt needs. All of it goes into `~/.localforge/engines`. Engines you already have on `PATH` are used and not replaced. [ComfyUI](https://github.com/comfyanonymous/ComfyUI) is optional and not installed.

### From source (Windows, Linux, macOS)

```bash
git clone https://github.com/vikas-rout/localforge
cd localforge
uv sync --all-extras
./scripts/setup_localforge.sh          # Windows: .\scripts\setup_localforge.ps1
uv run localforge serve
```

Without `uv`: `python -m venv .venv`, then `pip install -e ".[dev]"` inside it. Python 3.12 or later is required.

In OpenCode, use the **plan** agent to write `BLUEPRINT.md`, then switch to **build**.

## Desktop Control Center (Windows / macOS / Linux)

`desktop-ui/` is a small [Tauri](https://tauri.app) app that runs LocalForge from the system tray (menu bar on macOS). It starts and stops the server, shows VRAM, RAM and the loaded model, has every setting of `localforge.yaml`, finds and downloads models from Hugging Face, streams the logs, runs benchmarks and `doctor`, and can start silently at login. It uses the web view of the operating system, so it takes no VRAM for a bundled browser.

The installers contain the `localforge` program. A development build finds it in this checkout or on `PATH`, or you choose it in *Settings*, *For experts*.

**First use.** *Home* shows the steps with a button for each: install the engines, get a model, connect OpenCode. In OpenCode the models have their real names, such as *Muse Glimmer 1.5 30B (builder)*; rename them under *My models*. A change reaches an open OpenCode at once, through its own `opencode reload`. *Get models* lists what fits this computer and downloads it; a stopped download continues where it was, and each file is checked against its checksum.

**Installers.** Every `v*` tag runs [`release-desktop.yml`](.github/workflows/release-desktop.yml), which builds `.msi`, `.exe`, `.dmg`, `.AppImage` and `.deb` files and publishes them in one GitHub release. They are not signed with a paid certificate, so Windows and macOS ask for confirmation. The tag must match the version in `desktop-ui/package.json`.

**Local build.** You need Node.js 22 or later, [Rust](https://rustup.rs) and the [Tauri system packages](https://tauri.app/start/prerequisites/) (on Windows, the Visual Studio C++ build tools):

```bash
cd desktop-ui && npm install && cd ..
.venv/Scripts/python scripts/build_desktop.py   # the installers, with localforge inside (.venv/bin/python on macOS and Linux)
cd desktop-ui && npm run tauri dev              # or run the app with live reload
```

## Commands

| Command | Purpose |
|---|---|
| `localforge serve` | Run the router on `http://127.0.0.1:8080/v1` |
| `localforge mcp` | Run the MCP server for the current folder (OpenCode starts this) |
| `localforge setup [--yes] [--engines] [--model FILE\|none]` | Install the engines, get a model and connect OpenCode |
| `localforge use MODEL [--role planner\|builder]` | Choose the model that does the work |
| `localforge config [show\|get KEY\|set KEY VALUE\|unset KEY]` | Show or change any setting |
| `localforge init-opencode [--dry-run] [--exe-path PATH] [--refresh]` | Connect OpenCode. `--refresh` only updates the model names and limits. A running OpenCode loads the change |
| `localforge models [search TEXT\|files REPO\|download REPO FILE]` | List local and recommended models, or get one from Hugging Face |
| `localforge doctor [--json] [--write-config PATH] [--preset NAME]` | Inspect the machine, or create a config from a preset |
| `localforge bench [--model planner\|builder]` | Measure first-token time and speed of the running router |
| `localforge undo [--force]` | Revert the newest `hashline_edit` |
| `localforge test-all` | Run the offline test suite; needs no GPU or model |

## Configuration

Settings are read from `./localforge.yaml`, then `~/.config/localforge/localforge.yaml`. [`localforge.example.yaml`](localforge.example.yaml) documents every key. These variables override the file: `LOCALFORGE_HOST`, `LOCALFORGE_PORT`, `LOCALFORGE_LLAMA_SERVER`, `LOCALFORGE_BASALT`, `LOCALFORGE_COMFYUI_URL`. `LOCALFORGE_CONFIG` selects another file.

**Image and video.** The bundled ComfyUI workflows use placeholders such as `%CHECKPOINT%`; set their values under `studio.variables`. You can also point `studio.image_workflow` or `studio.video_workflow` at your own workflow saved with *Export (API)*.

**Outlines.** `ast_map` has a built-in parser and also uses tree-sitter grammars that are already on disk. Set `LOCALFORGE_FETCH_GRAMMARS=1` to let it download missing ones.

**One model for both roles.** When `planner` and `builder` name the same file, it stays loaded and switching is instant. `reasoning_effort` (`low` to `xhigh`) and `thinking_budget` limit how long a model thinks.

**Logs.** Engine output is in `~/.localforge/logs/`.

## Security notes

- The router has no authentication. Keep `server.host` on `127.0.0.1`.
- `verify_build` runs commands chosen by the model, with your permissions. Use OpenCode's permission rules (action `localforge_verify_build`) if you want to approve each one.
- `ast_map` and `hashline_edit` cannot leave the project folder, and `generate_asset` only writes new files in `assets/`.

## Development

```powershell
uv run pytest -v                                                      # tests, no GPU or network needed
powershell -ExecutionPolicy Bypass -File .\scripts\build_exe.ps1      # rebuild and smoke-test dist\localforge.exe
```

## License

[MIT](LICENSE)
