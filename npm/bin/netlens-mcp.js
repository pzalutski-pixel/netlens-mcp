#!/usr/bin/env node
"use strict";

// Launcher shim: find a suitable Python and run the bundled netlens_mcp stdio
// server. The Python package is copied to ../server/netlens_mcp at publish time.
//
// An MCP client usually starts this in the folder of the project being worked on,
// which may hold anything, so nothing is looked up there: Python is run by its full
// path, isolated (-I), on an entry script that is also named by its full path.

const { execFileSync, spawn } = require("child_process");
const fs = require("fs");
const path = require("path");

const ENTRY = path.join(__dirname, "start_server.py");

function findPython() {
  // Relative PATH entries are left out: they mean the current folder.
  const folders = new Set(
    (process.env.PATH || "")
      .split(path.delimiter)
      .map((folder) => folder.replace(/^"(.*)"$/, "$1"))
      .filter((folder) => path.isAbsolute(folder))
  );
  const suffix = process.platform === "win32" ? ".exe" : "";
  for (const name of ["python3", "python"]) {
    for (const folder of folders) {
      const file = path.join(folder, name + suffix);
      try {
        fs.lstatSync(file);
        const output = execFileSync(file, ["--version"], {
          encoding: "utf-8",
          stdio: ["ignore", "pipe", "ignore"],
        }).trim();
        const match = output.match(/Python (\d+)\.(\d+)/);
        if (match) {
          const major = parseInt(match[1], 10);
          const minor = parseInt(match[2], 10);
          if (major === 3 && minor >= 10) {
            return file;
          }
          process.stderr.write(
            `Found Python ${match[1]}.${match[2]} but Python 3.10+ is required.\n`
          );
        }
      } catch {
        // not there, or not a program that runs; try the next one
      }
    }
  }
  return null;
}

const python = findPython();
if (!python) {
  process.stderr.write(
    "Error: Python 3.10+ not found.\n" +
      "NetLens MCP requires Python 3.10 or later.\n" +
      "Install from https://www.python.org/downloads/\n"
  );
  process.exit(1);
}

const args = process.argv.slice(2);
const child = spawn(python, ["-I", "-X", "utf8", ENTRY, ...args], {
  stdio: "inherit",
});

// A client that stops this process means the server, so pass the signal on and then
// end the way the signal would have ended this process.
let received = null;
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    received = signal;
    child.kill(signal);
  });
}

child.on("exit", (code, signal) => {
  if (received && signal === received) {
    process.removeAllListeners(signal);
    process.kill(process.pid, signal);
    return;
  }
  process.exit(code ?? 0);
});
child.on("error", (err) => {
  process.stderr.write(`Error: Failed to start netlens-mcp: ${err.message}\n`);
  process.exit(1);
});
