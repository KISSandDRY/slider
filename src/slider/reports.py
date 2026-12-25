"""Exportable Q&A and Rehearsal reports (Markdown, JSON, CSV) with IP/MAC redaction toggle."""

from __future__ import annotations

from collections import deque
import csv
from datetime import UTC, datetime
import io
import json
import re
import threading
from typing import Any

from ._security import sanitize_terminal_text
from .errors import SchemaVersionError
from .rehearsal import _csv_safe_cell

REPORT_SCHEMA_VERSION = 1
MAX_MODERATION_EVENTS = 500


class ModerationAuditLog:
    """Thread-safe bounded ring buffer of session moderation & security actions for reports."""

    def __init__(self, *, max_entries: int = MAX_MODERATION_EVENTS) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max(1, max_entries))

    def record(
        self,
        action: str,
        *,
        actor_ip: str = "",
        target_ip: str = "",
        target_name: str = "",
        detail: str = "",
    ) -> None:
        entry = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "action": sanitize_terminal_text(action)[:48],
            "actor_ip": sanitize_terminal_text(actor_ip)[:64],
            "target_ip": sanitize_terminal_text(target_ip)[:64],
            "target_name": sanitize_terminal_text(target_name)[:40],
            "detail": sanitize_terminal_text(detail)[:200],
        }
        with self._lock:
            self._events.append(entry)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._events]

    def clear(self) -> int:
        with self._lock:
            count = len(self._events)
            self._events.clear()
            return count


_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b")
_MAC_RE = re.compile(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")


def redact_pii_in_text(text: str) -> str:
    """Scrub IPv4, IPv6, and MAC address patterns from *text*."""
    out = _MAC_RE.sub("[redacted-mac]", text)
    out = _IPV4_RE.sub("[redacted-ip]", out)
    out = _IPV6_RE.sub(
        lambda m: "[redacted-ip]" if ":" in m.group(0) and len(m.group(0)) >= 6 else m.group(0), out
    )
    return out


def _fmt_duration(raw_seconds: float | None) -> str:
    if raw_seconds is None:
        return "—"
    sec = max(0, round(float(raw_seconds)))
    mins, rem = divmod(sec, 60)
    hrs, mins = divmod(mins, 60)
    return f"{hrs}:{mins:02d}:{rem:02d}" if hrs > 0 else f"{mins:02d}:{rem:02d}"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def build_session_report(
    *,
    qa_snapshot: dict[str, Any],
    rehearsal_snapshot: dict[str, Any],
    clients: list[dict[str, Any]] | None = None,
    moderation_events: list[dict[str, Any]] | None = None,
    redact_pii: bool = True,
    session_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a structured Q&A + Rehearsal + Moderation report with optional IP/MAC redaction."""
    meta = dict(session_meta or {})
    if redact_pii:
        meta = {
            k: (redact_pii_in_text(v) if isinstance(v, str) else v)
            for k, v in meta.items()
            if k not in ("admin_ip", "authorized_ip")
        }

    raw_items = list(qa_snapshot.get("items") or [])
    sanitized_qa: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items, start=1):
        text = str(item.get("text") or "")
        author = str(item.get("author") or "Audience")
        if redact_pii:
            text = redact_pii_in_text(text)
            author = redact_pii_in_text(author)
        row: dict[str, Any] = {
            "index": idx,
            "id": str(item.get("id") or ""),
            "status": str(item.get("status") or "approved"),
            "starred": bool(item.get("starred", False)),
            "answered": bool(item.get("answered", False)),
            "upvotes": int(item.get("upvotes") or 0),
            "author": author,
            "text": text,
            "tags": list(item.get("tags") or []),
            "slide_num": item.get("slide_num"),
            "merged_count": int(item.get("merged_count") or 0),
        }
        if not redact_pii and item.get("client_id"):
            row["client_id"] = str(item["client_id"])
        sanitized_qa.append(row)

    sanitized_clients: list[dict[str, Any]] = []
    for idx, client in enumerate(clients or [], start=1):
        entry: dict[str, Any] = {
            "display_name": str(client.get("display_name") or f"Participant-{idx}"),
            "role": str(client.get("role") or "presenter"),
            "device": str(client.get("device") or "Browser"),
            "requests": int(client.get("requests") or 0),
            "paint_strokes": int(client.get("paint_strokes") or 0),
        }
        if redact_pii:
            entry["ip"] = "[redacted]"
            entry["mac"] = "[redacted]"
        else:
            entry["ip"] = str(client.get("ip") or "")
            entry["mac"] = str(client.get("mac") or "")
            entry["hostname"] = str(client.get("hostname") or "")
        if client.get("vendor"):
            entry["vendor"] = str(client["vendor"])
        sanitized_clients.append(entry)

    sanitized_mod: list[dict[str, Any]] = []
    for idx, ev in enumerate(moderation_events or [], start=1):
        detail_txt = str(ev.get("detail") or "")
        target_name = str(ev.get("target_name") or "")
        actor_ip = str(ev.get("actor_ip") or "")
        target_ip = str(ev.get("target_ip") or "")
        if redact_pii:
            detail_txt = redact_pii_in_text(detail_txt)
            target_name = redact_pii_in_text(target_name)
            actor_ip = "[redacted]" if actor_ip else ""
            target_ip = "[redacted]" if target_ip else ""
        sanitized_mod.append(
            {
                "index": idx,
                "ts": str(ev.get("ts") or ""),
                "action": str(ev.get("action") or ""),
                "actor_ip": actor_ip,
                "target_ip": target_ip,
                "target_name": target_name,
                "detail": detail_txt,
            }
        )

    rehearsal_slides = [
        {
            "slide": int(r.get("slide") or 0),
            "title": redact_pii_in_text(str(r.get("title") or ""))
            if redact_pii
            else str(r.get("title") or ""),
            "seconds": round(float(r.get("seconds") or 0.0), 1),
            "visits": int(r.get("visits") or 0),
            "share_pct": round(float(r.get("share_pct") or 0.0), 1),
        }
        for r in (rehearsal_snapshot.get("slides") or [])
    ]

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "redacted": bool(redact_pii),
        "session": meta,
        "rehearsal": {
            "enabled": bool(rehearsal_snapshot.get("enabled", False)),
            "elapsed_s": round(float(rehearsal_snapshot.get("elapsed_s") or 0.0), 1),
            "target_minutes": rehearsal_snapshot.get("target_minutes"),
            "overtime_s": round(float(rehearsal_snapshot.get("overtime_s") or 0.0), 1),
            "pace_status": str(rehearsal_snapshot.get("pace_status") or "idle"),
            "visited_slides": int(rehearsal_snapshot.get("visited_slides") or 0),
            "avg_seconds_per_slide": round(
                float(rehearsal_snapshot.get("avg_seconds_per_slide") or 0.0), 1
            ),
            "slides": rehearsal_slides,
        },
        "qa": {
            "enabled": bool(qa_snapshot.get("enabled", False)),
            "total": len(sanitized_qa),
            "open_count": int(qa_snapshot.get("open_count") or 0),
            "pending_count": int(qa_snapshot.get("pending_count") or 0),
            "starred_count": int(qa_snapshot.get("starred_count") or 0),
            "items": sanitized_qa,
        },
        "moderation": {
            "total": len(sanitized_mod),
            "events": sanitized_mod,
        },
        "participants": sanitized_clients,
    }


VALID_REPORT_SCOPES = frozenset({"combined", "qa", "rehearsal", "moderation"})


def _normalize_report_scope(scope: str) -> str:
    norm = (scope or "combined").strip().lower()
    if norm not in VALID_REPORT_SCOPES:
        raise ValueError(
            f"Unsupported report scope {scope!r}; expected one of: combined, qa, rehearsal, moderation."
        )
    return norm


def export_report_json(report: dict[str, Any], *, scope: str = "combined") -> str:
    """Serialize *report* as pretty-printed UTF-8 JSON filtered by *scope*."""
    norm_scope = _normalize_report_scope(scope)
    if norm_scope == "combined":
        return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    filtered: dict[str, Any] = {
        "schema_version": report.get("schema_version", REPORT_SCHEMA_VERSION),
        "generated_at": report.get("generated_at", ""),
        "redacted": bool(report.get("redacted", True)),
        "scope": norm_scope,
        "session": report.get("session") or {},
    }
    if norm_scope == "qa":
        filtered["qa"] = report.get("qa") or {}
        filtered["participants"] = report.get("participants") or []
    elif norm_scope == "rehearsal":
        filtered["rehearsal"] = report.get("rehearsal") or {}
    elif norm_scope == "moderation":
        filtered["moderation"] = report.get("moderation") or {}
        filtered["participants"] = report.get("participants") or []
    return json.dumps(filtered, indent=2, ensure_ascii=False) + "\n"


def _append_rehearsal_markdown(lines: list[str], reh: dict[str, Any]) -> None:
    target_min = reh.get("target_minutes")
    target_str = f"{target_min} min" if target_min is not None else "Unset"
    overtime_val = float(reh.get("overtime_s") or 0)
    overtime_str = _fmt_duration(overtime_val) if overtime_val > 0 else "None"
    lines.extend(
        [
            "## Rehearsal Pacing Summary",
            "",
            f"- **Elapsed:** {_fmt_duration(reh.get('elapsed_s'))}",
            f"- **Target:** {target_str}",
            f"- **Overtime:** {overtime_str}",
            f"- **Pace Status:** `{reh.get('pace_status', 'idle')}`",
            f"- **Avg / Slide:** {_fmt_duration(reh.get('avg_seconds_per_slide'))}",
            "",
        ]
    )
    slides = reh.get("slides") or []
    if slides:
        lines.extend(
            ["| Slide | Title | Time | Visits | Share |", "| ---: | :--- | ---: | ---: | ---: |"]
        )
        for s in slides:
            slide_title = str(s["title"]) or f"Slide {s['slide']}"
            lines.append(
                f"| {s['slide']} | {_md_escape(slide_title)} | "
                f"{_fmt_duration(s['seconds'])} ({s['seconds']:.1f}s) | {s['visits']} | {s['share_pct']:.1f}% |"
            )
        lines.append("")
    else:
        lines.extend(["_No per-slide timing recorded._", ""])


def _append_qa_markdown(lines: list[str], qa: dict[str, Any]) -> None:
    lines.extend(
        [
            "## Live Audience Q&A",
            "",
            f"- **Total Questions:** {qa.get('total', 0)} "
            f"(Open: {qa.get('open_count', 0)}, Featured: {qa.get('starred_count', 0)}, Pending: {qa.get('pending_count', 0)})",
            "",
        ]
    )
    items = qa.get("items") or []
    if items:
        lines.extend(
            [
                "| # | Votes | Status | Slide | Author | Question | Tags |",
                "| ---: | ---: | :--- | ---: | :--- | :--- | :--- |",
            ]
        )
        for it in items:
            flags = [it["status"]]
            if it["starred"]:
                flags.append("★")
            if it["answered"]:
                flags.append("answered")
            tag_str = ", ".join(f"#{tg}" for tg in it["tags"]) if it["tags"] else "—"
            slide_str = f"#{it['slide_num']}" if it.get("slide_num") else "—"
            lines.append(
                f"| {it['index']} | {it['upvotes']} | {' '.join(flags)} | {slide_str} | "
                f"{_md_escape(it['author'])} | {_md_escape(it['text'])} | {_md_escape(tag_str)} |"
            )
        lines.append("")
    else:
        lines.extend(["_No audience questions recorded._", ""])


def _append_moderation_markdown(lines: list[str], mod_events: list[dict[str, Any]]) -> None:
    lines.extend(["## Moderation Log", ""])
    if mod_events:
        lines.extend(
            [
                "| # | Time (UTC) | Action | Target | Detail |",
                "| ---: | :--- | :--- | :--- | :--- |",
            ]
        )
        for ev in mod_events:
            tgt = ev.get("target_name") or ev.get("target_ip") or "—"
            lines.append(
                f"| {ev['index']} | `{ev['ts']}` | `{_md_escape(ev['action'])}` | "
                f"{_md_escape(str(tgt))} | {_md_escape(str(ev.get('detail') or '—'))} |"
            )
        lines.append("")
    else:
        lines.extend(["_No moderation events recorded._", ""])


def export_report_markdown(report: dict[str, Any], *, scope: str = "combined") -> str:
    """Render *report* as a clean GitHub-Flavored Markdown document filtered by *scope*."""
    norm_scope = _normalize_report_scope(scope)
    session = report.get("session") or {}
    reh = report.get("rehearsal") or {}
    qa = report.get("qa") or {}
    participants = report.get("participants") or []
    mod_events = (report.get("moderation") or {}).get("events") or []

    title = str(session.get("title") or "Slider Session Report")
    lines = [
        f"# {title}",
        "",
        f"- **Generated:** `{report.get('generated_at', '')}`",
        f"- **Mode:** `{session.get('mode', 'presentation')}`",
        f"- **Deck:** `{session.get('deck') or 'N/A'}`",
        f"- **Scope:** `{norm_scope}`",
        f"- **PII Redaction (IP/MAC):** `{'ON' if report.get('redacted') else 'OFF'}`",
        "",
    ]

    if norm_scope in ("combined", "rehearsal"):
        _append_rehearsal_markdown(lines, reh)
    if norm_scope in ("combined", "qa"):
        _append_qa_markdown(lines, qa)
    if norm_scope in ("combined", "qa", "moderation") and participants:
        lines.extend(
            [
                "## Connected Participants",
                "",
                "| Name | Role | Device | IP | MAC | Requests |",
                "| :--- | :--- | :--- | :--- | :--- | ---: |",
            ]
        )
        lines.extend(
            f"| {_md_escape(p['display_name'])} | `{p['role']}` | {_md_escape(p['device'])} | "
            f"`{p['ip']}` | `{p['mac']}` | {p['requests']} |"
            for p in participants
        )
        lines.append("")
    if norm_scope in ("combined", "moderation"):
        _append_moderation_markdown(lines, mod_events)

    return "\n".join(lines)


def export_report_csv(report: dict[str, Any], *, scope: str = "combined") -> str:
    """Render Q&A, Rehearsal, Moderation, or combined report as formula-safe UTF-8 CSV."""
    norm_scope = _normalize_report_scope(scope)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")

    if norm_scope == "rehearsal":
        writer.writerow(["slide", "title", "seconds", "visits", "share_pct"])
        for s in (report.get("rehearsal") or {}).get("slides") or []:
            writer.writerow(
                [
                    s["slide"],
                    _csv_safe_cell(str(s["title"])),
                    f"{s['seconds']:.1f}",
                    s["visits"],
                    f"{s['share_pct']:.1f}",
                ]
            )
        return buf.getvalue()

    if norm_scope == "qa":
        headers = [
            "index",
            "status",
            "starred",
            "answered",
            "upvotes",
            "slide_num",
            "author",
            "text",
            "tags",
        ]
        if not report.get("redacted"):
            headers.append("client_id")
        writer.writerow(headers)
        for it in (report.get("qa") or {}).get("items") or []:
            row = [
                it["index"],
                it["status"],
                it["starred"],
                it["answered"],
                it["upvotes"],
                it.get("slide_num") or "",
                _csv_safe_cell(str(it["author"])),
                _csv_safe_cell(str(it["text"])),
                _csv_safe_cell(" ".join(f"#{tg}" for tg in it["tags"])),
            ]
            if not report.get("redacted"):
                row.append(_csv_safe_cell(str(it.get("client_id") or "")))
            writer.writerow(row)
        return buf.getvalue()

    if norm_scope == "moderation":
        headers = ["index", "ts", "action", "target_name", "detail"]
        if not report.get("redacted"):
            headers.extend(["actor_ip", "target_ip"])
        writer.writerow(headers)
        for ev in (report.get("moderation") or {}).get("events") or []:
            row = [
                ev["index"],
                ev["ts"],
                _csv_safe_cell(str(ev["action"])),
                _csv_safe_cell(str(ev.get("target_name") or "")),
                _csv_safe_cell(str(ev.get("detail") or "")),
            ]
            if not report.get("redacted"):
                row.extend(
                    [
                        _csv_safe_cell(str(ev.get("actor_ip") or "")),
                        _csv_safe_cell(str(ev.get("target_ip") or "")),
                    ]
                )
            writer.writerow(row)
        return buf.getvalue()

    # Combined CSV with section discriminator column
    writer.writerow(["section", "key", "label", "value_1", "value_2", "extra"])
    for s in (report.get("rehearsal") or {}).get("slides") or []:
        writer.writerow(
            [
                "rehearsal",
                s["slide"],
                _csv_safe_cell(str(s["title"])),
                f"{s['seconds']:.1f}s",
                f"{s['visits']} visits",
                f"{s['share_pct']:.1f}%",
            ]
        )
    for it in (report.get("qa") or {}).get("items") or []:
        writer.writerow(
            [
                "qa",
                it["index"],
                _csv_safe_cell(str(it["author"])),
                it["upvotes"],
                it["status"],
                _csv_safe_cell(str(it["text"])),
            ]
        )
    for ev in (report.get("moderation") or {}).get("events") or []:
        writer.writerow(
            [
                "moderation",
                ev["index"],
                _csv_safe_cell(str(ev["action"])),
                ev["ts"],
                _csv_safe_cell(str(ev.get("target_name") or "")),
                _csv_safe_cell(str(ev.get("detail") or "")),
            ]
        )
    return buf.getvalue()


def validate_report_schema(data: Any) -> tuple[dict[str, Any], str]:
    """Validate an imported/opened JSON report against ``REPORT_SCHEMA_VERSION``.

    Returns ``(normalized_report, notice)`` where *notice* is non-empty if a legacy v0
    export (missing ``schema_version``) was migrated automatically. Raises
    ``SchemaVersionError`` if the report requires a newer version of Slider.
    """
    if not isinstance(data, dict):
        raise SchemaVersionError("session report", type(data).__name__, REPORT_SCHEMA_VERSION)
    raw_ver = data.get("schema_version")
    notice = ""
    if raw_ver is None:
        normalized = dict(data)
        normalized["schema_version"] = REPORT_SCHEMA_VERSION
        notice = f"Loaded legacy session report without schema_version; upgraded in-memory to v{REPORT_SCHEMA_VERSION}."
        return normalized, notice
    if isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver < 1:
        raise SchemaVersionError("session report", raw_ver, REPORT_SCHEMA_VERSION)
    if raw_ver > REPORT_SCHEMA_VERSION:
        raise SchemaVersionError(
            "session report",
            raw_ver,
            REPORT_SCHEMA_VERSION,
            hint="Upgrade Slider to open reports generated by a newer release.",
        )
    return dict(data), notice
