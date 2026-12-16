import { describe, expect, it } from "vitest";

import { decodeTileArrays } from "../model/layer/raster/arrays.js";
import type { ArraysReply } from "../model/layer/raster/messages.js";

/** A reply of one array of a 2 x 1 tile with two bands for each pixel. */
function replyOf(dtype: ArraysReply["arrays"][number]["dtype"]): ArraysReply {
  return {
    type: "arrays",
    width: 2,
    height: 1,
    arrays: [{ name: "image", dtype, axes: ["y", "x", 2], mask: null }],
  };
}

/** The values of the array of each reply: two pixels of two bands. */
const VALUES = [1, 2, 3, 4];

describe("decodeTileArrays", () => {
  it.each([
    ["int8", Int8Array],
    ["int16", Int16Array],
    ["int32", Int32Array],
    ["uint8", Uint8Array],
    ["uint16", Uint16Array],
    ["uint32", Uint32Array],
    ["float32", Float32Array],
  ] as const)("gives a %s array as a %o", (dtype, TypedArray) => {
    const bytes = new TypedArray(VALUES).buffer;

    const tile = decodeTileArrays(replyOf(dtype), [new DataView(bytes)]);

    const image = tile.arrays.get("image");
    expect(image?.data).toBeInstanceOf(TypedArray);
    expect(Array.from(image?.data ?? [])).toEqual(VALUES);
  });

  it("gives the size of the tile and the axes of each array", () => {
    const bytes = new Uint8Array(VALUES).buffer;

    const tile = decodeTileArrays(replyOf("uint8"), [new DataView(bytes)]);

    expect([tile.width, tile.height]).toEqual([2, 1]);
    expect(tile.arrays.get("image")?.axes).toEqual(["y", "x", 2]);
  });

  it("gives a view of a buffer at an aligned offset, with no copy", () => {
    const message = new ArrayBuffer(8 + VALUES.length * 4);
    new Float32Array(message, 8).set(VALUES);

    const view = new DataView(message, 8, VALUES.length * 4);
    const tile = decodeTileArrays(replyOf("float32"), [view]);

    expect(tile.arrays.get("image")?.data.buffer).toBe(message);
  });

  it("copies a buffer at an offset that is not aligned", () => {
    const message = new ArrayBuffer(1 + VALUES.length * 4);
    const view = new DataView(message, 1, VALUES.length * 4);
    for (const [index, value] of VALUES.entries()) {
      view.setFloat32(index * 4, value, true);
    }

    const tile = decodeTileArrays(replyOf("float32"), [view]);

    const image = tile.arrays.get("image");
    expect(image?.data.buffer).not.toBe(message);
    expect(Array.from(image?.data ?? [])).toEqual(VALUES);
  });

  it("gives each mask as a view of its buffer, after its array", () => {
    const image = new Uint8Array(VALUES).buffer;
    const mask = new Uint8Array([1, 0]).buffer;
    const [description] = replyOf("uint8").arrays;
    const reply = {
      ...replyOf("uint8"),
      arrays: [{ ...description, mask: "mask" }],
    };

    const tile = decodeTileArrays(reply, [
      new DataView(image),
      new DataView(mask),
    ]);

    expect(tile.masks.get("mask")?.buffer).toBe(mask);
    expect(Array.from(tile.masks.get("mask") ?? [])).toEqual([1, 0]);
  });

  it("refuses a reply with another number of buffers than arrays and masks", () => {
    expect(() => decodeTileArrays(replyOf("uint8"), [])).toThrow(
      "The reply has 1 arrays, 0 masks and 0 buffers",
    );
  });
});
