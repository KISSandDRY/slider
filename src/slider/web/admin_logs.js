// Log feed filtering, incremental DOM windowing, bidirectional paging, and streaming export

import { el } from "./dom_utils.js";
import { matchesSearchQuery } from "./search_utils.js";

export const MAX_WEB_LOG_WINDOW = 600;

function filterLogs(logs, rawQuery, { fuzzy = false } = {}) {
  const q = (rawQuery || "").trim();
  if (!q) {
    return logs;
  }
  return logs.filter((entry) => {
    const text = `${entry.ts} ${entry.level} ${entry.logger} ${entry.message}`;
    return matchesSearchQuery(q, text, { fuzzy }).matched;
  });
}

function makeLogLineElement(entry) {
  return el(
    "div",
    {
      className: "log-line",
      dataset: entry.seq !== undefined ? { seq: entry.seq } : undefined,
    },
    el("span", { className: "log-ts", text: entry.ts || "" }),
    el("span", {
      className: `log-lvl log-lvl-${entry.level || "INFO"}`,
      text: `[${entry.level || "INFO"}]`,
    }),
    entry.logger ? el("span", { className: "log-mod", text: entry.logger }) : null,
    el("span", { className: "log-msg", text: entry.message || "" })
  );
}

export function renderFilteredLogs({ feedEl, searchEl, logs, autoScroll = true, fuzzy = false }) {
  const q = (searchEl.value || "").trim();
  const filtered = filterLogs(logs, q, { fuzzy });

  if (filtered.length === 0) {
    feedEl.textContent = q ? "No log entries match your filter." : "No matching log entries yet.";
    return;
  }

  const nearBottom = autoScroll && feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 40;
  const frag = document.createDocumentFragment();
  filtered.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
  feedEl.replaceChildren(frag);
  if (nearBottom) {
    feedEl.scrollTop = feedEl.scrollHeight;
  }
}

export function appendLogsIncremental({
  feedEl,
  newEntries,
  maxDomNodes = MAX_WEB_LOG_WINDOW,
  autoScroll = true,
}) {
  if (!newEntries || newEntries.length === 0) {
    return 0;
  }
  if (!feedEl.querySelector(".log-line")) {
    const frag = document.createDocumentFragment();
    newEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
    feedEl.replaceChildren(frag);
    if (autoScroll) {
      feedEl.scrollTop = feedEl.scrollHeight;
    }
    return 0;
  }
  const nearBottom = autoScroll && feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 40;
  const frag = document.createDocumentFragment();
  newEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry)));
  feedEl.appendChild(frag);
  let trimmedFromTop = 0;
  while (feedEl.children.length > maxDomNodes && feedEl.firstElementChild) {
    feedEl.firstElementChild.remove();
    trimmedFromTop += 1;
  }
  if (nearBottom) {
    feedEl.scrollTop = feedEl.scrollHeight;
  }
  return trimmedFromTop;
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
