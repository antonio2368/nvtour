// node --test pi/   (Node 24 strips the types)
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as net from "node:net";
import * as os from "node:os";
import * as path from "node:path";
import { test } from "node:test";
import { AskCapture, assistantText, type Message, type Sink, userText } from "./ask-capture.ts";
import nvtourBridge, { claimName, NAMES, releaseName } from "./nvtour-bridge.ts";

const user = (text: string): Message => ({ role: "user", content: text });
const assistant = (...parts: Array<{ type: string; text?: string }>): Message => ({ role: "assistant", content: parts });
const text = (t: string) => ({ type: "text", text: t });

function recorder() {
	const log: string[] = [];
	const sink: Sink = {
		started: (id) => void log.push(`started ${id}`),
		partial: (id, t) => void log.push(`partial ${id} ${t}`),
		answer: (id, t) => void log.push(`answer ${id} ${t}`),
		lost: (id, reason) => void log.push(`lost ${id} ${reason}`),
	};
	return { log, sink };
}

test("the text helpers keep text parts only", () => {
	assert.equal(userText({ role: "user", content: [{ type: "text", text: "a" }, { type: "image" }] }), "a");
	assert.equal(assistantText(assistant({ type: "thinking", text: "x" }, text("one"), { type: "toolCall" }, text("two"))), "one\n\ntwo");
});

test("the marker opens the capture; the text of the assistant messages is the answer", () => {
	const { log, sink } = recorder();
	const c = new AskCapture(sink, () => 0, 0);
	c.messageEnd(user("[deck ask q3f9a] not ours"));
	c.messageEnd(user("[nvtour ask a1b2] too short"));
	assert.equal(c.open, "");
	c.messageEnd(user("[nvtour ask a0b1c2d] why?\n\nPlace: a.txt:3"));
	assert.equal(c.open, "a0b1c2d");
	c.messageUpdate(assistant(text("Because")));
	c.messageEnd(assistant(text("Because of X."), { type: "toolCall" }));
	c.messageEnd({ role: "toolResult", content: "output" });
	c.messageEnd(assistant(text("See a.txt:4.")));
	c.agentEnd();
	assert.deepEqual(log, [
		"started a0b1c2d",
		"partial a0b1c2d Because",
		"answer a0b1c2d Because of X.\n\nSee a.txt:4.",
	]);
	assert.equal(c.open, "");
});

test("the next user message ends the answer; no text means lost", () => {
	const { log, sink } = recorder();
	const c = new AskCapture(sink);
	c.messageEnd(user("[nvtour ask aaaaaaa] one"));
	c.messageEnd(assistant({ type: "toolCall" }));
	c.messageStart(user("[nvtour ask abbbbbb] two"));
	c.messageEnd(user("[nvtour ask abbbbbb] two"));
	c.messageEnd(assistant(text("two answered")));
	c.messageStart(user("plain"));
	assert.deepEqual(log, [
		"started aaaaaaa",
		"lost aaaaaaa the agent wrote no text",
		"started abbbbbb",
		"answer abbbbbb two answered",
	]);
});

test("the partial text is throttled, and a shutdown loses the open question", () => {
	const { log, sink } = recorder();
	let now = 0;
	const c = new AskCapture(sink, () => now, 300);
	c.messageEnd(user("[nvtour ask aabcdef] q"));
	c.messageUpdate(assistant(text("a")));
	now = 100;
	c.messageUpdate(assistant(text("ab")));
	now = 400;
	c.messageUpdate(assistant(text("abc")));
	c.shutdown();
	assert.deepEqual(log, ["started aabcdef", "partial aabcdef a", "partial aabcdef abc", "lost aabcdef the pi session ended"]);
});

// The bridge with a fake pi: the handlers it registers are called like pi calls them.
function fakePi() {
	const handlers = new Map<string, (event: unknown, ctx?: unknown) => Promise<void>>();
	const sent: Array<{ text: string; opts?: unknown }> = [];
	const pi = {
		on: (name: string, fn: (event: unknown, ctx?: unknown) => Promise<void>) => void handlers.set(name, fn),
		registerCommand: () => {},
		sendUserMessage: (t: string, opts?: unknown) => void sent.push({ text: t, opts }),
	};
	const emit = (name: string, event: unknown = {}, ctx?: unknown) => handlers.get(name)?.(event, ctx);
	return { pi, emit, sent };
}

function lines(sock: string, request: unknown): { got: () => Promise<unknown[]>; conn: net.Socket } {
	const conn = net.createConnection(sock);
	let buffer = "";
	conn.setEncoding("utf8");
	conn.on("data", (chunk: string) => void (buffer += chunk));
	conn.write(`${JSON.stringify(request)}\n`);
	const got = () =>
		new Promise<unknown[]>((resolve) => {
			conn.on("end", () => resolve(buffer.trim().split("\n").map((l) => JSON.parse(l))));
		});
	return { got, conn };
}

async function waitFor(file: string): Promise<void> {
	for (let i = 0; i < 100 && !fs.existsSync(file); i++) {
		await new Promise((r) => setTimeout(r, 20));
	}
}

const settle = () => new Promise((r) => setTimeout(r, 50));

test("the bridge registers, takes a question, and streams the answer to the connection", async () => {
	const runtime = fs.mkdtempSync(path.join(os.tmpdir(), "nvtb-"));
	const old = process.env.XDG_RUNTIME_DIR;
	process.env.XDG_RUNTIME_DIR = runtime;
	const { pi, emit, sent } = fakePi();
	try {
		// biome-ignore lint/suspicious/noExplicitAny: a fake
		nvtourBridge(pi as any);
		const status: Array<string | undefined> = [];
		let idle = true;
		const ctx = {
			mode: "tui",
			cwd: "/work",
			isIdle: () => idle,
			sessionManager: { getSessionId: () => "s1" },
			ui: { setStatus: (_k: string, v?: string) => void status.push(v) },
		};
		await emit("session_start", { reason: "startup" }, ctx);
		const registry = path.join(runtime, "nvtour", "pi", `${process.pid}.json`);
		await waitFor(registry);
		const entry = JSON.parse(fs.readFileSync(registry, "utf8"));
		assert.equal(entry.cwd, "/work");
		assert.equal(entry.session_id, "s1");
		assert.ok(NAMES.includes(entry.name), entry.name);
		assert.equal(process.env.NVTOUR_PI, String(process.pid));
		assert.equal(status.at(-1), `🧭 ${entry.name}`);

		const ping = lines(entry.socket, { cmd: "ping" });
		assert.deepEqual(await ping.got(), [{ ok: true, session_id: "s1", cwd: "/work", name: entry.name }]);

		const bad = lines(entry.socket, { cmd: "ask", args: { id: "a123456", text: "[nvtour ask a000000] x" } });
		assert.equal((await bad.got() as Array<{ ok: boolean }>)[0].ok, false);

		const q = "[nvtour ask a12345f] why?";
		const one = lines(entry.socket, { cmd: "ask", args: { id: "a12345f", text: q, nvim: "otter" } });
		await settle();
		assert.deepEqual(sent, [{ text: q, opts: undefined }]);
		assert.equal(status.at(-1), `🧭 ${entry.name} · otter asks`);
		await emit("message_start", { message: user(q) });
		await emit("message_end", { message: user(q) });
		await emit("message_update", { message: assistant(text("Because")) });
		await emit("message_end", { message: assistant(text("Because of X.")) });
		await emit("agent_end", {});
		assert.deepEqual(await one.got(), [
			{ ok: true, id: "a12345f", queued: false },
			{ event: "started", id: "a12345f" },
			{ event: "partial", id: "a12345f", text: "Because" },
			{ event: "answer", id: "a12345f", text: "Because of X." },
		]);
		assert.equal(status.at(-1), `🧭 ${entry.name}`);

		// A client that gave up (its end of the stream came with the request): pi does not get the question.
		const before = sent.length;
		const gone = net.createConnection(entry.socket);
		gone.on("error", () => {});
		gone.end(`${JSON.stringify({ cmd: "ask", args: { id: "adddddd", text: "[nvtour ask adddddd] late" } })}\n`);
		await settle();
		assert.equal(sent.length, before);
		assert.equal(status.at(-1), `🧭 ${entry.name}`);

		// tuicr is a second client: its own marker, the same events.
		const wrong = lines(entry.socket, {
			cmd: "ask",
			args: { id: "acccccc", text: "[nvtour ask acccccc] x", client: "tuicr", from: "dunlin" },
		});
		assert.equal((await wrong.got() as Array<{ ok: boolean }>)[0].ok, false);
		const unknown = lines(entry.socket, { cmd: "ask", args: { id: "acccccc", text: "[x ask acccccc] x", client: "x" } });
		assert.equal((await unknown.got() as Array<{ ok: boolean }>)[0].ok, false);
		const tq = "[tuicr ask acccccc] what is this hunk?";
		const tu = lines(entry.socket, { cmd: "ask", args: { id: "acccccc", text: tq, client: "tuicr", from: "dunlin" } });
		await settle();
		assert.deepEqual(sent.at(-1), { text: tq, opts: undefined });
		assert.equal(status.at(-1), `🧭 ${entry.name} · tuicr dunlin asks`);
		await emit("message_start", { message: user(tq) });
		await emit("message_end", { message: user(tq) });
		await emit("message_end", { message: assistant(text("A rename.")) });
		await emit("agent_end", {});
		assert.deepEqual(await tu.got(), [
			{ ok: true, id: "acccccc", queued: false },
			{ event: "started", id: "acccccc" },
			{ event: "answer", id: "acccccc", text: "A rename." },
		]);

		// A new session in the same pi keeps the name.
		await emit("session_shutdown", { reason: "new" });
		await emit("session_start", { reason: "new" }, ctx);
		await waitFor(registry);
		assert.equal(JSON.parse(fs.readFileSync(registry, "utf8")).name, entry.name);

		// While the agent works, the question is a follow-up; a shutdown loses it.
		idle = false;
		const two = lines(entry.socket, { cmd: "ask", args: { id: "abbbbbb", text: "[nvtour ask abbbbbb] later" } });
		await settle();
		assert.deepEqual(sent.at(-1), { text: "[nvtour ask abbbbbb] later", opts: { deliverAs: "followUp" } });
		await emit("session_shutdown", { reason: "quit" });
		assert.deepEqual(await two.got(), [
			{ ok: true, id: "abbbbbb", queued: true },
			{ event: "lost", id: "abbbbbb", reason: "the pi session ended" },
		]);
		assert.equal(fs.existsSync(registry), false);
		assert.equal(fs.existsSync(entry.socket), false);
		assert.equal(fs.existsSync(path.join(runtime, "nvtour", "pi", "names", entry.name)), false); // a quit releases it
	} finally {
		await emit("session_shutdown", { reason: "quit" }); // a failed test leaves no server open
		process.env.XDG_RUNTIME_DIR = old;
		fs.rmSync(runtime, { recursive: true, force: true });
	}
});

test("a print or RPC run is no bridge", async () => {
	const runtime = fs.mkdtempSync(path.join(os.tmpdir(), "nvtb-"));
	const old = process.env.XDG_RUNTIME_DIR;
	process.env.XDG_RUNTIME_DIR = runtime;
	try {
		const { pi, emit } = fakePi();
		// biome-ignore lint/suspicious/noExplicitAny: a fake
		nvtourBridge(pi as any);
		await emit("session_start", { reason: "startup" }, { mode: "print", cwd: "/work" });
		await settle();
		assert.equal(fs.existsSync(path.join(runtime, "nvtour", "pi", `${process.pid}.json`)), false);
	} finally {
		process.env.XDG_RUNTIME_DIR = old;
		fs.rmSync(runtime, { recursive: true, force: true });
	}
});

test("each live bridge has its own name; the name of a dead pid is free", () => {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), "nvtb-"));
	try {
		const first = () => 0; // the random start: always the first star
		const mine = claimName(dir, process.pid, first);
		assert.equal(mine, NAMES[0]);
		assert.equal(claimName(dir, process.pid, first), mine, "the pid keeps its name");
		const other = claimName(dir, process.ppid, first);
		assert.equal(other, NAMES[1], "a live pid holds its name");
		releaseName(dir, other, process.pid); // not ours: kept
		assert.equal(fs.existsSync(path.join(dir, "names", other)), true);
		// A dead pid: its name is taken over.
		fs.writeFileSync(path.join(dir, "names", NAMES[1]), "999999999\n");
		assert.equal(claimName(dir, process.ppid, first), NAMES[1]);
		assert.equal(fs.readFileSync(path.join(dir, "names", NAMES[1]), "utf8"), `${process.ppid}\n`);
	} finally {
		fs.rmSync(dir, { recursive: true, force: true });
	}
});
