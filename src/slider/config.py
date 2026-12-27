"""Configuration models, built-in remote modes, and TOML/JSON loading."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import secrets
import tomllib
from typing import Any

from .mdns import DEFAULT_MDNS_NAME, validate_mdns_name
from .network import is_local_host_ip
from .webhooks import validate_webhook_url

logger = logging.getLogger(__name__)

_DEPRECATED_CONFIG_ALIASES: dict[str, str] = {
    "profile": "mode",
    "ip_lock": "lock_ip",
    "admin_pass": "admin_password",
    "mdns": "enable_mdns",
    "pin_viewer": "auto_viewer_on_connect",
}

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 41458
CONFIG_SCHEMA_VERSION = 2
RANDOM_PORT_MIN = 20000
RANDOM_PORT_MAX = 65000
VALID_ACTION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
VALID_COLOR_RE = re.compile(r"^[a-zA-Z0-9#(),.% -]{1,40}$")
VALID_SIZES = frozenset({"large", "normal", "compact"})
VALID_JUMP_MODES = frozenset({"digits_enter", "relative_steps"})
VALID_SCROLL_MODES = frozenset({"natural", "regular"})
VALID_ADMIN_MODES = frozenset({"first", "password"})
VALID_JOIN_POLICIES = frozenset({"allow", "viewer", "muted", "reject"})
VALID_AUTO_TITLE_MODES = frozenset({"off", "deck", "slide", "auto"})


class ConfigError(ValueError):
    """Raised when configuration values or files are invalid."""


@dataclass(frozen=True, slots=True)
class ActionConfig:
    """Single remote-control button mapped to a key or key combination."""

    id: str
    label: str
    keys: tuple[str, ...]
    color: str = "#263238"
    size: str = "normal"
    icon: str = ""

    def __post_init__(self) -> None:
        if not VALID_ACTION_ID_RE.match(self.id):
            raise ConfigError(f"Invalid action id {self.id!r}: must match {VALID_ACTION_ID_RE.pattern}")
        if not self.label.strip():
            raise ConfigError(f"Action {self.id!r} must have a non-empty label.")
        if not self.keys or any(not k.strip() for k in self.keys):
            raise ConfigError(f"Action {self.id!r} must specify at least one key.")
        if self.size not in VALID_SIZES:
            raise ConfigError(
                f"Invalid size {self.size!r} for action {self.id!r}; "
                f"expected one of {sorted(VALID_SIZES)}."
            )
        if not VALID_COLOR_RE.match(self.color):
            raise ConfigError(f"Invalid color {self.color!r} for action {self.id!r}.")

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize safe action metadata for the web UI."""
        return {
            "id": self.id,
            "label": self.label,
            "color": self.color,
            "size": self.size,
            "icon": self.icon,
            "keys": list(self.keys),
        }


@dataclass(frozen=True, slots=True)
class ModeDefinition:
    """Built-in remote layout mode."""

    title: str
    actions: tuple[ActionConfig, ...]
    swipe_left_action: str | None = None
    swipe_right_action: str | None = None


MODES: dict[str, ModeDefinition] = {
    "presentation": ModeDefinition(
        title="Presentation Remote",
        actions=(
            ActionConfig("prev", "Prev", ("left",), color="#1565c0", size="large", icon="◀"),
            ActionConfig("next", "Next", ("right",), color="#2e7d32", size="large", icon="▶"),
            ActionConfig("blank", "Black", ("b",), color="#424242", size="compact", icon="■"),
            ActionConfig("exit", "Esc", ("escape",), color="#b71c1c", size="compact", icon="✕"),
        ),
        swipe_left_action="next",
        swipe_right_action="prev",
    ),
    "simple": ModeDefinition(
        title="Presentation Remote",
        actions=(
            ActionConfig("prev", "Left", ("left",), color="#1565c0", size="large", icon="◀"),
            ActionConfig("next", "Right", ("right",), color="#2e7d32", size="large", icon="▶"),
        ),
        swipe_left_action="next",
        swipe_right_action="prev",
    ),
    "media": ModeDefinition(
        title="Media Remote",
        actions=(
            ActionConfig(
                "media_prev", "Prev", ("media_prev",), color="#37474f", size="normal", icon="⏮"
            ),
            ActionConfig(
                "play_pause",
                "Play / Pause",
                ("media_play_pause",),
                color="#2e7d32",
                size="large",
                icon="⏯",
            ),
            ActionConfig(
                "media_next", "Next", ("media_next",), color="#37474f", size="normal", icon="⏭"
            ),
            ActionConfig(
                "vol_down", "Vol -", ("volume_down",), color="#1565c0", size="compact", icon="vol_down"
            ),
            ActionConfig("mute", "Mute", ("mute",), color="#b71c1c", size="compact", icon="mute"),
            ActionConfig(
                "vol_up", "Vol +", ("volume_up",), color="#1565c0", size="compact", icon="vol_up"
            ),
        ),
    ),
    "navigation": ModeDefinition(
        title="Navigation Remote",
        actions=(
            ActionConfig("up", "Up", ("up",), color="#37474f", size="normal", icon="▲"),
            ActionConfig("left", "Left", ("left",), color="#1565c0", size="normal", icon="◀"),
            ActionConfig("enter", "Enter", ("enter",), color="#2e7d32", size="normal", icon="↵"),
            ActionConfig("right", "Right", ("right",), color="#1565c0", size="normal", icon="▶"),
            ActionConfig("down", "Down", ("down",), color="#37474f", size="normal", icon="▼"),
            ActionConfig("space", "Space", ("space",), color="#455a64", size="compact", icon="␣"),
            ActionConfig("back", "Esc", ("escape",), color="#b71c1c", size="compact", icon="✕"),
        ),
    ),
    "remote": ModeDefinition(
        title="Desktop Remote",
        actions=(
            ActionConfig(
                "vol_down", "Vol -", ("volume_down",), color="#1565c0", size="compact", icon="vol_down"
            ),
            ActionConfig(
                "play_pause", "Play", ("media_play_pause",), color="#2e7d32", size="compact", icon="⏯"
            ),
            ActionConfig(
                "vol_up", "Vol +", ("volume_up",), color="#1565c0", size="compact", icon="vol_up"
            ),
            ActionConfig("prev", "Prev", ("left",), color="#37474f", size="compact", icon="◀"),
            ActionConfig("next", "Next", ("right",), color="#37474f", size="compact", icon="▶"),
            ActionConfig("exit", "Esc", ("escape",), color="#b71c1c", size="compact", icon="✕"),
        ),
    ),
}

MODE_ALIASES: dict[str, str] = {
    "touchpad": "remote",
}


DEFAULT_KEYBOARD_SHORTCUTS: tuple[dict[str, Any], ...] = (
    {"label": "Ctrl+C", "keys": ("ctrl", "c")},
    {"label": "Ctrl+V", "keys": ("ctrl", "v")},
    {"label": "Alt+Tab", "keys": ("alt", "tab")},
    {"label": "Space", "keys": ("space",)},
    {"label": "Tab", "keys": ("tab",)},
    {"label": "Del", "keys": ("delete",)},
)


def _parse_keyboard_shortcuts(raw: Any) -> tuple[dict[str, Any], ...]:
    if raw is None:
        return DEFAULT_KEYBOARD_SHORTCUTS
    if not isinstance(raw, list | tuple):
        raise ConfigError(f"Config 'keyboard_shortcuts' must be a list, got {raw!r}.")
    parsed: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw[:24]):
        if not isinstance(entry, dict):
            raise ConfigError(f"keyboard_shortcuts[{idx}] must be an object with 'label' and 'keys'.")
        label = str(entry.get("label") or "").strip()
        raw_keys = entry.get("keys")
        if not label or not isinstance(raw_keys, list | tuple) or not raw_keys:
            raise ConfigError(f"keyboard_shortcuts[{idx}] requires non-empty 'label' and 'keys' list.")
        keys = tuple(str(k).strip().lower() for k in raw_keys if str(k).strip())
        if not keys:
            raise ConfigError(f"keyboard_shortcuts[{idx}] has empty 'keys'.")
        parsed.append({"label": label[:32], "keys": keys})
    return tuple(parsed) if parsed else DEFAULT_KEYBOARD_SHORTCUTS


@dataclass(slots=True)
class RemoteConfig:
    """Complete runtime configuration for Slider."""

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    random_port: bool = False
    token: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    lock_ip: bool = True
    title: str | None = None
    auto_title_mode: str = "off"
    mode: str = "presentation"
    backend: str = "auto"
    auto_start_daemon: bool = True
    actions: tuple[ActionConfig, ...] = ()
    swipe_left_action: str | None = None
    swipe_right_action: str | None = None
    total_slides: int | None = None
    initial_slide: int = 1
    jump_mode: str = "digits_enter"
    jump_mode_auto: bool = False
    deck_path: str | None = None
    presentation_hud: bool | None = None
    pointer_mode: bool | None = None
    admin_mode: str = "first"
    admin_password: str | None = None
    join_pin: str | None = None
    transfer_password: str | None = None
    transfer_timeout: int = 20
    tls: bool = True
    tls_cert: str | None = None
    tls_key: str | None = None
    enable_preview: bool = True
    enable_overlay: bool = True
    rehearsal_mode: bool = False
    target_minutes: float | None = None
    qa_enabled: bool = False
    qa_moderation: bool = False
    client_paint_enabled: bool = False
    auto_viewer_on_connect: bool = False
    max_clients: int = 0
    clipboard_enabled: bool = False
    trusted_proxies: tuple[str, ...] = ()
    target_monitor: str = "auto"
    enable_mdns: bool = False
    mdns_name: str = DEFAULT_MDNS_NAME
    join_policy: str = "allow"
    trust_store_path: str | None = None
    use_trust_store: bool = True
    purge_on_exit: bool = False
    ephemeral: bool = False
    webhooks: tuple[str, ...] = ()
    webhook_secret: str = ""
    keyboard_shortcuts: tuple[dict[str, Any], ...] = DEFAULT_KEYBOARD_SHORTCUTS

    @property
    def auto_ydotoold(self) -> bool:
        """Backwards-compatible alias for ``auto_start_daemon``."""
        return self.auto_start_daemon

    @property
    def zero_trace(self) -> bool:
        """Canonical name for public-PC zero-trace mode."""
        return self.ephemeral

    def _validate_network_and_slides(self) -> None:
        if isinstance(self.port, bool) or not (0 <= self.port <= 65535):
            raise ConfigError(f"Port must be between 0 and 65535, got {self.port!r}.")
        if not isinstance(self.random_port, bool):
            raise ConfigError(f"random_port must be a boolean, got {self.random_port!r}.")
        if not self.token or not re.fullmatch(r"[A-Za-z0-9._~-]{1,128}", self.token):
            raise ConfigError("Token must be 1-128 URL-safe ASCII characters ([A-Za-z0-9._~-]).")
        if self.total_slides is not None and (
            isinstance(self.total_slides, bool) or not (1 <= self.total_slides <= 9999)
        ):
            raise ConfigError(f"total_slides must be between 1 and 9999, got {self.total_slides!r}.")
        if isinstance(self.initial_slide, bool) or not (1 <= self.initial_slide <= 9999):
            raise ConfigError(f"initial_slide must be between 1 and 9999, got {self.initial_slide!r}.")
        if self.jump_mode not in VALID_JUMP_MODES:
            raise ConfigError(
                f"Invalid jump_mode {self.jump_mode!r}; expected one of {sorted(VALID_JUMP_MODES)}."
            )
        norm_title_mode = str(self.auto_title_mode or "off").strip().lower()
        if norm_title_mode not in VALID_AUTO_TITLE_MODES:
            raise ConfigError(
                f"Invalid auto_title_mode {self.auto_title_mode!r}; "
                f"expected one of {sorted(VALID_AUTO_TITLE_MODES)}."
            )
        self.auto_title_mode = norm_title_mode
        if self.target_minutes is not None:
            if isinstance(self.target_minutes, bool) or not isinstance(self.target_minutes, int | float):
                raise ConfigError(
                    f"target_minutes must be a number between 0.5 and 360, got {self.target_minutes!r}."
                )
            if not (0.5 <= float(self.target_minutes) <= 360.0):
                raise ConfigError(
                    f"target_minutes must be between 0.5 and 360, got {self.target_minutes!r}."
                )
            self.target_minutes = round(float(self.target_minutes), 2)
        if self.ephemeral:
            self.use_trust_store = False
            self.purge_on_exit = True
        if not isinstance(self.enable_mdns, bool):
            raise ConfigError(f"enable_mdns must be a boolean, got {self.enable_mdns!r}.")
        try:
            self.mdns_name = validate_mdns_name(str(self.mdns_name))
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

    def _validate_security_options(self) -> None:
        if self.admin_password is not None and not self.admin_password.strip():
            raise ConfigError("admin_password must be a non-empty string.")
        if self.join_pin is not None:
            cleaned_pin = self.join_pin.strip()
            if not re.fullmatch(r"[A-Za-z0-9]{4,8}", cleaned_pin):
                raise ConfigError("join_pin must be 4-8 letters or digits.")
            self.join_pin = cleaned_pin
        if self.webhooks:
            cleaned_hooks: list[str] = []
            for raw_url in self.webhooks:
                try:
                    cleaned_hooks.append(validate_webhook_url(str(raw_url)))
                except ValueError as exc:
                    raise ConfigError(str(exc)) from exc
            self.webhooks = tuple(cleaned_hooks)
        if self.webhook_secret and len(self.webhook_secret) > 256:
            raise ConfigError("webhook_secret must be at most 256 characters.")
        if self.admin_password and self.admin_mode == "first":
            self.admin_mode = "password"
        if self.admin_mode not in VALID_ADMIN_MODES:
            raise ConfigError(
                f"Invalid admin_mode {self.admin_mode!r}; expected one of {sorted(VALID_ADMIN_MODES)}."
            )
        if self.join_policy not in VALID_JOIN_POLICIES:
            raise ConfigError(
                f"Invalid join_policy {self.join_policy!r}; expected one of {sorted(VALID_JOIN_POLICIES)}."
            )
        if isinstance(self.max_clients, bool) or not (0 <= self.max_clients <= 512):
            raise ConfigError(f"max_clients must be between 0 and 512, got {self.max_clients!r}.")
        if self.join_policy == "viewer":
            self.auto_viewer_on_connect = True
        elif self.auto_viewer_on_connect and self.join_policy == "allow":
            self.join_policy = "viewer"
        if self.admin_mode == "password" and not self.admin_password:
            raise ConfigError("'admin_mode = password' requires a non-empty 'admin_password'.")
        if self.transfer_password is not None and not self.transfer_password.strip():
            raise ConfigError("transfer_password must be a non-empty string.")
        if isinstance(self.transfer_timeout, bool) or not (5 <= self.transfer_timeout <= 300):
            raise ConfigError(
                f"transfer_timeout must be between 5 and 300 seconds, got {self.transfer_timeout!r}."
            )
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ConfigError("Both 'tls_cert' and 'tls_key' must be provided together.")

    def _resolve_mode_and_actions(self) -> None:
        self.mode = MODE_ALIASES.get(self.mode, self.mode)
        mode_def = get_mode(self.mode)
        if self.presentation_hud is None:
            self.presentation_hud = self.mode == "presentation"
        if self.pointer_mode is None:
            self.pointer_mode = self.mode == "remote"
        if self.title is None or not self.title.strip():
            self.title = mode_def.title
        if not self.actions:
            self.actions = mode_def.actions
            if self.swipe_left_action is None:
                self.swipe_left_action = mode_def.swipe_left_action
            if self.swipe_right_action is None:
                self.swipe_right_action = mode_def.swipe_right_action

        if self.swipe_left_action == "":
            self.swipe_left_action = None
        if self.swipe_right_action == "":
            self.swipe_right_action = None

        seen: set[str] = set()
        for action in self.actions:
            if action.id in seen:
                raise ConfigError(f"Duplicate action id: {action.id!r}")
            seen.add(action.id)

        if self.swipe_left_action and self.swipe_left_action not in seen:
            raise ConfigError(f"Unknown swipe_left_action: {self.swipe_left_action!r}")
        if self.swipe_right_action and self.swipe_right_action not in seen:
            raise ConfigError(f"Unknown swipe_right_action: {self.swipe_right_action!r}")

    def __post_init__(self) -> None:
        self._validate_network_and_slides()
        self._validate_security_options()
        self._resolve_mode_and_actions()

    def action_map(self) -> dict[str, ActionConfig]:
        """Return a mapping of action id -> ActionConfig."""
        return {action.id: action for action in self.actions}

    def to_public_dict(self, *, client_ip: str = "", is_admin: bool | None = None) -> dict[str, Any]:
        """Serialize UI-facing configuration (never exposing auth token or admin password)."""
        resolved_admin = (
            bool(is_admin)
            if is_admin is not None
            else (self.admin_mode == "first" and bool(client_ip) and is_local_host_ip(client_ip))
        )
        return {
            "title": self.title,
            "auto_title_mode": self.auto_title_mode,
            "mode": self.mode,
            "presentation_hud": bool(self.presentation_hud),
            "pointer_mode": bool(self.pointer_mode),
            "enable_preview": bool(self.enable_preview),
            "enable_overlay": bool(self.enable_overlay),
            "rehearsal_mode": bool(self.rehearsal_mode),
            "target_minutes": self.target_minutes,
            "qa_enabled": bool(self.qa_enabled),
            "admin_mode": self.admin_mode,
            "is_admin": resolved_admin,
            "requires_admin_login": bool(self.admin_mode == "password" and not resolved_admin),
            "requires_transfer_password": bool(self.transfer_password),
            "transfer_timeout": self.transfer_timeout,
            "actions": [action.to_public_dict() for action in self.actions],
            "swipe": {
                "left": self.swipe_left_action,
                "right": self.swipe_right_action,
            },
        }


def get_mode(name: str) -> ModeDefinition:
    """Look up a built-in mode by name or compatibility alias."""
    canonical = MODE_ALIASES.get(name, name)
    try:
        return MODES[canonical]
    except KeyError as exc:
        available = ", ".join(sorted({*MODES, *MODE_ALIASES}))
        raise ConfigError(f"Unknown mode {name!r}. Available modes: {available}.") from exc


def _parse_actions(raw_actions: Any) -> tuple[ActionConfig, ...]:
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ConfigError("'actions' must be a non-empty list of action tables.")
    parsed: list[ActionConfig] = []
    for index, item in enumerate(raw_actions):
        if not isinstance(item, dict):
            raise ConfigError(f"Action at index {index} must be a mapping/table.")
        raw_keys = item.get("keys")
        keys: tuple[str, ...]
        if isinstance(raw_keys, str):
            keys = (raw_keys.strip().lower(),)
        elif isinstance(raw_keys, list):
            keys = tuple(str(k).strip().lower() for k in raw_keys)
        else:
            raise ConfigError(
                f"Action {item.get('id', index)!r} must define 'keys' as a list or string."
            )
        parsed.append(
            ActionConfig(
                id=str(item.get("id", "")),
                label=str(item.get("label", "")),
                keys=keys,
                color=str(item.get("color", "#263238")),
                size=str(item.get("size", "normal")),
                icon=str(item.get("icon", "")),
            )
        )
    return tuple(parsed)


def load_config_file(path: str | Path) -> dict[str, Any]:
    """Load a TOML or JSON config file into a normalized dictionary."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ConfigError(f"Config file not found: {file_path}")

    suffix = file_path.suffix.lower()
    raw_bytes = file_path.read_bytes()
    try:
        if suffix == ".toml":
            data = tomllib.loads(raw_bytes.decode("utf-8"))
        elif suffix == ".json":
            data = json.loads(raw_bytes.decode("utf-8"))
        else:
            raise ConfigError(f"Unsupported config format {suffix!r}; expected '.toml' or '.json'.")
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to parse config file {file_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError("Config root must be a table/object.")
    raw_schema = data.get("schema_version")
    if raw_schema is not None:
        if isinstance(raw_schema, bool) or not isinstance(raw_schema, int) or raw_schema < 1:
            raise ConfigError(
                f"Config {file_path} has invalid schema_version {raw_schema!r} "
                f"(expected integer 1..{CONFIG_SCHEMA_VERSION})."
            )
        if raw_schema > CONFIG_SCHEMA_VERSION:
            raise ConfigError(
                f"Config {file_path} requires schema_version={raw_schema}, "
                f"but this version of Slider supports up to v{CONFIG_SCHEMA_VERSION}. "
                "Please upgrade Slider before loading this preset."
            )
    normalized = dict(data)
    for alias_key, canonical_key in (
        ("preview_enabled", "enable_preview"),
        ("overlay_enabled", "enable_overlay"),
        ("rehearsal_enabled", "rehearsal_mode"),
        ("trust_store_enabled", "use_trust_store"),
        ("trusted_devices_path", "trust_store_path"),
    ):
        if alias_key in normalized and canonical_key not in normalized:
            normalized[canonical_key] = normalized[alias_key]
    for old_key, new_key in _DEPRECATED_CONFIG_ALIASES.items():
        if old_key in normalized:
            logger.warning(
                "Config %s uses deprecated key %r; use %r instead (run `slider config migrate %s`).",
                file_path,
                old_key,
                new_key,
                file_path,
            )
            if new_key not in normalized:
                normalized[new_key] = normalized[old_key]
    if "total_slides" in normalized and normalized["total_slides"] is not None:
        logger.warning(
            "Config %s sets deprecated key 'total_slides'; slide counts are auto-detected from decks/windows.",
            file_path,
        )
    return normalized


def build_config(
    *,
    config_path: str | Path | None = None,
    host: str | None = None,
    port: int | None = None,
    random_port: bool | None = None,
    token: str | None = None,
    lock_ip: bool | None = None,
    title: str | None = None,
    auto_title_mode: str | None = None,
    mode: str | None = None,
    backend: str | None = None,
    auto_start_daemon: bool | None = None,
    auto_ydotoold: bool | None = None,
    total_slides: int | None = None,
    initial_slide: int | None = None,
    jump_mode: str | None = None,
    deck_path: str | None = None,
    admin_mode: str | None = None,
    admin_password: str | None = None,
    join_pin: str | None = None,
    transfer_password: str | None = None,
    transfer_timeout: int | None = None,
    tls: bool | None = None,
    tls_cert: str | None = None,
    tls_key: str | None = None,
    enable_preview: bool | None = None,
    enable_overlay: bool | None = None,
    rehearsal_mode: bool | None = None,
    target_minutes: float | None = None,
    qa_enabled: bool | None = None,
    enable_mdns: bool | None = None,
    mdns_name: str | None = None,
    join_policy: str | None = None,
    trust_store_path: str | None = None,
    use_trust_store: bool | None = None,
    purge_on_exit: bool | None = None,
    zero_trace: bool | None = None,
    ephemeral: bool | None = None,
    trusted_proxies: Sequence[str] | None = None,
    target_monitor: str | None = None,
    webhooks: Sequence[str] | None = None,
    webhook_secret: str | None = None,
) -> RemoteConfig:
    """Build a validated RemoteConfig from defaults, optional file, and CLI overrides."""
    raw: dict[str, Any] = {}
    if config_path is not None:
        raw = load_config_file(config_path)
        for deprecated_key, guidance in (
            ("retention_minutes", "use 'purge_on_exit = true' instead"),
            ("scroll_mode", "scroll direction is now a per-client Web UI setting"),
            ("ephemeral", "renamed to 'zero_trace'"),
            ("auto_ydotoold", "renamed to 'auto_start_daemon'"),
        ):
            if deprecated_key in raw:
                logger.warning(
                    "Config key %r in %s is deprecated (%s).",
                    deprecated_key,
                    config_path,
                    guidance,
                )

    selected_mode = mode or str(raw.get("mode", "presentation"))
    mode_def = get_mode(selected_mode)

    actions: tuple[ActionConfig, ...] = (
        _parse_actions(raw["actions"]) if "actions" in raw else mode_def.actions
    )

    resolved_title = title if title is not None else str(raw.get("title", mode_def.title))

    swipe_left = raw.get(
        "swipe_left_action", mode_def.swipe_left_action if "actions" not in raw else None
    )
    swipe_right = raw.get(
        "swipe_right_action", mode_def.swipe_right_action if "actions" not in raw else None
    )

    if "random_port" in raw and not isinstance(raw["random_port"], bool):
        raise ConfigError(f"Config 'random_port' must be a boolean, got {raw['random_port']!r}.")
    if port is not None and random_port is True:
        raise ConfigError("Cannot combine '--port' with '--random-port'.")
    if port is None and random_port is None and "port" in raw and raw.get("random_port") is True:
        raise ConfigError("Cannot combine 'port' with 'random_port = true' in config file.")

    if port is not None:
        resolved_random_port = False
    elif random_port is not None:
        resolved_random_port = random_port
    else:
        resolved_random_port = bool(raw.get("random_port", False))

    raw_port = raw.get("port", DEFAULT_PORT)
    if port is None:
        if isinstance(raw_port, bool) or not isinstance(raw_port, int):
            raise ConfigError(f"Config 'port' must be an integer, got {raw_port!r}.")
        resolved_port = raw_port
    else:
        resolved_port = port

    resolved_timeout = raw.get("transfer_timeout", 20)
    if transfer_timeout is None:
        if isinstance(resolved_timeout, bool) or not isinstance(resolved_timeout, int):
            raise ConfigError(f"Config 'transfer_timeout' must be an integer, got {resolved_timeout!r}.")
    else:
        resolved_timeout = transfer_timeout

    raw_proxies = trusted_proxies if trusted_proxies is not None else raw.get("trusted_proxies", ())
    if isinstance(raw_proxies, str):
        resolved_proxies = tuple(p.strip() for p in raw_proxies.split(",") if p.strip())
    elif isinstance(raw_proxies, list | tuple):
        resolved_proxies = tuple(str(p).strip() for p in raw_proxies if str(p).strip())
    else:
        raise ConfigError(f"Config 'trusted_proxies' must be a list of IP strings, got {raw_proxies!r}.")

    resolved_monitor = (
        target_monitor.strip()
        if isinstance(target_monitor, str) and target_monitor.strip()
        else str(raw.get("target_monitor", "auto")).strip() or "auto"
    )

    resolved_auto_daemon = (
        auto_start_daemon
        if auto_start_daemon is not None
        else (
            auto_ydotoold
            if auto_ydotoold is not None
            else bool(raw.get("auto_start_daemon", raw.get("auto_ydotoold", True)))
        )
    )
    resolved_zero_trace = (
        zero_trace
        if zero_trace is not None
        else (
            ephemeral
            if ephemeral is not None
            else bool(raw.get("zero_trace", raw.get("ephemeral", False)))
        )
    )

    return RemoteConfig(
        host=host if host is not None else str(raw.get("host", DEFAULT_HOST)),
        port=resolved_port,
        random_port=resolved_random_port,
        token=token if token is not None else str(raw.get("token", secrets.token_urlsafe(16))),
        lock_ip=lock_ip if lock_ip is not None else bool(raw.get("lock_ip", True)),
        title=resolved_title,
        auto_title_mode=(
            auto_title_mode if auto_title_mode is not None else str(raw.get("auto_title_mode", "off"))
        ),
        mode=selected_mode,
        backend=backend if backend is not None else str(raw.get("backend", "auto")),
        auto_start_daemon=resolved_auto_daemon,
        actions=actions,
        swipe_left_action=swipe_left,
        swipe_right_action=swipe_right,
        total_slides=total_slides if total_slides is not None else raw.get("total_slides"),
        initial_slide=initial_slide if initial_slide is not None else raw.get("initial_slide", 1),
        jump_mode=jump_mode if jump_mode is not None else str(raw.get("jump_mode", "digits_enter")),
        jump_mode_auto=(jump_mode is None and "jump_mode" not in raw),
        deck_path=deck_path if deck_path is not None else raw.get("deck_path"),
        presentation_hud=raw.get("presentation_hud"),
        pointer_mode=raw.get("pointer_mode") if "pointer_mode" in raw else raw.get("touchpad_mode"),
        admin_mode=(
            admin_mode
            if admin_mode is not None
            else str(raw.get("admin_mode", "password" if admin_password else "first"))
        ),
        admin_password=(admin_password if admin_password is not None else raw.get("admin_password")),
        join_pin=(join_pin if join_pin is not None else raw.get("join_pin")),
        transfer_password=(
            transfer_password if transfer_password is not None else raw.get("transfer_password")
        ),
        transfer_timeout=resolved_timeout,
        tls=tls if tls is not None else bool(raw.get("tls", True)),
        tls_cert=tls_cert if tls_cert is not None else raw.get("tls_cert"),
        tls_key=tls_key if tls_key is not None else raw.get("tls_key"),
        enable_preview=(
            enable_preview if enable_preview is not None else bool(raw.get("enable_preview", True))
        ),
        enable_overlay=(
            enable_overlay if enable_overlay is not None else bool(raw.get("enable_overlay", True))
        ),
        rehearsal_mode=(
            rehearsal_mode if rehearsal_mode is not None else bool(raw.get("rehearsal_mode", False))
        ),
        target_minutes=(target_minutes if target_minutes is not None else raw.get("target_minutes")),
        qa_enabled=(qa_enabled if qa_enabled is not None else bool(raw.get("qa_enabled", False))),
        qa_moderation=bool(raw.get("qa_moderation", False)),
        client_paint_enabled=bool(raw.get("client_paint_enabled", False)),
        auto_viewer_on_connect=bool(raw.get("auto_viewer_on_connect", False)),
        max_clients=int(raw.get("max_clients", 0)),
        clipboard_enabled=bool(raw.get("clipboard_enabled", False)),
        trusted_proxies=resolved_proxies,
        target_monitor=resolved_monitor,
        enable_mdns=(enable_mdns if enable_mdns is not None else bool(raw.get("enable_mdns", False))),
        mdns_name=(mdns_name if mdns_name is not None else str(raw.get("mdns_name", DEFAULT_MDNS_NAME))),
        join_policy=(join_policy if join_policy is not None else str(raw.get("join_policy", "allow"))),
        trust_store_path=(
            trust_store_path if trust_store_path is not None else raw.get("trust_store_path")
        ),
        use_trust_store=(
            use_trust_store if use_trust_store is not None else bool(raw.get("use_trust_store", True))
        ),
        purge_on_exit=(
            purge_on_exit if purge_on_exit is not None else bool(raw.get("purge_on_exit", False))
        ),
        ephemeral=resolved_zero_trace,
        webhooks=tuple(
            str(u).strip()
            for u in (
                webhooks
                if webhooks is not None
                else (raw["webhooks"] if isinstance(raw.get("webhooks"), list | tuple) else ())
            )
            if str(u).strip()
        ),
        webhook_secret=(
            str(webhook_secret).strip()
            if webhook_secret is not None
            else str(raw.get("webhook_secret") or "").strip()
        ),
        keyboard_shortcuts=_parse_keyboard_shortcuts(raw.get("keyboard_shortcuts")),
    )
