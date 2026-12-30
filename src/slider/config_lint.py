"""Portable config linting (line-level diagnostics), schema migrations, and safe backups."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import difflib
import json
from pathlib import Path
import re
import tomllib
from typing import Any

from ._security import atomic_write_text
from .config import (
    VALID_ADMIN_MODES,
    VALID_JOIN_POLICIES,
    VALID_JUMP_MODES,
    build_config,
)

CONFIG_SCHEMA_VERSION = 2

DEPRECATED_KEY_MAP: dict[str, str] = {
    "profile": "mode",
    "profiles": "modes",
    "ip_lock": "lock_ip",
    "admin_pass": "admin_password",
    "mdns": "enable_mdns",
    "pin_viewer": "auto_viewer_on_connect",
    "ephemeral": "zero_trace",
    "auto_ydotoold": "auto_start_daemon",
}

REMOVED_KEY_WARNINGS: dict[str, str] = {
    "retention_minutes": "Periodic retention timer was removed; use 'purge_on_exit = true' instead.",
    "scroll_mode": "Scroll direction is now configured per client in the Web UI Settings.",
}

KNOWN_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "host",
        "port",
        "token",
        "mode",
        "title",
        "auto_title_mode",
        "backend",
        "lock_ip",
        "admin_mode",
        "admin_password",
        "join_pin",
        "join_policy",
        "auto_viewer_on_connect",
        "max_clients",
        "client_paint_enabled",
        "clipboard_enabled",
        "trusted_proxies",
        "target_monitor",
        "trusted_devices_path",
        "trust_store_path",
        "trust_store_enabled",
        "use_trust_store",
        "random_port",
        "auto_start_daemon",
        "transfer_password",
        "transfer_timeout",
        "initial_slide",
        "total_slides",
        "purge_on_exit",
        "zero_trace",
        "jump_mode",
        "keyboard_shortcuts",
        "swipe_left_action",
        "swipe_right_action",
        "deck_path",
        "preview_enabled",
        "enable_preview",
        "overlay_enabled",
        "enable_overlay",
        "rehearsal_enabled",
        "rehearsal_mode",
        "target_minutes",
        "qa_enabled",
        "qa_moderation",
        "enable_mdns",
        "mdns_name",
        "tls",
        "tls_cert",
        "tls_key",
        "webhooks",
        "webhook_secret",
        "actions",
        "modes",
        "server",
        "security",
        "presentation",
    }
)


@dataclass(frozen=True, slots=True)
class LintDiagnostic:
    """Single line-indexed diagnostic produced by ``lint_config_file``."""

    severity: str  # "error" | "warning"
    line: int | None
    key: str
    message: str
    suggestion: str = ""

    def format_line(self) -> str:
        loc = f"line {self.line}" if self.line is not None else "global"
        key_part = f" [{self.key}]" if self.key else ""
        hint = f" -> {self.suggestion}" if self.suggestion else ""
        return f"{self.severity.upper()} ({loc}){key_part}: {self.message}{hint}"


@dataclass(slots=True)
class ConfigLintReport:
    """Structured result of linting a TOML or JSON Slider config file."""

    path: Path
    schema_version: int
    diagnostics: list[LintDiagnostic] = field(default_factory=list)

    @property
    def errors(self) -> list[LintDiagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    @property
    def warnings(self) -> list[LintDiagnostic]:
        return [d for d in self.diagnostics if d.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors


def _find_key_line(source: str, key: str, *, is_json: bool) -> int | None:
    if is_json:
        pat = re.compile(rf'^\s*"{re.escape(key)}"\s*:')
    else:
        pat = re.compile(rf"^\s*{re.escape(key)}\s*=|^\s*\[{re.escape(key)}(?:\.|])")
    for idx, line in enumerate(source.splitlines(), start=1):
        if pat.search(line):
            return idx
    return None


def _parse_raw_config(path: Path, text: str) -> tuple[dict[str, Any] | None, LintDiagnostic | None]:
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            raw = json.loads(text)
        elif suffix == ".toml":
            raw = tomllib.loads(text)
        else:
            return None, LintDiagnostic(
                severity="error",
                line=1,
                key="",
                message=f"Unsupported config extension {suffix!r}; expected .toml or .json.",
            )
    except json.JSONDecodeError as exc:
        return None, LintDiagnostic(
            severity="error",
            line=exc.lineno,
            key="",
            message=f"JSON syntax error at column {exc.colno}: {exc.msg}",
        )
    except tomllib.TOMLDecodeError as exc:
        msg = str(exc)
        m = re.search(r"line\s+(\d+)", msg)
        lineno = int(m.group(1)) if m else None
        return None, LintDiagnostic(
            severity="error",
            line=lineno,
            key="",
            message=f"TOML syntax error: {msg}",
        )
    if not isinstance(raw, dict):
        return None, LintDiagnostic(
            severity="error",
            line=1,
            key="",
            message="Config root must be a table/object.",
        )
    return raw, None


def _validate_policy_values(
    raw: dict[str, Any], source: str, *, is_json: bool, diags: list[LintDiagnostic]
) -> None:
    enum_checks: list[tuple[str, frozenset[str]]] = [
        ("admin_mode", VALID_ADMIN_MODES),
        ("join_policy", VALID_JOIN_POLICIES),
        ("jump_mode", VALID_JUMP_MODES),
    ]
    for key, allowed in enum_checks:
        if key in raw and isinstance(raw[key], str) and raw[key].strip().lower() not in allowed:
            diags.append(
                LintDiagnostic(
                    severity="error",
                    line=_find_key_line(source, key, is_json=is_json),
                    key=key,
                    message=f"Invalid value {raw[key]!r}.",
                    suggestion=f"Use one of: {', '.join(sorted(allowed))}",
                )
            )

    if raw.get("lock_ip") is False and str(raw.get("join_policy", "allow")).lower() == "allow":
        diags.append(
            LintDiagnostic(
                severity="warning",
                line=_find_key_line(source, "lock_ip", is_json=is_json),
                key="lock_ip",
                message="Multi-device mode (lock_ip=false) with join_policy='allow' lets any LAN device with the URL control slides.",
                suggestion='Consider setting join_policy = "viewer" or "muted" for public talks.',
            )
        )


def lint_config_file(path: Path) -> ConfigLintReport:
    """Validate a TOML/JSON config file with line-level error/warning diagnostics."""
    if not path.is_file():
        return ConfigLintReport(
            path=path,
            schema_version=0,
            diagnostics=[
                LintDiagnostic(
                    severity="error", line=None, key="", message=f"Config file not found: {path}"
                )
            ],
        )

    text = path.read_text(encoding="utf-8")
    is_json = path.suffix.lower() == ".json"
    raw, syntax_err = _parse_raw_config(path, text)
    if syntax_err is not None or raw is None:
        return ConfigLintReport(
            path=path,
            schema_version=0,
            diagnostics=[syntax_err] if syntax_err else [],
        )

    diags: list[LintDiagnostic] = []
    schema_ver = int(raw.get("schema_version", 1)) if isinstance(raw.get("schema_version"), int) else 1
    if "schema_version" not in raw:
        diags.append(
            LintDiagnostic(
                severity="warning",
                line=1,
                key="schema_version",
                message="Missing 'schema_version'; assuming legacy v1 schema.",
                suggestion=f"Run `slider config migrate {path}` to upgrade to schema_version = {CONFIG_SCHEMA_VERSION}.",
            )
        )
    elif schema_ver > CONFIG_SCHEMA_VERSION:
        diags.append(
            LintDiagnostic(
                severity="warning",
                line=_find_key_line(source=text, key="schema_version", is_json=is_json),
                key="schema_version",
                message=f"Config schema_version={schema_ver} is newer than supported v{CONFIG_SCHEMA_VERSION}.",
            )
        )

    for key in raw:
        if key in DEPRECATED_KEY_MAP:
            replacement = DEPRECATED_KEY_MAP[key]
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    line=_find_key_line(text, key, is_json=is_json),
                    key=key,
                    message=f"Deprecated key {key!r}.",
                    suggestion=f"Rename to {replacement!r} (or run `slider config migrate`).",
                )
            )
        elif key in REMOVED_KEY_WARNINGS:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    line=_find_key_line(text, key, is_json=is_json),
                    key=key,
                    message=f"Deprecated key {key!r} is ignored.",
                    suggestion=REMOVED_KEY_WARNINGS[key],
                )
            )
        elif key not in KNOWN_TOP_LEVEL_KEYS:
            diags.append(
                LintDiagnostic(
                    severity="warning",
                    line=_find_key_line(text, key, is_json=is_json),
                    key=key,
                    message=f"Unknown top-level key {key!r} will be ignored.",
                )
            )

    _validate_policy_values(raw, text, is_json=is_json, diags=diags)

    # Full semantic validation via build_config if no syntax errors.
    if not any(d.severity == "error" for d in diags):
        try:
            build_config(config_path=path)
        except Exception as exc:
            diags.append(LintDiagnostic(severity="error", line=None, key="", message=str(exc)))

    return ConfigLintReport(path=path, schema_version=schema_ver, diagnostics=diags)


def _migrate_toml_text(text: str) -> tuple[str, list[str]]:
    changes: list[str] = []
    lines = text.splitlines()
    out_lines: list[str] = []
    has_schema = any(re.match(r"^\s*schema_version\s*=", ln) for ln in lines)

    for ln in lines:
        updated = ln
        for old_key, new_key in DEPRECATED_KEY_MAP.items():
            m = re.match(rf"^(\s*){re.escape(old_key)}(\s*=.*)$", updated)
            if m:
                updated = f"{m.group(1)}{new_key}{m.group(2)}"
                changes.append(f"Renamed key '{old_key}' -> '{new_key}'")
                break
            m_tbl = re.match(rf"^(\s*\[){re.escape(old_key)}(\..*|\].*)$", updated)
            if m_tbl:
                updated = f"{m_tbl.group(1)}{new_key}{m_tbl.group(2)}"
                changes.append(f"Renamed table '[{old_key}]' -> '[{new_key}]'")
                break
        m_ver = re.match(r"^(\s*schema_version\s*=\s*)\d+(.*)$", updated)
        if m_ver:
            new_ver_line = f"{m_ver.group(1)}{CONFIG_SCHEMA_VERSION}{m_ver.group(2)}"
            if new_ver_line != updated:
                updated = new_ver_line
                changes.append(f"Updated schema_version -> {CONFIG_SCHEMA_VERSION}")
        out_lines.append(updated)

    if not has_schema:
        out_lines.insert(0, f"schema_version = {CONFIG_SCHEMA_VERSION}")
        changes.insert(0, f"Added schema_version = {CONFIG_SCHEMA_VERSION}")

    return "\n".join(out_lines) + "\n", changes


def _migrate_json_text(text: str) -> tuple[str, list[str]]:
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("JSON config root must be an object.")
    changes: list[str] = []
    migrated: dict[str, Any] = {"schema_version": CONFIG_SCHEMA_VERSION}
    if raw.get("schema_version") != CONFIG_SCHEMA_VERSION:
        changes.append(f"Set schema_version = {CONFIG_SCHEMA_VERSION}")
    for key, val in raw.items():
        if key == "schema_version":
            continue
        if key in DEPRECATED_KEY_MAP:
            new_key = DEPRECATED_KEY_MAP[key]
            if new_key not in raw:
                migrated[new_key] = val
                changes.append(f"Renamed key '{key}' -> '{new_key}'")
            else:
                changes.append(f"Dropped duplicate deprecated key '{key}' (kept '{new_key}')")
        else:
            migrated[key] = val
    return json.dumps(migrated, indent=2) + "\n", changes


def migrate_config_file(
    path: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Migrate a TOML/JSON config file to ``CONFIG_SCHEMA_VERSION`` with unified diff & `.bak` backup."""
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    original = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".toml":
        updated, changes = _migrate_toml_text(original)
    elif suffix == ".json":
        updated, changes = _migrate_json_text(original)
    else:
        raise ValueError(f"Unsupported config extension {suffix!r}; expected .toml or .json.")

    diff_text = "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=str(path),
            tofile=f"{path} (migrated)",
        )
    )

    backup_path: Path | None = None
    if not dry_run and updated != original:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = path.with_name(f"{path.name}.{stamp}.bak")
        atomic_write_text(backup_path, original)
        atomic_write_text(path, updated)

    return {
        "path": str(path),
        "changed": updated != original,
        "dry_run": dry_run,
        "backup_path": str(backup_path) if backup_path is not None else None,
        "changes": changes,
        "diff": diff_text,
    }
