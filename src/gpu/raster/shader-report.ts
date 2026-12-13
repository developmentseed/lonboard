/// <reference types="@webgpu/types" />

import type { CompiledShader } from "@developmentseed/raster-expr-webgpu-runtime";

/** Where a shader ran, as the page knows it. */
export interface ShaderReportContext {
  /** The user agent of the browser. */
  readonly userAgent: string;
  /** The adapter of the WebGPU device, in a browser that gives it. */
  readonly adapter: GPUAdapterInfo | undefined;
}

/**
 * An error of a shader that WebGPU refuses. A shader of raster-expr must not
 * get it, so it has the text for a bug report.
 */
export class ShaderRefusedError extends Error {
  /** What a bug report needs from the page. */
  readonly report: string;

  constructor(message: string, report: string) {
    super(message);
    this.name = "ShaderRefusedError";
    this.report = report;
  }
}

/**
 * Return what a bug report of a shader needs from the page: the browser, the
 * GPU, the shader with no WGSL, and then the WGSL with its line breaks. The
 * line and the column of an error of WebGPU point into that text.
 *
 * `shader` is the JSON text of the shader, as Python made it.
 */
export function shaderReport(
  shader: string,
  context: ShaderReportContext,
): string {
  const { wgsl, ...description }: CompiledShader = JSON.parse(shader);
  const { adapter } = context;
  const gpu = adapter
    ? [
        adapter.vendor,
        adapter.architecture,
        adapter.device,
        adapter.description,
      ]
        .filter((part) => part !== "")
        .join(", ")
    : "";

  return [
    `Browser: ${context.userAgent}`,
    `GPU: ${gpu === "" ? "not known" : gpu}`,
    `Shader, with no WGSL: ${JSON.stringify(description)}`,
    "WGSL:",
    wgsl,
  ].join("\n");
}
