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
