/**
 * The texts that Python writes for a map: the errors and the prints of the
 * map, of its layers and of its controls. Python writes them into ipywidgets
 * `Output` widgets, and the map shows them over itself.
 */

/** The kind of a message: an error, or a text that the code printed. */
export type MessageKind = "error" | "print";

/** One text that Python wrote for the map, a layer or a control. */
export interface Message {
  readonly kind: MessageKind;
  readonly text: string;
}

/** The first line of the text of a Python traceback. */
const TRACEBACK_HEADER = "Traceback (most recent call last):";

/**
 * Return the messages of the `outputs` of an `Output` widget.
 *
 * Lonboard writes only stream outputs, so the map shows only these. Each
 * other kind of output, such as an image, gives no message.
 */
export function messagesOfOutputs(outputs: unknown): Message[] {
  if (!Array.isArray(outputs)) {
    return [];
  }

  const messages: Message[] = [];
  for (const output of outputs) {
    if (
      output?.output_type === "stream" &&
      typeof output.text === "string" &&
      output.text.trim() !== ""
    ) {
      const kind = output.name === "stderr" ? "error" : "print";
      messages.push({ kind, text: output.text });
    }
  }
  return messages;
}

/**
 * Return the line of a message that names what happened. For a Python
 * traceback, this is its last line, which names the exception. For each other
 * text, this is its first line.
 */
export function summaryOf(text: string): string {
  const lines = text.split("\n").filter((line) => line.trim() !== "");
  if (lines.length === 0) {
    return "";
  }

  const line = text.includes(TRACEBACK_HEADER)
    ? lines[lines.length - 1]
    : lines[0];
  return line.trim();
}

/**
 * Return the count of the messages as words, such as "12 errors". The count
 * of the prints comes after the count of the errors.
 */
export function countLabel(messages: readonly Message[]): string {
  const errors = messages.filter((message) => message.kind === "error").length;
  const prints = messages.length - errors;
  const parts = [];
  if (errors > 0) {
    parts.push(`${errors} ${errors === 1 ? "error" : "errors"}`);
  }

  if (prints > 0) {
    parts.push(`${prints} ${prints === 1 ? "message" : "messages"}`);
  }

  return parts.join(" and ");
}

/**
 * Return the message that the short form shows: the last error, or the last
 * message if there is no error.
 */
export function newestMessage(messages: readonly Message[]): Message | null {
  const errors = messages.filter((message) => message.kind === "error");
  return errors.at(-1) ?? messages.at(-1) ?? null;
}

/** Return the whole text of the messages, as a user copies it. */
export function textOfMessages(messages: readonly Message[]): string {
  return messages.map((message) => message.text.trimEnd()).join("\n\n");
}
