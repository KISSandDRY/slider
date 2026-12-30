// Log feed filtering, search highlighting, incremental DOM windowing, bidirectional paging

import { el } from "./dom_utils.js";
import { matchesSearchQuery } from "./search_utils.js";

export const MAX_WEB_LOG_WINDOW = 600;

function appendHighlightedText(parentEl, text, offsetStart, posSet) {
  const str = String(text || "");
  if (!str) {
    return;
  }
  if (!posSet || posSet.size === 0) {
    parentEl.textContent = str;
    return;
  }
  const frag = document.createDocumentFragment();
  let runStart = 0;
  let inMark = posSet.has(offsetStart);
  for (let i = 1; i <= str.length; i += 1) {
    const curMark = i < str.length ? posSet.has(offsetStart + i) : !inMark;
    if (curMark !== inMark) {
      const slice = str.slice(runStart, i);
      if (inMark) {
        frag.appendChild(el("mark", { className: "log-match", text: slice }));
      } else {
        frag.appendChild(document.createTextNode(slice));
      }
      runStart = i;
      inMark = curMark;
    }
  }
  parentEl.replaceChildren(frag);
}

function entryCompositeParts(entry) {
  const ts = String(entry.ts || "");
  const lvl = String(entry.level || "INFO");
  const mod = String(entry.logger || "");
  const msg = String(entry.message || "");
  const composite = `${ts} ${lvl} ${mod} ${msg}`;
  const tsOff = 0;
  const lvlOff = ts.length + 1;
  const modOff = lvlOff + lvl.length + 1;
  const msgOff = modOff + mod.length + 1;
  return { ts, lvl, mod, msg, composite, tsOff, lvlOff, modOff, msgOff };
}

function makeLogLineElement(entry, { query = "", fuzzy = false, positions = null } = {}) {
  const parts = entryCompositeParts(entry);
  let posSet = null;
  if (Array.isArray(positions) && positions.length > 0) {
    posSet = new Set(positions);
  } else if (query) {
    const res = matchesSearchQuery(query, parts.composite, { fuzzy });
    if (res.matched && Array.isArray(res.positions) && res.positions.length > 0) {
      posSet = new Set(res.positions);
    }
  }

  const tsSpan = el("span", { className: "log-ts" });
  appendHighlightedText(tsSpan, parts.ts, parts.tsOff, posSet);

  const lvlSpan = el("span", { className: `log-lvl log-lvl-${parts.lvl}` });
  if (posSet) {
    lvlSpan.appendChild(document.createTextNode("["));
    const inner = el("span");
    appendHighlightedText(inner, parts.lvl, parts.lvlOff, posSet);
    lvlSpan.appendChild(inner);
    lvlSpan.appendChild(document.createTextNode("]"));
  } else {
    lvlSpan.textContent = `[${parts.lvl}]`;
  }

  let modSpan = null;
  if (parts.mod) {
    modSpan = el("span", { className: "log-mod" });
    appendHighlightedText(modSpan, parts.mod, parts.modOff, posSet);
  }

  const msgSpan = el("span", { className: "log-msg" });
  appendHighlightedText(msgSpan, parts.msg, parts.msgOff, posSet);

  return el(
    "div",
    {
      className: "log-line",
      dataset: entry.seq !== undefined ? { seq: entry.seq } : undefined,
    },
    tsSpan,
    lvlSpan,
    modSpan,
    msgSpan
  );
}

function filterLogsWithMatches(logs, rawQuery, { fuzzy = false } = {}) {
  const q = (rawQuery || "").trim();
  if (!q) {
    return logs.map((entry) => ({ entry, positions: null }));
  }
  const out = [];
  for (const entry of logs) {
    const { composite } = entryCompositeParts(entry);
    const res = matchesSearchQuery(q, composite, { fuzzy });
    if (res.matched) {
      out.push({ entry, positions: res.positions || null });
    }
  }
  return out;
}

export function renderFilteredLogs({
  feedEl,
  searchEl,
  logs,
  autoScroll = true,
  forceScrollBottom = false,
  fuzzy = false,
}) {
  const q = (searchEl.value || "").trim();
  const filtered = filterLogsWithMatches(logs, q, { fuzzy });

  if (filtered.length === 0) {
    feedEl.textContent = q ? "No log entries match your filter." : "No matching log entries yet.";
    return;
  }

  const nearBottom =
    forceScrollBottom ||
    (autoScroll && feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 40);
  const frag = document.createDocumentFragment();
  filtered.forEach(({ entry, positions }) =>
    frag.appendChild(makeLogLineElement(entry, { query: q, fuzzy, positions }))
  );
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
  query = "",
  fuzzy = false,
}) {
  if (!newEntries || newEntries.length === 0) {
    return 0;
  }
  const q = String(query || "").trim();
  if (!feedEl.querySelector(".log-line")) {
    const frag = document.createDocumentFragment();
    newEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry, { query: q, fuzzy })));
    feedEl.replaceChildren(frag);
    if (autoScroll) {
      feedEl.scrollTop = feedEl.scrollHeight;
    }
    return 0;
  }
  const nearBottom = autoScroll && feedEl.scrollHeight - feedEl.scrollTop - feedEl.clientHeight < 40;
  const frag = document.createDocumentFragment();
  newEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry, { query: q, fuzzy })));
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

export function prependLogsWithAnchor({
  feedEl,
  olderEntries,
  maxDomNodes = MAX_WEB_LOG_WINDOW,
  query = "",
  fuzzy = false,
}) {
  if (!olderEntries || olderEntries.length === 0) {
    return 0;
  }
  const q = String(query || "").trim();
  const prevHeight = feedEl.scrollHeight;
  const prevTop = feedEl.scrollTop;
  const frag = document.createDocumentFragment();
  olderEntries.forEach((entry) => frag.appendChild(makeLogLineElement(entry, { query: q, fuzzy })));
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
