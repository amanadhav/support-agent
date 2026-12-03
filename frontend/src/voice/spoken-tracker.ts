/**
 * Tracks exactly what the speakers have said. The server stores the assistant reply
 * truncated to `heard_text` after an interruption, so "spoken" must mean spoken: sentences
 * that finished, plus the words of the current sentence the synthesiser has reached.
 */

type ItemState = "queued" | "speaking" | "done";

interface Item {
  id: number;
  text: string;
  state: ItemState;
  /** Characters of `text` spoken so far, from boundary events. */
  reached: number;
}

/** How many finished sentences still count as "currently being spoken" for the echo guard. */
const ECHO_TAIL = 2;

export class SpokenTracker {
  private items: Item[] = [];
  private nextId = 1;

  enqueue(text: string): number {
    const id = this.nextId++;
    this.items.push({ id, text, state: "queued", reached: 0 });
    return id;
  }

  has(id: number): boolean {
    return this.items.some((item) => item.id === id);
  }

  start(id: number): void {
    const item = this.find(id);
    if (item) {
      item.state = "speaking";
    }
  }

  /** The synthesiser reached `charIndex` of the sentence (a word boundary event). */
  boundary(id: number, charIndex: number): void {
    const item = this.find(id);
    if (item) {
      item.reached = Math.max(item.reached, Math.min(charIndex, item.text.length));
    }
  }

  finish(id: number): void {
    const item = this.find(id);
    if (item) {
      item.state = "done";
      item.reached = item.text.length;
    }
  }

  /** Drops everything that has not been fully spoken. What was heard stays recorded. */
  cancelPending(): void {
    this.items = this.items.flatMap((item) => {
      if (item.state === "done") {
        return [item];
      }
      const partial = item.text.slice(0, item.reached).trim();
      return partial === "" ? [] : [{ ...item, text: partial, state: "done" as const, reached: partial.length }];
    });
  }

  /** Forgets all of it: used when the server discards the text (a delta with reset). */
  clear(): void {
    this.items = [];
  }

  /** Whether any sentence is queued or being spoken. */
  get busy(): boolean {
    return this.items.some((item) => item.state !== "done");
  }

  /** The text the customer has heard so far, in order. */
  heardText(): string {
    return this.items
      .map((item) => (item.state === "done" ? item.text : item.state === "speaking" ? item.text.slice(0, item.reached) : ""))
      .filter((part) => part.trim() !== "")
      .join(" ")
      .replace(/\s+/g, " ")
      .trim();
  }

  /** What the speakers are saying or just said: the reference for the echo guard. */
  echoReference(): string {
    const done = this.items.filter((item) => item.state === "done").slice(-ECHO_TAIL);
    const live = this.items.filter((item) => item.state !== "done");
    return [...done, ...live].map((item) => item.text).join(" ");
  }

  private find(id: number): Item | undefined {
    return this.items.find((item) => item.id === id);
  }
}
