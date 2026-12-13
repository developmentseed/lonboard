import type {
  CompiledShader,
  ShaderInput,
  ShaderMask,
} from "@developmentseed/raster-expr-webgpu-runtime";

/** The inputs and the masks of a shader, in binding order. */
export type ShaderInputs = Pick<CompiledShader, "inputs" | "masks">;

/**
 * Return whether two shaders read the same arrays: the same inputs and the
 * same masks, in the same order.
 *
 * Two inputs are the same if they have the same name, storage type, axes and
 * dimension names. The arrays of a tile on the GPU fit each shader that reads
 * the same arrays. The runtime compares the storage type and the axes of each
 * input with those of a tile, but not the names. So two arrays of one type and
 * one shape in another order give wrong colors and no error.
 */
export function sameShaderInputs(a: ShaderInputs, b: ShaderInputs): boolean {
  return (
    sameItems(a.inputs, b.inputs, sameInput) &&
    sameItems(a.masks, b.masks, sameMask)
  );
}

/** Return whether two lists have the same length and equal items in order. */
function sameItems<T>(
  a: readonly T[],
  b: readonly T[],
  same: (x: T, y: T) => boolean,
): boolean {
  return (
    a.length === b.length && a.every((item, index) => same(item, b[index]))
  );
}

/** Return whether two inputs read the same array. */
function sameInput(a: ShaderInput, b: ShaderInput): boolean {
  return (
    a.name === b.name &&
    a.storageType === b.storageType &&
    sameItems(a.axes, b.axes, Object.is) &&
    sameItems(a.dimensionNames, b.dimensionNames, Object.is)
  );
}

/** Return whether two masks read the same array. */
function sameMask(a: ShaderMask, b: ShaderMask): boolean {
  return a.name === b.name;
}
