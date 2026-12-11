import { BaseModel } from "../../base.js";

/**
 * The widget of each parameter of the expression of a layer, by the slot of
 * its parameter in the shader, as `_parameters` of the layer holds it: the
 * reference of the model of each widget, `IPY_MODEL_` and its id.
 */
export type WidgetSlots = Readonly<Record<string, string>>;

/**
 * The widget of one parameter of the expression of a layer, in the page: the
 * value of the parameter. The layer knows the slot of the parameter in its
 * shader.
 *
 * A slider that `jsdlink` links to the widget changes the value in the page,
 * with no message to Python first. Each change calls the callback that the
 * constructor takes.
 */
export class ParameterModel extends BaseModel {
  /** The reference of the model of the widget, as `_parameters` of the layer has it. */
  get reference(): string {
    return `IPY_MODEL_${this.model.model_id}`;
  }

  /** The value of the parameter: a boolean for a `bool` parameter, and else a number. */
  get value(): number | boolean {
    return this.model.get("value");
  }
}

/**
 * Return the slot of a widget in the shader, from its reference, or
 * `undefined` for a widget whose parameter the shader does not use.
 */
export function slotOfWidget(
  slots: WidgetSlots,
  reference: string,
): number | undefined {
  for (const [slot, widget] of Object.entries(slots)) {
    if (widget === reference) {
      return Number(slot);
    }
  }
  return undefined;
}
