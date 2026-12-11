import { BaseModel } from "../../base.js";

/**
 * The widget of one parameter of the expression of a layer, in the page: the
 * slot of the parameter in the shader, and its value.
 *
 * A slider that `jsdlink` links to the widget changes the value in the page,
 * with no message to Python first. Each change calls the callback that the
 * constructor takes.
 */
export class ParameterModel extends BaseModel {
  /** The slot of the parameter in the shader. */
  get slot(): number {
    return this.model.get("_slot");
  }

  /** The value of the parameter: a boolean for a `bool` parameter, and else a number. */
  get value(): number | boolean {
    return this.model.get("value");
  }
}
