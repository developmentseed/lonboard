import { describe, expect, it } from "vitest";

import { readBackGroups } from "../gpu/raster/tile-runner.js";

/** The size of an item of these tests is the item itself. */
const size = (item: number) => item;

describe("readBackGroups", () => {
  it("puts each item in one group when they fit the limit together", () => {
    expect(readBackGroups([1, 2, 3], size, 10)).toEqual([[1, 2, 3]]);
  });

  it("starts a new group before an item that would pass the limit", () => {
    expect(readBackGroups([4, 4, 4], size, 8)).toEqual([[4, 4], [4]]);
  });

  it("gives an item that is larger than the limit a group of its own", () => {
    expect(readBackGroups([3, 20, 3], size, 10)).toEqual([[3], [20], [3]]);
  });

  it("gives no group for no item", () => {
    expect(readBackGroups([], size, 10)).toEqual([]);
  });
});
