/** The position of a tile in its tile grid. */
export interface TileIndex {
  /** The column of the tile. */
  readonly x: number;
  /** The row of the tile. */
  readonly y: number;
  /** The level of the tile in the grid. */
  readonly z: number;
}

/**
 * Keeps arrays of tiles in memory, by the name of the array and the tile.
 *
 * One name must be one array of one source, whose data does not change. So an array
 * in the cache is never old, and it leaves the cache only for the limit: the
 * array that was used least recently goes first.
 */
export class TileArrayCache<T extends { readonly byteLength: number }> {
  /** The largest sum of the bytes of the arrays. */
  private readonly maxByteLength: number;
  /** Each array by its key, the least recently used one first. */
  private readonly arrays = new Map<string, T>();
  /** The sum of the bytes of the arrays. */
  private bytes = 0;

  /** Make an empty cache, which keeps at most `maxByteLength` bytes. */
  constructor(maxByteLength: number) {
    this.maxByteLength = maxByteLength;
  }

  /** The sum of the bytes of the arrays. */
  get byteLength(): number {
    return this.bytes;
  }

  /** Return the array `name` of a tile, or `undefined` if the cache lacks it. */
  get(name: string, index: TileIndex): T | undefined {
    const key = keyOf(name, index);
    const array = this.arrays.get(key);
    if (array === undefined) {
      return undefined;
    }

    // A `Map` has the order of its insertions, so the array becomes the newest.
    this.arrays.delete(key);
    this.arrays.set(key, array);
    return array;
  }

  /**
   * Keep the array `name` of a tile, and drop the arrays that are then above
   * the limit. An array that is larger than the limit is not kept.
   */
  set(name: string, index: TileIndex, array: T): void {
    const key = keyOf(name, index);
    this.delete(key);
    if (array.byteLength > this.maxByteLength) {
      return;
    }

    this.arrays.set(key, array);
    this.bytes += array.byteLength;

    for (const oldest of this.arrays.keys()) {
      if (this.bytes <= this.maxByteLength) {
        break;
      }

      this.delete(oldest);
    }
  }

  /** Drop the array of a key, if the cache has it. */
  private delete(key: string): void {
    const array = this.arrays.get(key);
    if (array !== undefined) {
      this.arrays.delete(key);
      this.bytes -= array.byteLength;
    }
  }
}

/** Return the key of an array of a tile. The name is last, because it can have any character. */
function keyOf(name: string, { x, y, z }: TileIndex): string {
  return `${z}/${x}/${y}/${name}`;
}
