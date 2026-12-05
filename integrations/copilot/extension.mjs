// ccbridge extension for GitHub Copilot CLI (experimental extensions API).
//
// Install: copy this file to .github/extensions/ccbridge/extension.mjs in a project, or to
// ~/.copilot/extensions/ccbridge/extension.mjs for all projects. Start copilot with
// --experimental (or run /settings experimental on), and approve the extension launch.
//
// What it does:
// 1. It joins the session and listens on a Unix socket. Each JSON line
//    {"prompt": "...", "mode": "enqueue"} goes into the session with session.send().
// 2. It starts `ccbridge serve`, which registers the session as a Claude Code peer and
//    delivers inbound messages to this socket. The bridge watches this process and stops
//    when it exits (Copilot stops extensions on exit and on /clear).
// 3. It gives the model the tools claude_bridge_whoami, claude_bridge_list_agents and
//    claude_bridge_send_message. (Copilot has a built-in list_agents tool, so the names
//    need the prefix.)
//
// Never write to stdout: Copilot uses stdout for JSON-RPC.

import { joinSession } from "@microsoft/copilot-sdk/extension";
import { execFile, spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";

// Copilot can start extensions with a short PATH, so try the `uv tool install` location first.
const UV_BIN = path.join(os.homedir(), ".local/bin/ccbridge");
const CCBRIDGE = process.env.CCBRIDGE_BIN || (fs.existsSync(UV_BIN) ? UV_BIN : "ccbridge");
const RUNTIME = process.env.XDG_RUNTIME_DIR || `/run/user/${process.getuid()}`;
const STATE_DIR = path.join(RUNTIME, "ccbridge");
const LOG = path.join(os.homedir(), ".local/state/ccbridge/copilot-extension.log");

fs.mkdirSync(path.dirname(LOG), { recursive: true, mode: 0o700 });
const log = (...a) => fs.appendFileSync(LOG, `${new Date().toISOString()} [${process.pid}] ${a.join(" ")}\n`, { mode: 0o600 });
process.on("uncaughtException", (e) => log("uncaught", e?.stack || e));

let sockPath = null;
const cleanup = () => { if (sockPath) { try { fs.unlinkSync(sockPath); } catch {} } };
process.on("SIGTERM", () => { log("SIGTERM"); cleanup(); process.exit(0); });
process.on("exit", cleanup);

let sessionId = null;

// Run `ccbridge call <tool> --harness copilot --thread <id> --args -` and return its output.
// The arguments go on stdin, so that message text is not in the process list.
function call(tool, args) {
    return new Promise((resolve) => {
        const child = execFile(
            CCBRIDGE,
            ["call", tool, "--harness", "copilot", "--thread", sessionId, "--args", "-"],
            { timeout: 30000 },
            (err, stdout, stderr) => resolve(err ? `Error: ${(stderr || err.message).trim()}` : stdout.trim()),
        );
        child.stdin.end(JSON.stringify(args || {}));
    });
}

const session = await joinSession({
    tools: {
        definitions: [
            {
                name: "claude_bridge_whoami",
                description: "Show the Claude Code peer name that this session uses for cross-session messages.",
                parameters: { type: "object", properties: {} },
                skipPermission: true,
                handler: async () => call("whoami", {}),
            },
            {
                name: "claude_bridge_list_agents",
                description:
                    "List the Claude Code sessions (and bridged sessions) on this machine that can receive a message. " +
                    "The name is the address for claude_bridge_send_message.",
                parameters: { type: "object", properties: {} },
                skipPermission: true,
                handler: async () => call("list_agents", {}),
            },
            {
                name: "claude_bridge_send_message",
                description:
                    "Send a message to a local Claude Code session. Use the name from claude_bridge_list_agents, or the name of a " +
                    "session that sent you a message. The reply arrives later as a new user message in this session.",
                parameters: {
                    type: "object",
                    properties: {
                        to: { type: "string", description: "Peer name, or a 'uds:/...sock' address." },
                        message: { type: "string", description: "Plain text. Make the first line a clear summary." },
                    },
                    required: ["to", "message"],
                },
                handler: async (args) => call("send_message", args),
            },
        ],
    },
});

sessionId = session.sessionId;
const cwd = process.cwd();
log("joined session", sessionId, "cwd", cwd, "ppid", process.ppid);

fs.mkdirSync(STATE_DIR, { recursive: true, mode: 0o700 });
sockPath = path.join(STATE_DIR, `copilot-${sessionId}.sock`);
try { fs.unlinkSync(sockPath); } catch {}

const server = net.createServer((conn) => {
    let buf = "";
    conn.setEncoding("utf8");
    conn.on("data", async (chunk) => {
        buf += chunk;
        let i;
        while ((i = buf.indexOf("\n")) >= 0) {
            const line = buf.slice(0, i).trim();
            buf = buf.slice(i + 1);
            if (!line) continue;
            try {
                const req = JSON.parse(line);
                const mode = req.mode === "immediate" ? "immediate" : "enqueue";
                const id = await session.send({ prompt: String(req.prompt), mode });
                log("sent", mode, "id", id);
                conn.write(`ok ${id}\n`);
            } catch (e) {
                log("send error", e?.stack || e);
                conn.write(`err ${e?.message || e}\n`);
            }
        }
    });
    conn.on("error", (e) => log("conn error", e));
});
server.on("error", (e) => log("server error", e?.stack || e));
server.listen(sockPath, () => {
    fs.chmodSync(sockPath, 0o600);
    log("listening", sockPath);
    const child = spawn(
        CCBRIDGE,
        ["serve", "--harness", "copilot", "--thread", sessionId, "--cwd", cwd,
         ...(process.env.CCBRIDGE_NAME ? ["--name", process.env.CCBRIDGE_NAME] : []),
         "--adapter", "socket", "--inject-socket", sockPath, "--watch-pid", String(process.pid)],
        { detached: true, stdio: "ignore", cwd },
    );
    child.on("error", (e) => log("bridge start failed", e?.stack || e));
    child.unref();
    log("bridge started, pid", child.pid);
});
