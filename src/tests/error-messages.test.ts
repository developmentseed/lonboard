import { describe, expect, it } from "vitest";

import type { Message } from "../errors/messages.js";
import {
  countLabel,
  messagesOfOutputs,
  newestMessage,
  summaryOf,
  textOfMessages,
} from "../errors/messages.js";

/** The text that Python writes for a render callback that raises. */
const TRACEBACK = `[RasterLayer] Error handling tile request for input {'index': {'x': 0, 'y': 0, 'z': 0}}
: Traceback (most recent call last):
  File "/lonboard/layer/_raster.py", line 172, in _handle_tile_request
    rendered = widget._render_tile(loaded_tile)
  File "/tmp/ipykernel_1/1.py", line 3, in broken_render
    return render_rgb(tile.array.data[7])
                      ~~~~~~~~~~~~~~~^^^
IndexError: index 7 is out of bounds for axis 0 with size 4


`;

const PAGE_ERROR =
  "[RasterLayer] This browser has WebGPU, but it found no GPU that it can use.\n";

const error = (text: string): Message => ({ kind: "error", text });
const print = (text: string): Message => ({ kind: "print", text });

describe("messagesOfOutputs", () => {
  it("gives an error for a stream to stderr and a print for one to stdout", () => {
    const outputs = [
      { output_type: "stream", name: "stderr", text: PAGE_ERROR },
      { output_type: "stream", name: "stdout", text: "[RasterLayer] 3\n" },
    ];
    expect(messagesOfOutputs(outputs)).toEqual([
      error(PAGE_ERROR),
      print("[RasterLayer] 3\n"),
    ]);
  });

  it("gives no message for an output of another kind", () => {
    const outputs = [
      { output_type: "display_data", data: { "text/plain": "1" } },
    ];
    expect(messagesOfOutputs(outputs)).toEqual([]);
  });

  it("gives no message for a stream of white space", () => {
    const outputs = [{ output_type: "stream", name: "stderr", text: "\n" }];
    expect(messagesOfOutputs(outputs)).toEqual([]);
  });

  it("gives no message for a value that is not a list", () => {
    expect(messagesOfOutputs(undefined)).toEqual([]);
  });
});

describe("summaryOf", () => {
  it("gives the last line of a traceback, which names the exception", () => {
    expect(summaryOf(TRACEBACK)).toBe(
      "IndexError: index 7 is out of bounds for axis 0 with size 4",
    );
  });

  it("gives the first line of a text that is not a traceback", () => {
    const text = `${PAGE_ERROR}\nVersions: lonboard 0.18.0\nWGSL:\n}\n`;
    expect(summaryOf(text)).toBe(PAGE_ERROR.trim());
  });
});

describe("countLabel", () => {
  it("counts one error in the singular", () => {
    expect(countLabel([error(PAGE_ERROR)])).toBe("1 error");
  });

  it("counts the errors before the prints", () => {
    const messages = [print("a"), error("b"), error("c")];
    expect(countLabel(messages)).toBe("2 errors and 1 message");
  });
});

describe("newestMessage", () => {
  it("gives the last error, also when a print comes after it", () => {
    const messages = [error("first"), error("last"), print("print")];
    expect(newestMessage(messages)).toEqual(error("last"));
  });

  it("gives the last print when there is no error", () => {
    expect(newestMessage([print("a"), print("b")])).toEqual(print("b"));
  });

  it("gives null when there is no message", () => {
    expect(newestMessage([])).toBeNull();
  });
});

describe("textOfMessages", () => {
  it("separates the messages with an empty line", () => {
    const messages = [error("a\n\n"), print("b\n")];
    expect(textOfMessages(messages)).toBe("a\n\nb");
  });
});
