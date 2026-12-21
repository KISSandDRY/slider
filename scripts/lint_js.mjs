#!/usr/bin/env node
// Zero-dependency JavaScript syntax, security, hygiene, and asset-registration linter.

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const WEB_DIR = path.join(ROOT, "src", "slider", "web");
const JS_TESTS_DIR = path.join(ROOT, "tests", "js");

function listFiles(dir, ext) {
  if (!fs.existsSync(dir)) {
    return [];
  }
  return fs
    .readdirSync(dir)
    .filter((name) => name.endsWith(ext))
    .sort()
    .map((name) => path.join(dir, name));
}

function stripStringsAndComments(source) {
  let out = "";
  let i = 0;
  let state = "code";
  while (i < source.length) {
    const ch = source[i];
    const next = source[i + 1] || "";
    if (state === "code") {
      if (ch === "/" && next === "/") {
        state = "line_comment";
        out += "  ";
        i += 2;
      } else if (ch === "/" && next === "*") {
        state = "block_comment";
        out += "  ";
        i += 2;
      } else if (ch === "'" || ch === '"' || ch === "`") {
        state = ch;
        out += " ";
        i += 1;
      } else {
        out += ch;
        i += 1;
      }
    } else if (state === "line_comment") {
      if (ch === "\n") {
        state = "code";
        out += "\n";
      } else {
        out += " ";
      }
      i += 1;
    } else if (state === "block_comment") {
      if (ch === "*" && next === "/") {
        state = "code";
        out += "  ";
        i += 2;
      } else {
        out += ch === "\n" ? "\n" : " ";
        i += 1;
      }
    } else {
      if (ch === "\\") {
        out += "  ";
        i += 2;
      } else if (ch === state) {
        state = "code";
        out += " ";
        i += 1;
      } else {
        out += ch === "\n" ? "\n" : " ";
        i += 1;
      }
    }
  }
  return out;
}

const LOOSE_EQ_RE = new RegExp("(^|[^=!<>])={2}(?!=)");
const LOOSE_NEQ_RE = new RegExp("(^|[^!])!=(?!=)");

const errors = [];
const webFiles = listFiles(WEB_DIR, ".js");
const testFiles = listFiles(JS_TESTS_DIR, ".mjs");
const allFiles = [...webFiles, ...testFiles, fileURLToPath(import.meta.url)];

const statePy = fs.readFileSync(path.join(ROOT, "src", "slider", "state.py"), "utf8");
const serverPy = fs.readFileSync(path.join(ROOT, "src", "slider", "server.py"), "utf8");

for (const filePath of allFiles) {
  const rel = path.relative(ROOT, filePath);
  try {
    execFileSync(process.execPath, ["--check", filePath], { stdio: "pipe" });
  } catch (err) {
    errors.push(`${rel}: syntax error — ${(err.stderr || err.message).toString().trim()}`);
    continue;
  }

  const raw = fs.readFileSync(filePath, "utf8");
  const code = stripStringsAndComments(raw);
  const lines = raw.split("\n");
  const codeLines = code.split("\n");
  const isWeb = filePath.startsWith(WEB_DIR + path.sep);

  if (isWeb) {
    const base = path.basename(filePath);
    if (!statePy.includes(`"${base}"`)) {
      errors.push(`${rel}: not registered in WEB_ASSET_FILES (src/slider/state.py)`);
    }
    if (!serverPy.includes(`"${base}"`)) {
      errors.push(`${rel}: not registered in STATIC_MIME_TYPES (src/slider/server.py)`);
    }
    const importRe = /from\s+["'](\.\/[^"']+)["']/g;
    for (const m of raw.matchAll(importRe)) {
      const target = path.resolve(WEB_DIR, m[1]);
      if (!fs.existsSync(target)) {
        errors.push(`${rel}: broken relative ES import ${m[1]}`);
      }
    }
  }

  for (let idx = 0; idx < lines.length; idx += 1) {
    const lineNum = idx + 1;
    const rawLine = lines[idx];
    const codeLine = codeLines[idx] || "";
    if (/[ \t]+$/.test(rawLine)) {
      errors.push(`${rel}:${lineNum}: trailing whitespace`);
    }
    if (/\bvar\s+/.test(codeLine)) {
      errors.push(`${rel}:${lineNum}: avoid 'var'; use 'const' or 'let'`);
    }
    if (LOOSE_EQ_RE.test(codeLine) || LOOSE_NEQ_RE.test(codeLine)) {
      errors.push(`${rel}:${lineNum}: use strict equality (=== / !==)`);
    }
    if (/\bdebugger\b/.test(codeLine)) {
      errors.push(`${rel}:${lineNum}: stray debugger statement`);
    }
    if (isWeb) {
      if (/\b(innerHTML|outerHTML|insertAdjacentHTML)\b/.test(codeLine)) {
        errors.push(`${rel}:${lineNum}: forbidden DOM HTML sink (use textContent / DOM APIs)`);
      }
      if (/\b(eval\s*\(|new\s+Function\s*\(|document\.write\s*\()/.test(codeLine)) {
        errors.push(`${rel}:${lineNum}: forbidden dynamic code/HTML execution`);
      }
      if (/\bconsole\.log\s*\(/.test(codeLine)) {
        errors.push(`${rel}:${lineNum}: remove console.log from production web asset`);
      }
    }
  }
}

if (errors.length > 0) {
  process.stderr.write(`JS lint failed with ${errors.length} issue(s):\n`);
  for (const err of errors) {
    process.stderr.write(`  - ${err}\n`);
  }
  process.exit(1);
}

process.stdout.write(`JS lint passed (${allFiles.length} files checked).\n`);
