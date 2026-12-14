import { useCallback, useEffect, useState } from "react";

/** The time that a copy button says "Copied", in ms. */
const COPIED_MS = 2000;

/** A function that copies a text, and whether it copied a text just now. */
export interface Copy {
  /**
   * Copy a text to the clipboard. `null` where the browser gives no clipboard
   * to the page, such as a page on plain HTTP.
   */
  readonly copy: ((text: string) => void) | null;
  /** Whether the last copy ended less than 2 s ago. */
  readonly copied: boolean;
}

/** Return a function that copies a text to the clipboard. */
export function useCopy(): Copy {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) {
      return;
    }

    const timeout = setTimeout(() => setCopied(false), COPIED_MS);
    return () => clearTimeout(timeout);
  }, [copied]);

  const copy = useCallback((text: string) => {
    navigator.clipboard.writeText(text).then(
      () => setCopied(true),
      (error) => console.error("Error copying the text:", error),
    );
  }, []);

  // The browser gives the clipboard only to a secure context.
  return { copy: navigator.clipboard === undefined ? null : copy, copied };
}
