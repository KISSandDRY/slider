"""Design tokens, QPalette builder, QSS stylesheet generator, and GUI preferences."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from .._search import normalize_search_mode
from .._security import atomic_write_private_json
from ..retention import default_prefs_path
from .i18n import normalize_language

logger = logging.getLogger(__name__)

VALID_THEMES: tuple[str, ...] = ("system", "dark", "light", "high_contrast")
VALID_UI_PROFILES: tuple[str, ...] = ("simple", "advanced")
_QSS_CACHE: dict[tuple[str, int], str] = {}
_RGBA_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9]*\.?[0-9]+))?\s*\)$",
    re.IGNORECASE,
)


def parse_qcolor(color_str: str, qt_gui: Any) -> Any:
    """Parse both ``#RRGGBB`` hex and CSS ``rgba(r, g, b, a)`` into a valid ``QColor``."""
    raw = (color_str or "").strip()
    m = _RGBA_RE.match(raw)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        alpha_raw = m.group(4)
        a = round(max(0.0, min(1.0, float(alpha_raw))) * 255) if alpha_raw is not None else 255
        return qt_gui.QColor(r, g, b, a)
    col = qt_gui.QColor(raw)
    return col if col.isValid() else qt_gui.QColor("#2563eb")


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    """Visual token palette aligned with ``src/slider/web/tokens.css``."""

    name: str
    is_dark: bool
    bg: str
    surface: str
    surface_2: str
    surface_well: str
    border: str
    border_strong: str
    text: str
    text_on_accent: str
    muted: str
    accent: str
    accent_hover: str
    accent_soft: str
    accent_border: str
    accent_text: str
    ok: str
    ok_bg: str
    ok_border: str
    ok_text: str
    warn: str
    warn_bg: str
    warn_border: str
    warn_text: str
    err: str
    err_bg: str
    err_border: str
    err_text: str
    info: str
    info_bg: str
    info_border: str
    info_text: str
    nav_bg: str
    nav_pill: str
    chart_grid: str
    border_width: int = 1


THEMES: dict[str, ThemeTokens] = {
    "dark": ThemeTokens(
        name="dark",
        is_dark=True,
        bg="#0f1115",
        surface="#181c23",
        surface_2="#222834",
        surface_well="#090b0f",
        border="rgba(255, 255, 255, 0.12)",
        border_strong="rgba(255, 255, 255, 0.22)",
        text="#f3f5f8",
        text_on_accent="#ffffff",
        muted="#98a2b3",
        accent="#2563eb",
        accent_hover="#3b82f6",
        accent_soft="rgba(59, 130, 246, 0.18)",
        accent_border="rgba(59, 130, 246, 0.52)",
        accent_text="#93c5fd",
        ok="#22c55e",
        ok_bg="rgba(34, 197, 94, 0.15)",
        ok_border="rgba(74, 222, 128, 0.42)",
        ok_text="#86efac",
        warn="#f59e0b",
        warn_bg="rgba(245, 158, 11, 0.16)",
        warn_border="rgba(251, 191, 36, 0.45)",
        warn_text="#fde68a",
        err="#ef4444",
        err_bg="rgba(239, 68, 68, 0.18)",
        err_border="rgba(248, 113, 113, 0.48)",
        err_text="#fca5a5",
        info="#38bdf8",
        info_bg="rgba(56, 189, 248, 0.16)",
        info_border="rgba(56, 189, 248, 0.45)",
        info_text="#7dd3fc",
        nav_bg="#12161d",
        nav_pill="rgba(59, 130, 246, 0.22)",
        chart_grid="#273042",
    ),
    "light": ThemeTokens(
        name="light",
        is_dark=False,
        bg="#f4f6fa",
        surface="#ffffff",
        surface_2="#e7ecf3",
        surface_well="#eef2f7",
        border="rgba(15, 23, 42, 0.14)",
        border_strong="rgba(15, 23, 42, 0.26)",
        text="#0f172a",
        text_on_accent="#ffffff",
        muted="#475569",
        accent="#1d4ed8",
        accent_hover="#1e40af",
        accent_soft="rgba(29, 78, 216, 0.12)",
        accent_border="rgba(29, 78, 216, 0.45)",
        accent_text="#1d4ed8",
        ok="#15803d",
        ok_bg="rgba(21, 128, 61, 0.11)",
        ok_border="rgba(21, 128, 61, 0.35)",
        ok_text="#166534",
        warn="#b45309",
        warn_bg="rgba(180, 83, 9, 0.11)",
        warn_border="rgba(180, 83, 9, 0.38)",
        warn_text="#92400e",
        err="#dc2626",
        err_bg="rgba(220, 38, 38, 0.11)",
        err_border="rgba(220, 38, 38, 0.38)",
        err_text="#991b1b",
        info="#0369a1",
        info_bg="rgba(3, 105, 161, 0.11)",
        info_border="rgba(3, 105, 161, 0.36)",
        info_text="#075985",
        nav_bg="#edf1f7",
        nav_pill="rgba(29, 78, 216, 0.14)",
        chart_grid="#cbd5e1",
    ),
    "high_contrast": ThemeTokens(
        name="high_contrast",
        is_dark=True,
        bg="#000000",
        surface="#0d0f14",
        surface_2="#161b24",
        surface_well="#000000",
        border="#d1d5db",
        border_strong="#ffffff",
        text="#ffffff",
        text_on_accent="#000000",
        muted="#e2e8f0",
        accent="#60a5fa",
        accent_hover="#93c5fd",
        accent_soft="rgba(96, 165, 250, 0.25)",
        accent_border="#93c5fd",
        accent_text="#93c5fd",
        ok="#4ade80",
        ok_bg="rgba(74, 222, 128, 0.22)",
        ok_border="#4ade80",
        ok_text="#86efac",
        warn="#fde047",
        warn_bg="rgba(253, 224, 71, 0.22)",
        warn_border="#fde047",
        warn_text="#fef08a",
        err="#f87171",
        err_bg="rgba(248, 113, 113, 0.24)",
        err_border="#f87171",
        err_text="#fecaca",
        info="#38bdf8",
        info_bg="rgba(56, 189, 248, 0.22)",
        info_border="#38bdf8",
        info_text="#bae6fd",
        nav_bg="#050608",
        nav_pill="rgba(96, 165, 250, 0.32)",
        chart_grid="#64748b",
        border_width=2,
    ),
}


def _parse_ini_theme_file(path: Path) -> str | None:
    """Inspect a GTK settings.ini or KDE kdeglobals file for an explicit dark/light preference."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    prefer_dark: bool | None = None
    theme_name = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip().lower()
        v = val.strip().strip("\"'").lower()
        if k == "gtk-application-prefer-dark-theme":
            if v in ("1", "true", "yes"):
                prefer_dark = True
            elif v in ("0", "false", "no"):
                prefer_dark = False
        elif k in ("gtk-theme-name", "colorscheme"):
            theme_name = v
    if prefer_dark is True:
        return "dark"
    if theme_name:
        if "dark" in theme_name or "black" in theme_name or "night" in theme_name:
            return "dark"
        if "light" in theme_name:
            return "light"
    return None


def _detect_linux_system_theme(
    *,
    env: dict[str, str] | None = None,
    home: Path | None = None,
) -> str | None:
    """Detect dark/light preference on Linux (Wayland/Sway/Hyprland/GNOME/KDE/XFCE)."""
    environ = env if env is not None else os.environ
    gtk_env = (environ.get("GTK_THEME") or "").strip().lower()
    if gtk_env:
        if ":dark" in gtk_env or gtk_env.endswith("-dark") or "dark" in gtk_env:
            return "dark"
        if ":light" in gtk_env or gtk_env.endswith("-light"):
            return "light"

    home_dir = home if home is not None else Path.home()
    xdg_cfg = Path(environ.get("XDG_CONFIG_HOME") or (home_dir / ".config"))
    for candidate in (
        xdg_cfg / "kdeglobals",
        xdg_cfg / "gtk-4.0" / "settings.ini",
        xdg_cfg / "gtk-3.0" / "settings.ini",
    ):
        found = _parse_ini_theme_file(candidate)
        if found is not None:
            return found

    if env is None and home is None:
        gsettings = shutil.which("gsettings")
        if gsettings:
            try:
                res = subprocess.run(
                    [gsettings, "get", "org.gnome.desktop.interface", "color-scheme"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=0.5,
                    check=False,
                )
                out = res.stdout.strip().strip("'\"").lower()
                if "dark" in out:
                    return "dark"
                if "light" in out:
                    return "light"
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                res = subprocess.run(
                    [gsettings, "get", "org.gnome.desktop.interface", "gtk-theme"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=0.5,
                    check=False,
                )
                out = res.stdout.strip().strip("'\"").lower()
                if "dark" in out:
                    return "dark"
            except (OSError, subprocess.SubprocessError):
                pass
    return None


def detect_system_theme(app: Any = None) -> str:
    """Detect the OS light/dark preference using Qt 6 ``colorScheme()`` + Linux/Windows fallbacks."""
    qt_scheme: str | None = None
    try:
        hints = app.styleHints() if (app is not None and hasattr(app, "styleHints")) else None
        if hints is None:
            from PySide6 import QtGui as _QtGui

            hints = _QtGui.QGuiApplication.styleHints()
        if hints is not None and hasattr(hints, "colorScheme"):
            scheme = hints.colorScheme()
            name = str(getattr(scheme, "name", scheme)).lower()
            if "dark" in name:
                qt_scheme = "dark"
            elif "light" in name:
                qt_scheme = "light"
    except Exception:
        pass

    if qt_scheme == "dark":
        return "dark"

    if sys.platform.startswith("linux"):
        # On Wayland/wlroots (e.g. Sway) without a dark portal bit, Qt often reports Light/Unknown
        # even when GTK_THEME or gtk-3.0/gtk-4.0 settings specify a dark theme.
        linux_pref = _detect_linux_system_theme()
        if linux_pref is not None:
            return linux_pref

    if qt_scheme == "light":
        return "light"

    if sys.platform == "win32":
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return "light" if int(val) == 1 else "dark"
        except Exception:
            pass
    return "dark"


def get_theme(name: str, *, app: Any = None) -> ThemeTokens:
    """Resolve theme name safely (resolving ``'system'`` against OS preference)."""
    cleaned = (name or "").strip().lower()
    if cleaned == "system":
        return THEMES[detect_system_theme(app)]
    return THEMES.get(cleaned, THEMES["dark"])


DEFAULT_UI_FONT_SIZE = 15


@dataclass(slots=True)
class GuiPreferences:
    """Persistent host GUI settings (never written in ``--zero-trace`` mode)."""

    theme: str = "system"
    ui_font_size: int = DEFAULT_UI_FONT_SIZE
    reduce_motion: bool = False
    smooth_scrolling: bool = True
    dev_mode: bool = False
    close_to_tray: bool = True
    tray_hint_shown: bool = False
    check_updates_opt_in: bool = False
    include_prerelease: bool = False
    telemetry_interval_ms: int = 750
    auto_apply_settings: bool = True
    auto_start_server: bool = True
    default_search_mode: str = "regular"
    language: str = "en"
    ui_profile: str = "simple"
    use_native_titlebar: bool = False
    palette_include_settings: bool = True
    palette_include_moderation: bool = True
    palette_search_mode: str = "fuzzy"
    palette_recents: list[str] = field(default_factory=list)

    def normalized(self) -> GuiPreferences:
        theme = self.theme if self.theme in VALID_THEMES else "system"
        font_size = max(11, min(18, int(self.ui_font_size)))
        interval = max(250, min(5000, int(self.telemetry_interval_ms)))
        search_mode = normalize_search_mode(self.default_search_mode)
        palette_search_mode = normalize_search_mode(self.palette_search_mode)
        lang = normalize_language(self.language)
        profile = self.ui_profile if self.ui_profile in VALID_UI_PROFILES else "simple"
        recents = [str(r)[:80] for r in (self.palette_recents or []) if str(r).strip()][:12]
        return GuiPreferences(
            theme=theme,
            ui_font_size=font_size,
            reduce_motion=bool(self.reduce_motion),
            smooth_scrolling=bool(self.smooth_scrolling),
            dev_mode=bool(self.dev_mode),
            close_to_tray=bool(self.close_to_tray),
            tray_hint_shown=bool(self.tray_hint_shown),
            check_updates_opt_in=bool(self.check_updates_opt_in),
            include_prerelease=bool(self.include_prerelease),
            telemetry_interval_ms=interval,
            auto_apply_settings=bool(self.auto_apply_settings),
            auto_start_server=bool(self.auto_start_server),
            default_search_mode=search_mode,
            language=lang,
            ui_profile=profile,
            use_native_titlebar=bool(self.use_native_titlebar),
            palette_include_settings=bool(self.palette_include_settings),
            palette_include_moderation=bool(self.palette_include_moderation),
            palette_search_mode=palette_search_mode,
            palette_recents=recents,
        )


def load_gui_preferences(*, ephemeral: bool = False, path: Path | None = None) -> GuiPreferences:
    """Load persisted GUI preferences, returning safe defaults under ephemeral mode."""
    if ephemeral:
        return GuiPreferences()
    target = path or default_prefs_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return GuiPreferences()
    if not isinstance(raw, dict):
        return GuiPreferences()
    raw_recents = raw.get("palette_recents")
    recents = list(raw_recents) if isinstance(raw_recents, list) else []
    return GuiPreferences(
        theme=str(raw.get("theme") or "system"),
        ui_font_size=int(raw.get("ui_font_size", DEFAULT_UI_FONT_SIZE)),
        reduce_motion=bool(raw.get("reduce_motion", False)),
        smooth_scrolling=bool(raw.get("smooth_scrolling", True)),
        dev_mode=bool(raw.get("dev_mode", False)),
        close_to_tray=bool(raw.get("close_to_tray", True)),
        tray_hint_shown=bool(raw.get("tray_hint_shown", False)),
        check_updates_opt_in=bool(raw.get("check_updates_opt_in", False)),
        include_prerelease=bool(raw.get("include_prerelease", False)),
        telemetry_interval_ms=int(raw.get("telemetry_interval_ms", 750)),
        auto_apply_settings=bool(raw.get("auto_apply_settings", True)),
        auto_start_server=bool(raw.get("auto_start_server", True)),
        default_search_mode=normalize_search_mode(str(raw.get("default_search_mode") or "regular")),
        language=normalize_language(str(raw.get("language") or "en")),
        ui_profile=str(raw.get("ui_profile") or "simple"),
        use_native_titlebar=bool(raw.get("use_native_titlebar", False)),
        palette_include_settings=bool(raw.get("palette_include_settings", True)),
        palette_include_moderation=bool(raw.get("palette_include_moderation", True)),
        palette_search_mode=normalize_search_mode(str(raw.get("palette_search_mode") or "fuzzy")),
        palette_recents=recents,
    ).normalized()


def save_gui_preferences(
    prefs: GuiPreferences, *, ephemeral: bool = False, path: Path | None = None
) -> bool:
    """Atomically persist GUI preferences with ``0o600`` permissions (no-op when ephemeral)."""
    if ephemeral:
        return False
    target = path or default_prefs_path()
    existing: dict[str, Any] = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing["version"] = 1
    existing.update(asdict(prefs.normalized()))
    try:
        atomic_write_private_json(target, existing)
        return True
    except OSError as exc:
        logger.debug("Could not persist GUI preferences %s: %s", target, exc)
        return False


def build_palette(tokens: ThemeTokens, qt_gui: Any) -> Any:
    """Construct a native Qt ``QPalette`` matching *tokens*."""
    qcolor = qt_gui.QColor
    qpalette = qt_gui.QPalette
    pal = qpalette()
    pal.setColor(qpalette.ColorRole.Window, qcolor(tokens.bg))
    pal.setColor(qpalette.ColorRole.WindowText, qcolor(tokens.text))
    pal.setColor(qpalette.ColorRole.Base, qcolor(tokens.surface_well))
    pal.setColor(qpalette.ColorRole.AlternateBase, qcolor(tokens.surface))
    pal.setColor(qpalette.ColorRole.ToolTipBase, qcolor(tokens.surface_2))
    pal.setColor(qpalette.ColorRole.ToolTipText, qcolor(tokens.text))
    pal.setColor(qpalette.ColorRole.Text, qcolor(tokens.text))
    pal.setColor(qpalette.ColorRole.Button, qcolor(tokens.surface_2))
    pal.setColor(qpalette.ColorRole.ButtonText, qcolor(tokens.text))
    pal.setColor(qpalette.ColorRole.Highlight, qcolor(tokens.accent))
    pal.setColor(qpalette.ColorRole.HighlightedText, qcolor(tokens.text_on_accent))
    pal.setColor(qpalette.ColorRole.PlaceholderText, qcolor(tokens.muted))
    return pal


def build_stylesheet(tokens: ThemeTokens, *, font_size: int = DEFAULT_UI_FONT_SIZE) -> str:
    """Generate the curated Design-Token QSS stylesheet scaled cleanly to *font_size*."""
    bw = tokens.border_width
    fs = max(11, min(18, int(font_size)))
    title_fs = fs + 7
    card_fs = fs + 1
    muted_fs = max(10, fs - 1)
    eyebrow_fs = max(10, fs - 2)
    metric_fs = fs + 7
    mono_fs = max(10, fs - 1)
    pill_fs = max(10, fs - 2)
    btn_min_h = fs + 6
    chip_min_h = max(18, muted_fs + 5)
    card_hover_bg = (
        "#141922" if tokens.name == "high_contrast" else ("#1d222b" if tokens.is_dark else "#f8fafc")
    )
    return f"""
QMainWindow, QDialog {{
    background: {tokens.bg};
    color: {tokens.text};
    font-family: "Inter", "Segoe UI", "Cantarell", "Noto Sans", sans-serif;
    font-size: {fs}px;
}}
QMenuBar {{
    background: {tokens.nav_bg};
    color: {tokens.muted};
    border-bottom: {bw}px solid {tokens.border};
    padding: 3px 8px;
    spacing: 4px;
}}
QMenuBar::item {{
    background: transparent;
    color: {tokens.text};
    padding: 5px 11px;
    border-radius: 6px;
    font-size: {muted_fs}px;
    font-weight: 600;
}}
QMenuBar::item:selected {{
    background: transparent;
    color: {tokens.text};
}}
QMenuBar::item:pressed {{
    background: transparent;
    color: {tokens.accent_text};
}}
QWidget {{
    color: {tokens.text};
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QFrame#TopBar {{
    background: {tokens.nav_bg};
    border-bottom: {bw}px solid {tokens.border};
}}
QFrame#NavRail {{
    background: {tokens.nav_bg};
    border-right: {bw}px solid {tokens.border};
}}
QFrame#Card {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border};
    border-radius: 12px;
}}
QFrame#SubCard {{
    background: {tokens.surface_well};
    border: {bw}px solid {tokens.border};
    border-radius: 10px;
}}
QFrame#QrCard {{
    background: #ffffff;
    border: 2px solid {tokens.accent_border};
    border-radius: 14px;
}}
QFrame#ToastFrame {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 10px;
}}
QFrame#HintPopupCard {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 10px;
}}
QFrame#ModePreviewCard {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.accent_border};
    border-radius: 12px;
}}
QFrame#DialogCard {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 14px;
}}
QFrame#EmptyState {{
    background: {tokens.surface_well};
    border: 1px dashed {tokens.border_strong};
    border-radius: 12px;
}}
QFrame#PaletteFrame {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 14px;
}}
QFrame#QaActionDivider {{
    background: {tokens.border};
    border: none;
    max-height: 1px;
}}
QLabel#PageTitle {{
    font-size: {title_fs}px;
    font-weight: 700;
    color: {tokens.text};
}}
QLabel#CardTitle {{
    font-size: {card_fs}px;
    font-weight: 700;
    color: {tokens.text};
}}
QLabel#SectionEyebrow {{
    font-size: {eyebrow_fs}px;
    font-weight: 700;
    color: {tokens.muted};
    letter-spacing: 0.6px;
}}
QLabel#MutedLabel {{
    color: {tokens.muted};
    font-size: {muted_fs}px;
}}
QLabel#MetricValue {{
    font-size: {metric_fs}px;
    font-weight: 700;
    font-family: "JetBrains Mono", "Cascadia Mono", "Consolas", monospace;
    color: {tokens.text};
}}
QLabel#MonoLabel {{
    font-family: "JetBrains Mono", "Cascadia Mono", "Consolas", monospace;
    font-size: {mono_fs}px;
    color: {tokens.accent_text};
}}
QLabel#PillBadge {{
    border-radius: 9px;
    padding: 3px 10px;
    font-size: {pill_fs}px;
    font-weight: 700;
}}
QPushButton {{
    background: {tokens.surface_2};
    color: {tokens.text};
    border: {bw}px solid {tokens.border};
    border-radius: 9px;
    padding: 6px 14px;
    font-weight: 600;
    min-height: {btn_min_h}px;
    qproperty-iconSize: 18px 18px;
}}
QPushButton[headerPower="true"] {{
    qproperty-iconSize: 28px 20px;
}}
QPushButton:focus {{
    outline: none;
    border: {bw}px solid {tokens.accent_border};
}}
QPushButton#ToastCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0px;
    min-height: 0px;
    min-width: 0px;
}}
QPushButton#ChipBtn {{
    background: {tokens.surface_2};
    color: {tokens.text};
    border: {bw}px solid {tokens.border};
    border-radius: 8px;
    padding: 5px 12px;
    font-size: {muted_fs}px;
    font-weight: 600;
    min-height: {chip_min_h}px;
    qproperty-iconSize: 17px 17px;
}}
QPushButton#TogglePillBtn {{
    background: {tokens.surface_2};
    color: {tokens.muted};
    border: {bw}px solid {tokens.border};
    border-radius: 9px;
    padding: 5px 12px;
    font-size: {muted_fs}px;
    font-weight: 600;
    min-height: {chip_min_h}px;
}}
QPushButton#TogglePillBtn:checked {{
    background: {tokens.accent};
    color: {tokens.text_on_accent};
    border-color: {tokens.accent_hover};
    font-weight: 700;
}}
QPushButton:disabled {{
    color: {tokens.muted};
    background: {tokens.surface_well};
    border-color: {tokens.border};
}}
QPushButton#PrimaryBtn {{
    background: {tokens.accent};
    color: {tokens.text_on_accent};
    border: {bw}px solid {tokens.accent_hover};
}}
QPushButton#PrimaryBtn:disabled {{
    background: {tokens.surface_2};
    color: {tokens.muted};
    border-color: {tokens.border};
}}
QPushButton#DangerBtn {{
    background: {tokens.err_bg};
    color: {tokens.err_text};
    border: {bw}px solid {tokens.err_border};
    padding: 5px 12px;
    min-height: {chip_min_h}px;
}}
QPushButton#WarnBtn {{
    background: {tokens.warn_bg};
    color: {tokens.warn_text};
    border: {bw}px solid {tokens.warn_border};
    padding: 5px 12px;
    min-height: {chip_min_h}px;
}}
QPushButton#GhostBtn {{
    background: transparent;
    border: {bw}px solid transparent;
    padding: 5px 10px;
    min-height: {chip_min_h}px;
}}
QPushButton#HelpHintBtn {{
    background: {tokens.surface_2};
    color: {tokens.muted};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 12px;
    padding: 0px;
    min-height: 24px;
    max-height: 24px;
    min-width: 24px;
    max-width: 24px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#HelpHintBtn:hover {{
    background: {tokens.accent_soft};
    color: {tokens.accent_text};
    border-color: {tokens.accent_border};
}}
QPushButton#NavItemBtn {{
    background: transparent;
    border: none;
    border-radius: 10px;
    padding: 9px 12px;
    text-align: left;
    font-weight: 600;
    color: {tokens.muted};
}}
QPushButton#NavItemBtn[collapsed="true"] {{
    padding: 9px 0px;
    text-align: center;
}}
QPushButton#NavItemBtn[active="true"] {{
    background: transparent;
    color: {tokens.text};
    font-weight: 700;
}}
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
    background: {tokens.surface_well};
    color: {tokens.text};
    border: {bw}px solid {tokens.border};
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: {tokens.accent};
    selection-color: {tokens.text_on_accent};
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {tokens.border_strong};
}}
QComboBox {{
    background: {tokens.surface_well};
    color: {tokens.text};
    border: {bw}px solid {tokens.border};
    border-radius: 8px;
    padding: 6px 30px 6px 10px;
}}
QComboBox:hover {{
    border-color: {tokens.accent_border};
    background: {tokens.surface_2};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {{
    border: {bw}px solid {tokens.border_strong};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    width: 0px;
    height: 0px;
    border: none;
}}
QComboBox QAbstractItemView {{
    background: {tokens.surface};
    color: {tokens.text};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 10px;
    outline: none;
    padding: 4px;
}}
QComboBox QAbstractItemView::item {{
    border-radius: 6px;
    padding: 6px 10px;
    min-height: 22px;
    margin: 1px 0px;
}}
QComboBox QAbstractItemView::item:hover {{
    background: {tokens.surface_2};
    color: {tokens.text};
}}
QComboBox QAbstractItemView::item:selected {{
    background: {tokens.accent};
    color: {tokens.text_on_accent};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1px solid {tokens.border};
    border-bottom: 1px solid {tokens.border};
    border-top-right-radius: 7px;
    background: {tokens.surface_2};
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border-left: 1px solid {tokens.border};
    border-bottom-right-radius: 7px;
    background: {tokens.surface_2};
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {tokens.accent_soft};
}}
QSpinBox::up-arrow, QSpinBox::down-arrow,
QDoubleSpinBox::up-arrow, QDoubleSpinBox::down-arrow {{
    width: 0px;
    height: 0px;
    border: none;
    image: none;
}}
QCheckBox {{
    spacing: 8px;
    color: {tokens.text};
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: {bw}px solid {tokens.border_strong};
    background: {tokens.surface_well};
}}
QCheckBox:hover::indicator {{
    border-color: {tokens.accent_border};
}}
QCheckBox::indicator:checked {{
    background: {tokens.accent};
    border-color: {tokens.accent_hover};
}}
QTableView, QListView, QTreeView {{
    background: {tokens.surface_well};
    alternate-background-color: {tokens.surface};
    color: {tokens.text};
    border: {bw}px solid {tokens.border};
    border-radius: 10px;
    gridline-color: {tokens.border};
    selection-background-color: {tokens.accent_soft};
    selection-color: {tokens.text};
    outline: none;
}}
QHeaderView {{
    background: transparent;
    border-top-left-radius: 9px;
    border-top-right-radius: 9px;
}}
QHeaderView::section {{
    background: {tokens.surface};
    color: {tokens.muted};
    border: none;
    border-right: 1px solid {tokens.border_strong};
    border-bottom: {bw}px solid {tokens.border};
    padding: 7px 10px;
    font-size: {eyebrow_fs}px;
    font-weight: 700;
}}
QHeaderView::section:first {{
    border-top-left-radius: 9px;
}}
QHeaderView::section:last {{
    border-right: none;
    border-top-right-radius: 9px;
}}
QHeaderView::section:hover {{
    background: {tokens.surface_2};
    color: {tokens.text};
}}
QTabWidget::pane {{
    border: none;
    background: transparent;
    padding-top: 8px;
    margin-top: 2px;
}}
QTabBar {{
    qproperty-drawBase: 0;
}}
QTabBar::tab {{
    background: transparent;
    color: {tokens.muted};
    padding: 7px 14px;
    border: 1px solid transparent;
    border-radius: 8px;
    margin-right: 4px;
    margin-bottom: 6px;
    font-weight: 600;
}}
QTabBar::tab:hover {{
    background: {tokens.surface_2};
    border-color: {tokens.border};
    color: {tokens.text};
}}
QTabBar::tab:selected {{
    background: {tokens.accent_soft};
    border-color: {tokens.accent_border};
    color: {tokens.accent_text};
}}
QProgressBar {{
    background: {tokens.surface_well};
    border: {bw}px solid {tokens.border};
    border-radius: 6px;
    text-align: center;
    height: 10px;
    color: {tokens.text};
    font-size: 10px;
}}
QProgressBar::chunk {{
    background: {tokens.accent};
    border-radius: 5px;
}}
QSplitter::handle {{
    background: {tokens.border};
    width: 2px;
    height: 2px;
}}
QScrollBar:vertical {{
    background: transparent;
    border: none;
    width: 11px;
    padding: 2px;
}}
QScrollBar::handle:vertical {{
    background: transparent;
    border-radius: 4px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{
    background: transparent;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    border: none;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
    height: 0px;
    border: none;
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    border: none;
    height: 11px;
    padding: 2px;
}}
QScrollBar::handle:horizontal {{
    background: transparent;
    border-radius: 4px;
    min-width: 32px;
}}
QScrollBar::handle:horizontal:hover {{
    background: transparent;
}}
QToolTip {{
    background: {tokens.surface_2};
    color: {tokens.text};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 6px;
    padding: 5px 8px;
}}
QMenu {{
    background: {tokens.surface};
    color: {tokens.text};
    border: {bw}px solid {tokens.border_strong};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    padding: 6px 16px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background: {tokens.accent_soft};
    color: {tokens.text};
}}
QStatusBar {{
    background: {tokens.nav_bg};
    color: {tokens.muted};
    border-top: {bw}px solid {tokens.border};
    padding: 0px 8px;
    min-height: 28px;
}}
QStatusBar::item {{
    border: none;
}}
QLabel#StatusBarItem {{
    color: {tokens.muted};
    font-size: {pill_fs}px;
    padding: 0px 6px;
}}
QLabel#StatusBarStrong {{
    color: {tokens.text};
    font-size: {pill_fs}px;
    font-weight: 600;
    padding: 0px 6px;
}}
QLabel#StatusBarSep {{
    color: {tokens.border_strong};
    font-size: {pill_fs}px;
}}
QPushButton#FilterChip {{
    background: {tokens.surface_well};
    color: {tokens.muted};
    border: {bw}px solid {tokens.border};
    border-radius: 10px;
    padding: 4px 12px;
    font-size: {pill_fs}px;
    font-weight: 600;
    min-height: 22px;
}}
QPushButton#FilterChip:hover {{
    background: {tokens.surface_2};
    border-color: {tokens.border_strong};
    color: {tokens.text};
}}
QPushButton#FilterChip:checked {{
    background: {tokens.accent_soft};
    border-color: {tokens.accent_border};
    color: {tokens.accent_text};
}}
QFrame#ClientCard {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border};
    border-radius: 12px;
}}
QFrame#ClientCard:hover {{
    background: {card_hover_bg};
    border-color: {tokens.border_strong};
}}
QFrame#ClientCard[selected="true"] {{
    background: {card_hover_bg};
    border: {bw}px solid {tokens.accent_border};
}}
QFrame#SettingsOutline {{
    background: {tokens.surface};
    border: {bw}px solid {tokens.border};
    border-radius: 12px;
}}
QPushButton#OutlineItemBtn {{
    background: transparent;
    color: {tokens.muted};
    border: none;
    border-radius: 8px;
    padding: 6px 10px;
    text-align: left;
    font-size: {muted_fs}px;
    font-weight: 600;
    min-height: {chip_min_h}px;
}}
QPushButton#OutlineItemBtn:hover {{
    background: {tokens.surface_2};
    color: {tokens.text};
}}
QPushButton#OutlineItemBtn[active="true"] {{
    background: {tokens.accent_soft};
    color: {tokens.accent_text};
    font-weight: 700;
}}
QPushButton#SegBtn {{
    background: transparent;
    border: none;
    border-radius: 7px;
    padding: 2px 10px;
    font-size: {muted_fs}px;
    font-weight: 600;
    min-height: 0px;
    color: {tokens.muted};
}}
QPushButton#SegBtn[segActive="true"] {{
    color: {tokens.text_on_accent};
}}
QPushButton#SegBtn[segVertical="true"] {{
    text-align: left;
    padding: 2px 10px;
}}
QPushButton#WinCtrlBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0px;
    min-height: 26px;
    min-width: 32px;
    color: {tokens.muted};
}}
QPushButton#WinCtrlBtn:hover {{
    color: {tokens.text};
}}
QPushButton#WinCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0px;
    min-height: 26px;
    min-width: 32px;
    color: {tokens.muted};
}}
QPushButton#WinCloseBtn:hover {{
    color: #ffffff;
}}
"""


def apply_theme(
    app: Any, theme_name: str, qt_gui: Any, *, font_size: int = DEFAULT_UI_FONT_SIZE
) -> ThemeTokens:
    """Apply ``QPalette``, scaled base font (only when size changed), and cached Design-Token QSS."""
    tokens = get_theme(theme_name, app=app)
    fs = max(11, min(18, int(font_size)))
    prev_fs = app.property("_slider_font_px") if hasattr(app, "property") else None
    if prev_fs != fs:
        base_font = qt_gui.QFont("Inter", fs)
        base_font.setPixelSize(fs)
        app.setFont(base_font)
        if hasattr(app, "setProperty"):
            app.setProperty("_slider_font_px", fs)
    app.setPalette(build_palette(tokens, qt_gui))
    cache_key = (tokens.name, fs)
    qss = _QSS_CACHE.get(cache_key)
    if qss is None:
        qss = build_stylesheet(tokens, font_size=fs)
        _QSS_CACHE[cache_key] = qss
    # Clearing an active QSS before applying a new one avoids Qt 6's incremental
    # old->new repolish cascade (~4.5x faster theme switches across ~1k widgets).
    if hasattr(app, "styleSheet") and app.styleSheet():
        app.setStyleSheet("")
    app.setStyleSheet(qss)
    return tokens
