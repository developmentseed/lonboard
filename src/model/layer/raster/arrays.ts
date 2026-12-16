import type {
  ArrayWithAxes,
  InputArray,
  InputAxis,
  StorageType,
} from "@developmentseed/raster-expr-webgpu-runtime";
import type { SourceTile } from "../../../gpu/raster/tile-runner.js";

/** One array of an `arrays` reply: its name, its data type and its axes. */
export interface ArrayDescription {
  /** The name of the input that reads the array. */
  readonly name: string;
  /** The data type of the elements of the array. */
  readonly dtype: StorageType;
  /** The axes of the array, in the order of its bytes. */
  readonly axes: readonly InputAxis[];
}

/** One mask of an `arrays` reply. */
export interface MaskDescription {
  /** The name of the mask that an input of the shader has. */
  readonly name: string;
}

/**
 * The reply of Python to a tile request of a layer that draws an expression.
 * The buffers of the message are the bytes of the arrays, in the order of
 * `arrays`, and then the bytes of the masks, in the order of `masks`.
 */
export interface ArraysReply {
  /** The kind of the reply. */
  readonly type: "arrays";
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /** Each array of the tile. */
  readonly arrays: readonly ArrayDescription[];
  /** Each mask of the tile: one byte for each pixel, 0 where it is not valid. */
  readonly masks: readonly MaskDescription[];
}

/**
 * One array of a tile with the masks of its input, as the page keeps it in
 * memory. It is the array of a message of Python, with no copy.
 */
export interface PageArray {
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /** The array with its axes. */
  readonly array: ArrayWithAxes;
  /** Each mask of the input that reads the array, by its name. */
  readonly masks: ReadonlyMap<string, Uint8Array>;
  /** The bytes of the array and of its masks. */
  readonly byteLength: number;
}

/** The typed array of each data type. */
const TYPED_ARRAYS = {
  int8: Int8Array,
  int16: Int16Array,
  int32: Int32Array,
  uint8: Uint8Array,
  uint16: Uint16Array,
  uint32: Uint32Array,
  float32: Float32Array,
} as const;

/**
 * Return the arrays of a tile from an `arrays` reply and the buffers of its
 * message.
 *
 * An array is a view of its buffer, with no copy. A typed array cannot start
 * at an offset that is not a multiple of the size of its elements, so an
 * array of such a buffer is a copy.
 */
export function decodeTileArrays(
  reply: ArraysReply,
  buffers: readonly DataView[],
): SourceTile {
  const arrayCount = reply.arrays.length;
  const maskCount = reply.masks.length;
  if (buffers.length !== arrayCount + maskCount) {
    throw new Error(
      `The reply has ${arrayCount} arrays, ${maskCount} masks and ${buffers.length} buffers`,
    );
  }

  const arrays = new Map<string, ArrayWithAxes>();
  for (const [index, { name, dtype, axes }] of reply.arrays.entries()) {
    arrays.set(name, { data: typedArray(dtype, buffers[index]), axes });
  }

  const masks = new Map<string, Uint8Array>();
  for (const [index, { name }] of reply.masks.entries()) {
    const { buffer, byteOffset, byteLength } = buffers[arrayCount + index];
    masks.set(name, new Uint8Array(buffer, byteOffset, byteLength));
  }
  return { width: reply.width, height: reply.height, arrays, masks };
}

/**
 * Return each array of a tile by its name, as the page keeps it.
 *
 * A reply does not say which array a mask belongs to. So a tile with a mask and
 * more than one array is an error, and no source sends one yet.
 */
export function splitTileArrays(tile: SourceTile): Map<string, PageArray> {
  const { width, height, masks } = tile;
  if (masks.size > 0 && tile.arrays.size > 1) {
    throw new Error(
      `The reply has ${tile.arrays.size} arrays and ${masks.size} masks, and it does not say which array has which mask`,
    );
  }

  let maskBytes = 0;
  for (const mask of masks.values()) {
    maskBytes += mask.byteLength;
  }

  const arrays = new Map<string, PageArray>();
  for (const [name, array] of tile.arrays) {
    const byteLength = array.data.byteLength + maskBytes;
    arrays.set(name, { width, height, array, masks, byteLength });
  }
  return arrays;
}

/**
 * Return the tile of some of its arrays, which {@link splitTileArrays} gave, or
 * `null` for no array.
 */
export function joinTileArrays(
  parts: ReadonlyMap<string, PageArray>,
): SourceTile | null {
  const [first] = parts.values();
  if (first === undefined) {
    return null;
  }

  const arrays = new Map<string, ArrayWithAxes>();
  const masks = new Map<string, Uint8Array>();
  for (const [name, part] of parts) {
    arrays.set(name, part.array);
    for (const [maskName, mask] of part.masks) {
      masks.set(maskName, mask);
    }
  }
  return { width: first.width, height: first.height, arrays, masks };
}

/** Return the elements of a buffer as the typed array of `dtype`. */
function typedArray(dtype: StorageType, view: DataView): InputArray {
  const TypedArray = TYPED_ARRAYS[dtype];
  // TypeScript does not let this happen. Python can send any data type.
  if (TypedArray === undefined) {
    throw new TypeError(`The data type ${dtype} is not one that a tile has`);
  }

  const { buffer, byteOffset, byteLength } = view;
  if (!(buffer instanceof ArrayBuffer)) {
    throw new TypeError("SharedArrayBuffer is not supported");
  }

  const length = byteLength / TypedArray.BYTES_PER_ELEMENT;
  if (byteOffset % TypedArray.BYTES_PER_ELEMENT === 0) {
    return new TypedArray(buffer, byteOffset, length);
  }

  return new TypedArray(buffer.slice(byteOffset, byteOffset + byteLength));
}
