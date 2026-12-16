// Log feed filtering, rendering, and .log export for Admin Console

export function filterLogs(logs, rawQuery) {
  const q = (rawQuery || "").trim().toLowerCase();
  if (!q) {
    return logs;
  }
  return logs.filter((entry) => {
    const text = `${entry.ts} ${entry.level} ${entry.logger} ${entry.message}`.toLowerCase();
    return text.includes(q);
  });
}

export function renderFilteredLogs({ feedEl, searchEl, logs }) {
  const q = (searchEl.value || "").trim().toLowerCase();
  const filtered = filterLogs(logs, q);

  if (filtered.length === 0) {
    feedEl.textContent = q ? "No log entries match your filter." : "No matching log entries yet.";
    return;
  }

  const nearBottom = feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 40;
  const frag = document.createDocumentFragment();
  filtered.forEach((entry) => {
    const line = document.createElement("div");
    line.className = "log-line";
    const tsEl = document.createElement("span");
    tsEl.className = "log-ts";
    tsEl.textContent = entry.ts || "";
    const lvlEl = document.createElement("span");
    lvlEl.className = `log-lvl log-lvl-${entry.level || "INFO"}`;
    lvlEl.textContent = `[${entry.level || "INFO"}]`;
    line.appendChild(tsEl);
    line.appendChild(lvlEl);
    if (entry.logger) {
      const modEl = document.createElement("span");
      modEl.className = "log-mod";
      modEl.textContent = entry.logger;
      line.appendChild(modEl);
    }
    const msgEl = document.createElement("span");
    msgEl.className = "log-msg";
    msgEl.textContent = entry.message || "";
    line.appendChild(msgEl);
    frag.appendChild(line);
  });
  feedEl.replaceChildren(frag);
  if (nearBottom) {
    feedEl.scrollTop = feedEl.scrollHeight;
  }
}

export function exportLogsToBlob(logs, rawQuery) {
  const lines = filterLogs(logs, rawQuery).map(
    (e) => `${e.ts || ""} [${e.level || "INFO"}] ${e.logger ? `${e.logger}: ` : ""}${e.message || ""}`
  );
  const blob = new Blob([lines.join("\n") + (lines.length ? "\n" : "")], {
    type: "text/plain;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `phone-slider-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.log`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
