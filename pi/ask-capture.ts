/**
 * The capture of the answer to a question from nvim (DESIGN.md section 16, "Questions to pi").
 *
 * The ask key of nvim sends a user message that starts with `[nvtour ask aXXXXXX]`; the ask key of tuicr (the review
 * TUI, ~/projects/tuicr, docs/AGENT_ASK.md) sends `[tuicr ask aXXXXXX]`. This class finds that message
 * by its marker (not by how it was sent: a follow-up that waited in the queue too), collects the text of the
 * assistant messages that follow it, and gives the answer to a sink. It has no pi imports at runtime, so
 * `node --test pi/` can test it. The capture of the deck reader (~/projects/deck/pi/ask-capture.ts) has the same
 * rules; the differences: the sink is told when the agent starts on the question, and an answer with no text is
 * lost at once (nvim waits on an open connection; nothing can answer it later).
 */

export const MARKER = /^\[(?:nvtour|tuicr) ask (a[0-9a-f]{6})\]/;
export const THROTTLE_MS = 300;

export interface Sink {
	/** The agent got the question: its user message is in the session. */
	started(id: string): void;
	/** The answer so far; best effort. */
	partial(id: string, text: string): void;
	/** The answer is ready (non-empty). */
	answer(id: string, text: string): void;
	/** There will be no answer. */
	lost(id: string, reason: string): void;
}

interface Part {
	type?: string;
	text?: string;
}

export interface Message {
	role?: string;
	content?: string | Part[];
}

/** The text of a user message (a string, or its text parts). */
export function userText(message: Message): string {
	const content = message.content;
	if (typeof content === "string") {
		return content;
	}
	return (content ?? [])
		.filter((p) => p.type === "text" && typeof p.text === "string")
		.map((p) => p.text)
		.join("\n");
}

/** The text parts of an assistant message: no thinking, no tool calls. */
export function assistantText(message: Message): string {
	const content = message.content;
	if (!Array.isArray(content)) {
		return typeof content === "string" ? content.trim() : "";
	}
	return content
		.filter((p) => p.type === "text" && typeof p.text === "string" && p.text.trim())
		.map((p) => (p.text as string).trim())
		.join("\n\n");
}

export class AskCapture {
	private id = "";
	private finished: string[] = [];
	private current = "";
	private lastPartial = Number.NEGATIVE_INFINITY;

	private readonly sink: Sink;
	private readonly now: () => number;
	private readonly throttleMs: number;

	constructor(sink: Sink, now: () => number = Date.now, throttleMs: number = THROTTLE_MS) {
		this.sink = sink;
		this.now = now;
		this.throttleMs = throttleMs;
	}

	/** The ID of the question that is being captured, or "". */
	get open(): string {
		return this.id;
	}

	/** A user message starts: the answer to the earlier question ends here. */
	messageStart(message: Message): void {
		if (message.role === "user") {
			this.finish();
		}
	}

	messageEnd(message: Message): void {
		if (message.role === "user") {
			this.finish();
			const found = MARKER.exec(userText(message));
			if (found) {
				this.id = found[1];
				this.call(() => this.sink.started(this.id));
			}
		} else if (message.role === "assistant" && this.id) {
			const text = assistantText(message);
			if (text) {
				this.finished.push(text);
			}
			this.current = "";
		}
	}

	/** Streaming update of an assistant message: send the text so far, at most every `throttleMs`. */
	messageUpdate(message: Message): void {
		if (!this.id || message.role !== "assistant") {
			return;
		}
		this.current = assistantText(message);
		const now = this.now();
		const text = this.text();
		if (text && now - this.lastPartial >= this.throttleMs) {
			this.lastPartial = now;
			this.call(() => this.sink.partial(this.id, text));
		}
	}

	agentEnd(): void {
		this.finish();
	}

	/** The session ends: the open question will not be answered. */
	shutdown(): void {
		const id = this.id;
		this.reset();
		if (id) {
			this.call(() => this.sink.lost(id, "the pi session ended"));
		}
	}

	private text(): string {
		return [...this.finished, this.current].filter(Boolean).join("\n\n");
	}

	private reset(): void {
		this.id = "";
		this.finished = [];
		this.current = "";
		this.lastPartial = Number.NEGATIVE_INFINITY;
	}

	private call(fn: () => void): void {
		try {
			fn();
		} catch {
			// a sink error never stops the capture
		}
	}

	/** Give the answer to the sink; with no text (an aborted run, or tool calls only), the question is lost. */
	private finish(): void {
		if (!this.id) {
			return;
		}
		const id = this.id;
		const text = this.finished.join("\n\n").trim();
		this.reset();
		if (text) {
			this.call(() => this.sink.answer(id, text));
		} else {
			this.call(() => this.sink.lost(id, "the agent wrote no text"));
		}
	}
}
