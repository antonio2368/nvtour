/**
 * nvtour bridge: let the user ask this pi session a question from nvim, and show the answer in nvim
 * (~/projects/nvtour, DESIGN.md section 16, "Questions to pi").
 *
 * - session_start: write <base>/pi/<pid>.json and listen on <base>/pi/<pid>.sock, where <base> is
 *   $XDG_RUNTIME_DIR/nvtour (else ~/.cache/nvtour), the directory of the nvtour pins and IDs. nvim finds the
 *   bridges there.
 * - The ask key of nvim (<leader>wq) connects and sends one line {"cmd": "ask", "args": {"id", "text", "nvim"}}.
 *   The text starts with the marker `[nvtour ask aXXXXXX]`; it becomes a user message (a follow-up while the agent
 *   works). The bridge answers {"ok": true, "queued": bool} and keeps the connection open. Then it sends one JSON
 *   object per line: {"event": "started"} when the agent gets the question, {"event": "partial", "text"} while the
 *   agent writes (at most every 300 ms), and {"event": "answer", "text"} or {"event": "lost", "reason"}, after which
 *   it closes the connection. `ping` answers with the session ID, the cwd and the name.
 * - tuicr (the review TUI, ~/projects/tuicr, docs/AGENT_ASK.md) is a second client: its ask sends
 *   {"client": "tuicr", "from": "<tuicr ID>"} in the args, and its marker is `[tuicr ask aXXXXXX]`. Same events.
 * - The name of the bridge: a star (`vega`), unique among the live bridges (an exclusive create of
 *   <base>/pi/names/<star>, which holds the pid). The footer shows it all the time (`🧭 vega`), and the session
 *   picker of nvim shows it, so the user knows which terminal is which session. A new session or a reload in the
 *   same pi keeps the name; a quit releases it.
 * - NVTOUR_PI=<pid> in process.env: the commands that the agent runs (`nvtour ...` in its bash tool) inherit it, and
 *   the CLI sends it to nvim, which then asks this session first (the session that drives the nvim).
 * - The answer is the text of the assistant messages after the question (ask-capture.ts), found by the marker.
 * - The footer shows the nvim that waits for an answer. /nvtour shows the socket and the open questions.
 *
 * Only the interactive terminal UI (ctx.mode === "tui") is a bridge: a print, JSON or RPC run (a subagent, `pi -p`,
 * houseofagents) registers nothing, so a question from nvim never goes to a background agent.
 */

import * as fs from "node:fs";
import * as net from "node:net";
import * as os from "node:os";
import * as path from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { AskCapture, type Sink } from "./ask-capture.ts";

const STATUS_KEY = "nvtour";
const MAX_REQUEST = 1 << 20;
const END_GRACE_MS = 30; // see ask(): the end of the stream of a client that gave up
const ID = /^a[0-9a-f]{6}$/;

/** The names of the bridges: stars, so that they do not look like the IDs of nvim and of the readers (animals, plants). */
export const NAMES = `
achernar acrux adhara aldebaran algol alioth altair ankaa antares arcturus atria avior bellatrix betelgeuse canopus
capella caph castor deneb diphda dubhe electra elnath enif fomalhaut gacrux hadar hamal izar kochab maia markab menkar
merak mimosa mira mizar naos nunki polaris pollux procyon regulus rigel sabik sadr saiph scheat shaula sirius spica
suhail tarazed thuban vega wezen zosma`
	.split(/\s+/)
	.filter(Boolean);

/** <base>/pi, where <base> is the directory of the nvtour CLI (discover.runtime_base). */
export function bridgeDir(env: NodeJS.ProcessEnv = process.env): string {
	const xdg = env.XDG_RUNTIME_DIR;
	const base = xdg ? path.join(xdg, "nvtour") : path.join(os.homedir(), ".cache", "nvtour");
	const dir = path.join(base, "pi");
	fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
	return dir;
}

function writeAtomic(file: string, text: string): void {
	const tmp = `${file}.${process.pid}.tmp`;
	fs.writeFileSync(tmp, text, { mode: 0o600 });
	fs.renameSync(tmp, file);
}

function alive(pid: number): boolean {
	try {
		process.kill(pid, 0);
		return true;
	} catch (e) {
		return (e as NodeJS.ErrnoException).code === "EPERM";
	}
}

function ownerOf(file: string): number {
	try {
		return Number.parseInt(fs.readFileSync(file, "utf8"), 10);
	} catch {
		return Number.NaN;
	}
}

/**
 * The name of the bridge of `pid`: the star that it holds already in <dir>/names (a reload, a new session), else a
 * free one. A star is free when its file is missing, or its pid is not alive (a pid that is reused by another program
 * only keeps one star busy). "" when no star can be claimed.
 */
export function claimName(dir: string, pid: number = process.pid, random: () => number = Math.random): string {
	const names = path.join(dir, "names");
	try {
		fs.mkdirSync(names, { recursive: true, mode: 0o700 });
		for (const word of fs.readdirSync(names)) {
			if (ownerOf(path.join(names, word)) === pid) {
				return word;
			}
		}
	} catch {
		return "";
	}
	const create = (file: string): boolean => {
		try {
			fs.writeFileSync(file, `${pid}\n`, { flag: "wx", mode: 0o600 });
			return true;
		} catch {
			return false;
		}
	};
	const claim = (word: string): boolean => {
		const file = path.join(names, word);
		if (create(file)) {
			return true;
		}
		const owner = ownerOf(file);
		if (owner === pid) {
			return true;
		}
		if (Number.isNaN(owner)) {
			// No pid yet: another bridge may write it at this moment. Take it over only when it is old.
			try {
				if (Date.now() - fs.statSync(file).mtimeMs < 5000) {
					return false;
				}
			} catch {
				// gone: try to create it
			}
		} else if (alive(owner)) {
			return false;
		}
		try {
			fs.unlinkSync(file);
		} catch {
			// gone already
		}
		return create(file);
	};
	const start = Math.floor(random() * NAMES.length);
	for (let round = 1; round <= 20; round++) {
		const suffix = round === 1 ? "" : String(round);
		for (let i = 0; i < NAMES.length; i++) {
			const word = NAMES[(start + i) % NAMES.length] + suffix;
			if (claim(word)) {
				return word;
			}
		}
	}
	return "";
}

/** Release the name `word` of `pid` (at a quit). */
export function releaseName(dir: string, word: string, pid: number = process.pid): void {
	const file = path.join(dir, "names", word);
	if (word && ownerOf(file) === pid) {
		try {
			fs.unlinkSync(file);
		} catch {
			// gone already
		}
	}
}

interface Open {
	conn: net.Socket;
	from: string; // the label of the client that waits: the nvim ID, or `tuicr <ID>`
	started: boolean;
}

/** The clients of the bridge and the first word of their marker. */
const CLIENTS: Record<string, string> = { nvim: "nvtour", tuicr: "tuicr" };

export default function nvtourBridge(pi: ExtensionAPI) {
	let server: net.Server | undefined;
	let socketPath = "";
	let registryPath = "";
	let active = false;
	let name = ""; // the star of this bridge
	// biome-ignore lint/suspicious/noExplicitAny: the context type of session_start
	let current: any;
	const open = new Map<string, Open>(); // the questions whose client (nvim, tuicr) waits on its connection

	function setStatus(): void {
		if (!active) {
			return;
		}
		const froms = [...new Set([...open.values()].map((o) => o.from))];
		const parts = [name, froms.length ? `${froms.join(", ")} asks` : ""].filter(Boolean);
		current?.ui?.setStatus?.(STATUS_KEY, parts.length ? `🧭 ${parts.join(" · ")}` : undefined);
	}

	function send(id: string, event: Record<string, unknown>, last = false): void {
		const o = open.get(id);
		if (!o) {
			return; // no client waits (it closed the connection, or the question came from `pi -p`)
		}
		const line = `${JSON.stringify({ ...event, id })}\n`;
		if (last) {
			open.delete(id);
			o.conn.end(line);
			setStatus();
		} else {
			o.conn.write(line);
		}
	}

	const sink: Sink = {
		started: (id) => {
			const o = open.get(id);
			if (o) {
				o.started = true;
			}
			send(id, { event: "started" });
		},
		partial: (id, text) => send(id, { event: "partial", text }),
		answer: (id, text) => send(id, { event: "answer", text }, true),
		lost: (id, reason) => send(id, { event: "lost", reason }, true),
	};
	const capture = new AskCapture(sink);

	function stop(reason: string): void {
		for (const id of [...open.keys()]) {
			send(id, { event: "lost", reason }, true);
		}
		server?.close();
		server = undefined;
		for (const file of [socketPath, registryPath]) {
			if (file) {
				try {
					fs.unlinkSync(file);
				} catch {
					// already gone
				}
			}
		}
		socketPath = registryPath = "";
	}

	function ask(conn: net.Socket, args: Record<string, unknown> | undefined): Record<string, unknown> | undefined {
		const id = typeof args?.id === "string" ? args.id : "";
		const text = typeof args?.text === "string" ? args.text : "";
		if (!ID.test(id)) {
			return { ok: false, code: 2, error: `bad question ID ${JSON.stringify(id)}` };
		}
		const client = typeof args?.client === "string" ? args.client : "nvim";
		const prefix = CLIENTS[client];
		if (!prefix) {
			return { ok: false, code: 2, error: `unknown client ${JSON.stringify(client)}` };
		}
		const marker = `[${prefix} ask ${id}]`;
		if (!text.startsWith(marker) || !text.slice(marker.length).trim()) {
			return { ok: false, code: 2, error: "the text must start with the marker of its ID and have a question" };
		}
		if (open.has(id)) {
			return { ok: false, code: 2, error: `question ${id} is open already` };
		}
		const idle = current?.isIdle?.() ?? true;
		const who = typeof args?.from === "string" ? args.from : typeof args?.nvim === "string" ? args.nvim : "";
		const from = client === "nvim" ? who || "nvim" : `${client}${who ? ` ${who}` : ""}`;
		open.set(id, { conn, from, started: false });
		conn.on("close", () => {
			if (open.get(id)?.conn === conn) {
				open.delete(id);
				setStatus();
			}
		});
		setStatus();
		// The client gives up when no line comes within 3 s (pi was busy or stopped), and then shows the question as
		// lost, so pi must not get it. Its end of the stream is then in the socket buffer behind the request, and node
		// reads it in one of the next loop turns: wait a short time (END_GRACE_MS), and send the user message only
		// when the client still waits.
		conn.write(`${JSON.stringify({ ok: true, id, queued: !idle })}\n`);
		setTimeout(() => {
			if (conn.readableEnded || conn.destroyed || open.get(id)?.conn !== conn) {
				open.delete(id);
				setStatus();
				return;
			}
			try {
				if (idle) {
					pi.sendUserMessage(text);
				} else {
					pi.sendUserMessage(text, { deliverAs: "followUp" });
				}
			} catch (e) {
				send(id, { event: "lost", reason: `pi did not take the question: ${String(e)}` }, true);
			}
		}, END_GRACE_MS);
		return undefined; // the connection stays open for the answer
	}

	function handle(conn: net.Socket): void {
		let buffer = "";
		let handled = false; // one request per connection: later data is ignored
		conn.setEncoding("utf8");
		conn.on("error", () => conn.destroy());
		conn.on("data", (chunk: string) => {
			if (handled) {
				return;
			}
			buffer += chunk;
			const newline = buffer.indexOf("\n");
			if (newline < 0) {
				if (buffer.length > MAX_REQUEST) {
					handled = true;
					conn.end(`${JSON.stringify({ ok: false, code: 2, error: "the request is too large" })}\n`);
				}
				return;
			}
			handled = true;
			let answer: Record<string, unknown> | undefined;
			try {
				const request = JSON.parse(buffer.slice(0, newline));
				if (request.cmd === "ping") {
					answer = { ok: true, session_id: current?.sessionManager?.getSessionId?.(), cwd: current?.cwd, name };
				} else if (request.cmd === "ask") {
					answer = ask(conn, request.args);
				} else {
					answer = { ok: false, code: 2, error: `unknown request ${request.cmd}` };
				}
			} catch (e) {
				answer = { ok: false, code: 2, error: `bad request: ${String(e)}` };
			}
			if (answer) {
				conn.end(`${JSON.stringify(answer)}\n`);
			}
		});
	}

	pi.on("session_start", async (_event, ctx) => {
		stop("the pi session ended");
		active = ctx.mode === "tui";
		if (!active) {
			return;
		}
		current = ctx;
		const dir = bridgeDir();
		name = claimName(dir);
		process.env.NVTOUR_PI = String(process.pid); // the agent's `nvtour` commands tell nvim who drives it
		setStatus();
		socketPath = path.join(dir, `${process.pid}.sock`);
		registryPath = path.join(dir, `${process.pid}.json`);
		try {
			fs.unlinkSync(socketPath);
		} catch {
			// no old socket
		}
		const sessionId: string = ctx.sessionManager?.getSessionId?.() ?? "";
		const srv = net.createServer(handle);
		server = srv;
		srv.on("error", () => {
			if (server === srv) {
				stop("the bridge socket failed");
			}
		});
		const sock = socketPath;
		const registry = registryPath;
		srv.listen(sock, () => {
			fs.chmodSync(sock, 0o600);
			writeAtomic(
				registry,
				`${JSON.stringify({ pid: process.pid, name, session_id: sessionId, cwd: ctx.cwd, socket: sock, started: new Date().toISOString() }, null, 2)}\n`,
			);
		});
	});

	// The capture of the answers: by the marker.
	pi.on("message_start", async (event) => {
		capture.messageStart(event.message);
	});
	pi.on("message_update", async (event) => {
		capture.messageUpdate(event.message);
	});
	pi.on("message_end", async (event) => {
		capture.messageEnd(event.message);
	});
	pi.on("agent_end", async () => {
		capture.agentEnd();
	});

	pi.on("session_shutdown", async (event) => {
		capture.shutdown();
		if (!active) {
			return;
		}
		stop("the pi session ended");
		// A new session, a resume, a fork or a reload keeps the name: the next session_start finds it by the pid.
		if ((event as { reason?: string } | undefined)?.reason === "quit") {
			releaseName(bridgeDir(), name);
			delete process.env.NVTOUR_PI;
		}
		name = "";
		current?.ui?.setStatus?.(STATUS_KEY, undefined);
		current = undefined;
		active = false;
	});

	pi.registerCommand("nvtour", {
		description: "The nvtour bridge of this session: its socket and the questions from nvim and tuicr that wait",
		handler: async (_args, ctx) => {
			if (!active) {
				ctx.ui.notify("nvtour: no bridge (not the terminal UI)", "warning");
				return;
			}
			const lines = [`nvtour bridge ${name || "(no name)"}: ${socketPath}`];
			for (const [id, o] of open) {
				lines.push(`  ${id} from ${o.from}: ${o.started ? "the agent works on it" : "in the queue"}`);
			}
			if (open.size === 0) {
				lines.push("  no question waits");
			}
			ctx.ui.notify(lines.join("\n"), "info");
		},
	});
}
