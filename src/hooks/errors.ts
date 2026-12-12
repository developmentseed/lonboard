import type { IWidgetManager, WidgetModel } from "@jupyter-widgets/base";
import { useCallback, useEffect, useState } from "react";

import type { Message } from "../errors/messages.js";
import { messagesOfOutputs } from "../errors/messages.js";
import { loadModel } from "../model/initialize.js";

/** The messages of the `Output` widgets of a map, and a function that clears them. */
export interface ErrorMessages {
  /** The messages of each `Output` widget, in the order of the widgets. */
  readonly messages: readonly Message[];
  /** Remove the messages from each `Output` widget, also in Python. */
  readonly clear: () => void;
}

/**
 * Return the messages of the `Output` widgets that Python writes the errors
 * of a map into. The messages follow each change of the widgets.
 *
 * @param outputIds - The model IDs of the `Output` widgets.
 * @param widgetManager - The Jupyter widget manager.
 */
export function useErrorMessages(
  outputIds: readonly string[],
  widgetManager: IWidgetManager,
): ErrorMessages {
  const [models, setModels] = useState<WidgetModel[]>([]);
  const [messages, setMessages] = useState<Message[]>([]);

  useEffect(() => {
    let isCurrent = true;
    // A page can lack the model of an output, such as the output of a default
    // control in a Solara app. The map still shows the errors of the others.
    Promise.allSettled(
      outputIds.map((id) => loadModel(widgetManager, id)),
    ).then((results) => {
      const loaded = [];
      for (const result of results) {
        if (result.status === "fulfilled") {
          loaded.push(result.value);
        } else {
          console.error("Error loading an output of errors:", result.reason);
        }
      }

      if (isCurrent) {
        setModels(loaded);
      }
    });
    return () => {
      isCurrent = false;
    };
  }, [outputIds, widgetManager]);

  useEffect(() => {
    const update = () =>
      setMessages(
        models.flatMap((model) => messagesOfOutputs(model.get("outputs"))),
      );
    update();

    for (const model of models) {
      model.on("change:outputs", update);
    }

    return () => {
      for (const model of models) {
        model.off("change:outputs", update);
      }
    };
  }, [models]);

  const clear = useCallback(() => {
    for (const model of models) {
      model.set("outputs", []);
      model.save_changes();
    }
  }, [models]);

  return { messages, clear };
}
