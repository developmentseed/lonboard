import type {
  ArrayWithAxes,
  InputArray,
  StorageType,
} from "@developmentseed/raster-expr-webgpu-runtime";
import type { SourceTile } from "../../../gpu/raster/tile-runner.js";
import type { ArraysReply } from "./messages.js";

/** The mask of an array of a tile. */
export interface PageMask {
  /** The name of the mask that an input of the shader has. */
  readonly name: string;
  /** One byte for each pixel: 0 where the pixel is not valid. */
  readonly data: Uint8Array;
}

/**
 * One array of a tile with its mask, as the page keeps it in memory. It is the
 * array of a message of Python, with no copy.
 */
export interface PageArray {
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /** The array with its axes. */
  readonly array: ArrayWithAxes;
  /** The mask of the array, or `null` for an array with no mask. */
  readonly mask: PageMask | null;
  /** The bytes of the array and of its mask. */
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
 * Return each array of an `arrays` reply by its name, from the buffers of its
 * message.
 *
 * An array is a view of its buffer, with no copy. A typed array cannot start
 * at an offset that is not a multiple of the size of its elements, so an
 * array of such a buffer is a copy.
 */
export function decodeTileArrays(
  reply: ArraysReply,
  buffers: readonly DataView[],
): Map<string, PageArray> {
  const maskCount = reply.arrays.filter(({ mask }) => mask !== null).length;
  if (buffers.length !== reply.arrays.length + maskCount) {
    throw new Error(
      `The reply has ${reply.arrays.length} arrays, ${maskCount} masks and ${buffers.length} buffers`,
    );
  }

  const { width, height } = reply;
  const arrays = new Map<string, PageArray>();
  let next = 0;
  for (const { name, dtype, axes, mask: maskName } of reply.arrays) {
    const array = { data: typedArray(dtype, buffers[next]), axes };
    next += 1;

    let mask: PageMask | null = null;
    if (maskName !== null) {
      const { buffer, byteOffset, byteLength } = buffers[next];
      const data = new Uint8Array(buffer, byteOffset, byteLength);
      mask = { name: maskName, data };
      next += 1;
    }

    const byteLength = array.data.byteLength + (mask?.data.byteLength ?? 0);
    arrays.set(name, { width, height, array, mask, byteLength });
  }
  return arrays;
}

/** Return the tile of some of its arrays, as the runner takes it, or `null` for no array. */
export function joinTileArrays(
  parts: ReadonlyMap<string, PageArray>,
): SourceTile | null {
  const [first] = parts.values();
  if (first === undefined) {
    return null;
  }

  const arrays = new Map<string, ArrayWithAxes>();
  const masks = new Map<string, Uint8Array>();
  for (const [name, { array, mask }] of parts) {
    arrays.set(name, array);
    if (mask !== null) {
      masks.set(mask.name, mask.data);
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
