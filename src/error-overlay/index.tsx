import { Alert, Button } from "@heroui/react";
import type { IWidgetManager } from "@jupyter-widgets/base";
import type React from "react";
import { useEffect, useState } from "react";

import { countLabel, newestMessage, summaryOf } from "../errors/messages.js";
import { useErrorMessages } from "../hooks/errors.js";
import ErrorDetails from "./error-details.js";

/** The form in which the overlay shows the messages of a map. */
type View = "alert" | "details" | "collapsed";

interface ErrorOverlayProps {
  /** The model IDs of the `Output` widgets that Python writes the errors into. */
  readonly outputIds: readonly string[];
  /** The Jupyter widget manager, which has the models of the widgets. */
  readonly widgetManager: IWidgetManager;
}

/**
 * The errors and the prints of a map, over its top-left corner. The overlay
 * keeps clear of the controls in the other corners, and the map keeps its
 * size when a message comes. A new message renders the overlay again, and not
 * the map. Where the alert has less than 320 pixels of width, it has no icon
 * and less padding, so that its text has room.
 */
const ErrorOverlay: React.FC<ErrorOverlayProps> = ({
  outputIds,
  widgetManager,
}) => {
  const { messages, clear } = useErrorMessages(outputIds, widgetManager);
  const [view, setView] = useState<View>("alert");
  const hasMessages = messages.length > 0;

  // After the messages go, the next message opens the alert again.
  useEffect(() => {
    if (!hasMessages) {
      setView("alert");
    }
  }, [hasMessages]);

  const newest = newestMessage(messages);
  if (newest === null) {
    return null;
  }

  const label = countLabel(messages);
  const summary = summaryOf(newest.text);
  const color = newest.kind === "error" ? "danger" : "default";

  return (
    <div className="@container pointer-events-none absolute inset-0 z-10 flex flex-col items-start pt-2.5 pr-12 pb-20 pl-2.5">
      {view === "collapsed" ? (
        <Button
          size="sm"
          color={color}
          className="pointer-events-auto shadow-medium"
          onPress={() => setView("alert")}
        >
          {label}
        </Button>
      ) : (
        <Alert
          color={color}
          variant="faded"
          title={label}
          description={
            <span className="line-clamp-2 break-words" title={summary}>
              {summary}
            </span>
          }
          isVisible
          onClose={() => setView("collapsed")}
          closeButtonProps={{ "aria-label": "Collapse", size: "sm" }}
          className={`pointer-events-auto max-h-full grow-0 shadow-medium ${view === "details" ? "max-w-3xl" : "max-w-2xl"}`}
          classNames={{
            base: "items-stretch @max-xs:px-2",
            iconWrapper: "@max-xs:hidden",
            mainWrapper: "min-h-0 min-w-0 items-stretch @max-xs:ms-0",
          }}
        >
          {view === "details" ? (
            <ErrorDetails
              messages={messages}
              color={color}
              onHide={() => setView("alert")}
              onClear={clear}
            />
          ) : (
            <Button
              size="sm"
              color={color}
              variant="flat"
              className="mt-2 self-start"
              onPress={() => setView("details")}
            >
              Show details
            </Button>
          )}
        </Alert>
      )}
    </div>
  );
};

export default ErrorOverlay;
