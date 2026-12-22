"""Exportable Q&A and Rehearsal reports (Markdown, JSON, CSV) with IP/MAC redaction toggle."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
import io
import json
import re
from typing import Any

from .errors import SchemaVersionError
from .rehearsal import _csv_safe_cell

REPORT_SCHEMA_VERSION = 1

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
    redact_pii: bool = True,
    session_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a structured Q&A + Rehearsal report with optional IP/MAC redaction."""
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
        sanitized_clients.append(entry)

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
        "participants": sanitized_clients,
    }


def export_report_json(report: dict[str, Any]) -> str:
    """Serialize *report* as pretty-printed UTF-8 JSON."""
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


def export_report_markdown(report: dict[str, Any]) -> str:
    """Render *report* as a clean GitHub-Flavored Markdown document."""
    session = report.get("session") or {}
    reh = report.get("rehearsal") or {}
    qa = report.get("qa") or {}
    participants = report.get("participants") or []

    title = str(session.get("title") or "Slider Session Report")
    target_min = reh.get("target_minutes")
    target_str = f"{target_min} min" if target_min is not None else "Unset"
    overtime_val = float(reh.get("overtime_s") or 0)
    overtime_str = _fmt_duration(overtime_val) if overtime_val > 0 else "None"
    lines = [
        f"# {title}",
        "",
        f"- **Generated:** `{report.get('generated_at', '')}`",
        f"- **Mode:** `{session.get('mode', 'presentation')}`",
        f"- **Deck:** `{session.get('deck') or 'N/A'}`",
        f"- **PII Redaction (IP/MAC):** `{'ON' if report.get('redacted') else 'OFF'}`",
        "",
        "## Rehearsal Pacing Summary",
        "",
        f"- **Elapsed:** {_fmt_duration(reh.get('elapsed_s'))}",
        f"- **Target:** {target_str}",
        f"- **Overtime:** {overtime_str}",
        f"- **Pace Status:** `{reh.get('pace_status', 'idle')}`",
        f"- **Avg / Slide:** {_fmt_duration(reh.get('avg_seconds_per_slide'))}",
        "",
    ]

    slides = reh.get("slides") or []
    if slides:
        lines.extend(
            [
                "| Slide | Title | Time | Visits | Share |",
                "| ---: | :--- | ---: | ---: | ---: |",
            ]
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

    if participants:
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

    return "\n".join(lines)


def export_report_csv(report: dict[str, Any], *, scope: str = "combined") -> str:
    """Render Q&A, Rehearsal, or combined report as formula-safe UTF-8 CSV."""
    norm_scope = scope.strip().lower()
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
