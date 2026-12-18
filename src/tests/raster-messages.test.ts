import { describe, expect, it } from "vitest";

import examples from "../../tests/raster_messages.json";
import { decodeTileArrays } from "../model/layer/raster/arrays.js";
import type { ArraysReply } from "../model/layer/raster/messages.js";
import { arraysRequest, imageRequest } from "../model/layer/raster/messages.js";

// `tests/test_raster_messages.py` reads the same examples, so a change of the
// layout on one side alone fails a test.
const INDEX = { x: 1, y: 2, z: 3 };

describe("the messages of a raster layer", () => {
  it("asks for an image in the layout that Python parses", () => {
    expect(imageRequest(INDEX)).toEqual(examples.requests.image);
  });

  it("asks for arrays in the layout that Python parses", () => {
    expect(arraysRequest(INDEX, ["red", "nir"])).toEqual(
      examples.requests.arrays,
    );
  });

  it("reads the arrays and the masks that Python sends", () => {
    const buffers = examples.replyBytes.arrays.map(
      (bytes) => new DataView(new Uint8Array(bytes).buffer),
    );

    const arrays = decodeTileArrays(
      examples.replies.arrays as ArraysReply,
      buffers,
    );

    const red = arrays.get("red");
    const nir = arrays.get("nir");
    expect(red?.array.data).toEqual(new Uint8Array([7, 8]));
    expect(nir?.array.data).toEqual(new Uint16Array([1, 2]));
    expect(red?.mask).toEqual({
      name: "red-mask",
      data: new Uint8Array([1, 0]),
    });
    expect(nir?.mask).toBeNull();
  });
});
