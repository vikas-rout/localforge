"""YAML + environment configuration, validated with Pydantic v2."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .paths import user_config_path

Role = Literal["planner", "builder"]
ROLES: tuple[Role, ...] = ("planner", "builder")


class ConfigError(Exception):
    """The configuration file is missing, unreadable or invalid."""


def expand(value: str) -> str:
    """Expand ``~``, ``$VAR``, ``${VAR}`` and (on Windows) ``%VAR%``."""
    return os.path.expanduser(os.path.expandvars(value))


# Where the description of the compression starts in a model file name.
_QUANT = re.compile(r"^(UD|NVFP4|MXFP\d|STQ|I?Q\d.*|TQ\d.*|BF16|F16|FP8|F32|QUASAR|Instruct|it|GGUF|\d{4})$", re.I)


def model_name(path: str | None) -> str | None:
    """A readable name from a model file: ``Qwen4-35B-A3B-NVFP4.basalt`` gives ``Qwen4 35B A3B``."""
    if not path:
        return None
    stem = re.sub(r"\.(gguf|basalt)$", "", re.split(r"[\\/]", path)[-1], flags=re.I)
    words = [w for w in re.sub(r"-\d{5}-of-\d{5}$", "", stem).split("-") if w]
    end = next((i for i, word in enumerate(words) if i and _QUANT.match(word)), len(words))
    return " ".join(words[:end]) or stem


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerConfig(_Model):
    host: str = "127.0.0.1"
    port: int = Field(8080, ge=1, le=65535)


class BasaltConfig(_Model):
    binary: str = "basalt"
    port: int = Field(8081, ge=1, le=65535)

    _expand = field_validator("binary")(expand)


class LlamaServerConfig(_Model):
    binary: str = "llama-server"
    port: int = Field(8082, ge=1, le=65535)
    extra_args: list[str] = Field(default_factory=list)

    _expand = field_validator("binary")(expand)


class ModelConfig(_Model):
    engine: Literal["auto", "basalt", "llama-server"] = "auto"
    path: str | None = None
    fallback_path: str | None = None
    mmproj: str | None = None
    max_context: int = Field(131072, ge=1024)
    is_moe: bool = False
    temperature: float = Field(0.6, ge=0, le=2)
    # Shown in OpenCode and the desktop app. Empty: made from the file name.
    name: str | None = None
    # How long the model thinks before it answers. Empty: the model's own default.
    reasoning_effort: Literal["low", "medium", "high", "xhigh"] | None = None
    # Most thinking tokens in one answer. Empty: no limit beyond the answer's own.
    thinking_budget: int | None = Field(None, ge=256)
    extra_args: list[str] = Field(default_factory=list)

    @field_validator("path", "fallback_path", "mmproj")
    @classmethod
    def _expand_paths(cls, value: str | None) -> str | None:
        return expand(value) if value else None

    @property
    def display_name(self) -> str | None:
        return self.name or model_name(self.path or self.fallback_path)


class ModelsConfig(_Model):
    planner: ModelConfig = Field(default_factory=lambda: ModelConfig(max_context=65536, temperature=0.3))
    builder: ModelConfig = Field(default_factory=ModelConfig)


class HardwareConfig(_Model):
    min_reserve_mib: int = Field(1024, ge=0)
    # Set this when the driver tools cannot report memory (for example Vulkan-only setups).
    vram_total_mib: int | None = Field(None, ge=1)


class StudioConfig(_Model):
    comfyui_url: str = "http://127.0.0.1:8188"
    image_workflow: str | None = None
    video_workflow: str | None = None
    timeout_sec: int = Field(1800, ge=1)
    poll_interval_sec: float = Field(1.0, gt=0)
    # Values for %NAME% placeholders in the workflow files, such as CHECKPOINT.
    variables: dict[str, str | int | float] = Field(default_factory=dict)

    @field_validator("image_workflow", "video_workflow")
    @classmethod
    def _expand_paths(cls, value: str | None) -> str | None:
        return expand(value) if value else None


class Config(_Model):
    server: ServerConfig = Field(default_factory=ServerConfig)
    basalt: BasaltConfig = Field(default_factory=BasaltConfig)
    llama_server: LlamaServerConfig = Field(default_factory=LlamaServerConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    hardware: HardwareConfig = Field(default_factory=HardwareConfig)
    studio: StudioConfig = Field(default_factory=StudioConfig)
    startup_timeout_sec: float = Field(600, gt=0)
    loop_threshold: int = Field(2, ge=2)
    # Folder for downloaded models. Empty: where the current models are, else ~/models.
    models_dir: str | None = None

    @field_validator("models_dir")
    @classmethod
    def _expand_models_dir(cls, value: str | None) -> str | None:
        return expand(value) if value else None

    def model_for(self, role: Role) -> ModelConfig:
        return getattr(self.models, role)

    def roles_sharing(self, role: Role) -> list[Role]:
        """The roles that run the same model with the same engine settings, so no reload is needed between them."""

        def engine_settings(name: Role) -> dict[str, Any]:
            return self.model_for(name).model_dump(exclude={"name", "temperature", "max_context"})

        return [other for other in ROLES if engine_settings(other) == engine_settings(role)]

    def title_for(self, role: Role) -> str | None:
        """The model name in OpenCode. Both roles may run one model, so the role is added where names repeat."""
        own = self.model_for(role).name
        others = [self.model_for(other).display_name for other in ROLES if other != role]
        if own and own not in others:
            return own
        name = self.model_for(role).display_name
        return f"{name} ({role})" if name else None

    @property
    def download_dir(self) -> Path:
        if self.models_dir:
            return Path(self.models_dir)
        for role in reversed(ROLES):
            path = self.model_for(role).path
            if path and Path(path).parent.is_dir():
                return Path(path).parent
        return Path.home() / "models"

    @property
    def router_url(self) -> str:
        host = self.server.host
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://[{host}]:{self.server.port}" if ":" in host else f"http://{host}:{self.server.port}"


_ENV_OVERRIDES: dict[str, tuple[str, str]] = {
    "LOCALFORGE_HOST": ("server", "host"),
    "LOCALFORGE_PORT": ("server", "port"),
    "LOCALFORGE_BASALT": ("basalt", "binary"),
    "LOCALFORGE_LLAMA_SERVER": ("llama_server", "binary"),
    "LOCALFORGE_COMFYUI_URL": ("studio", "comfyui_url"),
}


def find_config(explicit: str | Path | None = None) -> Path | None:
    """First match of: explicit path, $LOCALFORGE_CONFIG, ./localforge.yaml, the user config."""
    chosen = explicit or os.environ.get("LOCALFORGE_CONFIG")
    if chosen:
        path = Path(expand(str(chosen)))
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        return path
    for path in (Path.cwd() / "localforge.yaml", user_config_path()):
        if path.is_file():
            return path
    return None


def load_config(explicit: str | Path | None = None) -> Config:
    path = find_config(explicit)
    data: Any = {}
    if path:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise ConfigError(f"cannot read {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: the top level must be a mapping")
    for name, (section, key) in _ENV_OVERRIDES.items():
        value = os.environ.get(name)
        if value:
            block = data.get(section) or {}
            if isinstance(block, dict):
                data[section] = {**block, key: value}
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ConfigError(f"invalid config {path or '(environment)'}: {details}") from exc
