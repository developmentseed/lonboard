import { Button } from "@heroui/react";
import type React from "react";

import type { Message } from "../errors/messages.js";
import { textOfMessages } from "../errors/messages.js";
import { useCopy } from "../hooks/copy.js";

interface ErrorDetailsProps {
  /** The messages of the map, of its layers and of its controls. */
  readonly messages: readonly Message[];
  /** The color of the alert that holds the details. */
  readonly color: "danger" | "default";
  /** Show the short form of the messages again. */
  readonly onHide: () => void;
  /** Remove the messages, also in Python. */
  readonly onClear: () => void;
}

/** The whole text of each message, which a user can read, copy and clear. */
const ErrorDetails: React.FC<ErrorDetailsProps> = ({
  messages,
  color,
  onHide,
  onClear,
}) => {
  const { copy, copied } = useCopy();

  return (
    <div className="mt-2 flex min-h-0 flex-col gap-2">
      <div className="min-h-0 divide-y divide-default-200 overflow-auto rounded-small bg-background text-foreground">
        {messages.map((message, index) => (
          <pre
            // A message has no ID. A `pre` has no state, so a key that moves
            // to another message only changes the text of the `pre`.
            // biome-ignore lint/suspicious/noArrayIndexKey: see above
            key={index}
            // The page of a host can set `word-break` on each `pre`.
            className="whitespace-pre-wrap break-words p-2 font-mono text-tiny [word-break:normal]"
          >
            {message.text.trimEnd()}
          </pre>
        ))}
      </div>
      <div className="flex shrink-0 flex-wrap gap-2">
        <Button size="sm" color={color} variant="flat" onPress={onHide}>
          Hide details
        </Button>
        {copy !== null && (
          <Button
            size="sm"
            color={color}
            variant="flat"
            onPress={() => copy(textOfMessages(messages))}
          >
            {copied ? "Copied" : "Copy"}
          </Button>
        )}
        <Button size="sm" color={color} variant="flat" onPress={onClear}>
          Clear
        </Button>
      </div>
    </div>
  );
};

export default ErrorDetails;
