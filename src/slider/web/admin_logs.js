// Log feed filtering, incremental DOM windowing, bidirectional paging, and streaming export

export const MAX_WEB_LOG_WINDOW = 600;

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

export function makeLogLineElement(entry) {
  const line = document.createElement("div");
  line.className = "log-line";
  if (entry.seq !== undefined) {
    line.dataset.seq = String(entry.seq);
  }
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
  return line;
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
  filtered.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
  feedEl.replaceChildren(frag);
  if (nearBottom) {
    feedEl.scrollTop = feedEl.scrollHeight;
  }
}

export function appendLogsIncremental({ feedEl, newEntries, maxDomNodes = MAX_WEB_LOG_WINDOW }) {
  if (!newEntries || newEntries.length === 0) {
    return;
  }
  if (!feedEl.querySelector(".log-line")) {
    const frag = document.createDocumentFragment();
    newEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
    feedEl.replaceChildren(frag);
    feedEl.scrollTop = feedEl.scrollHeight;
    return;
  }
  const nearBottom = feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 40;
  const frag = document.createDocumentFragment();
  newEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
  feedEl.appendChild(frag);
  while (feedEl.children.length > maxDomNodes && feedEl.firstElementChild) {
    feedEl.firstElementChild.remove();
  }
  if (nearBottom) {
    feedEl.scrollTop = feedEl.scrollHeight;
  }
}

export function prependLogsWithAnchor({ feedEl, olderEntries, maxDomNodes = MAX_WEB_LOG_WINDOW }) {
  if (!olderEntries || olderEntries.length === 0) {
    return 0;
  }
  const prevHeight = feedEl.scrollHeight;
  const prevTop = feedEl.scrollTop;
  const frag = document.createDocumentFragment();
  olderEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
  feedEl.prepend(frag);
  const heightAfterPrepend = feedEl.scrollHeight;
  let trimmedFromBottom = 0;
  while (feedEl.children.length > maxDomNodes && feedEl.lastElementChild) {
    feedEl.lastElementChild.remove();
    trimmedFromBottom += 1;
  }
  feedEl.scrollTop = prevTop + (heightAfterPrepend - prevHeight);
  return trimmedFromBottom;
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
  link.download = `slider-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.log`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
