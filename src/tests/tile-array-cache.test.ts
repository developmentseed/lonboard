import { describe, expect, it } from "vitest";

import { TileArrayCache } from "../tile-cache/array-cache.js";

const INDEX = { x: 1, y: 2, z: 3 };

/** An array of 10 bytes. */
const tenBytes = () => new Uint8Array(10);

describe("TileArrayCache", () => {
  it("gives an array by its name and its tile, and no other array", () => {
    const cache = new TileArrayCache<Uint8Array>(100);
    const array = tenBytes();
    cache.set("a", INDEX, array);

    expect(cache.get("a", INDEX)).toBe(array);
    expect(cache.get("b", INDEX)).toBeUndefined();
    expect(cache.get("a", { ...INDEX, x: 2 })).toBeUndefined();
    expect(cache.get("a", { ...INDEX, y: 3 })).toBeUndefined();
    expect(cache.get("a", { ...INDEX, z: 4 })).toBeUndefined();
  });

  it("drops the array that was used least recently above the limit", () => {
    const cache = new TileArrayCache<Uint8Array>(20);
    cache.set("a", INDEX, tenBytes());
    cache.set("b", INDEX, tenBytes());
    cache.get("a", INDEX);

    cache.set("c", INDEX, tenBytes());

    const kept = ["a", "b", "c"].filter((name) => cache.get(name, INDEX));
    expect(kept).toEqual(["a", "c"]);
    expect(cache.byteLength).toBe(20);
  });

  it("counts an array that replaces another one only once", () => {
    const cache = new TileArrayCache<Uint8Array>(100);
    cache.set("a", INDEX, tenBytes());
    cache.set("a", INDEX, new Uint8Array(30));

    expect(cache.byteLength).toBe(30);
  });

  it("does not keep an array that is larger than the limit", () => {
    const cache = new TileArrayCache<Uint8Array>(5);
    cache.set("a", INDEX, tenBytes());

    expect(cache.get("a", INDEX)).toBeUndefined();
    expect(cache.byteLength).toBe(0);
  });
});
