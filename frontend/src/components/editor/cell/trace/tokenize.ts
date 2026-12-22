/* Copyright 2026 Marimo. All rights reserved. */

export interface TraceToken {
  kind: "code" | "marker" | "value" | "error";
  text: string;
}

const MARKERS = /(<<<|===|==!|>>>)/;

/**
 * Split a `<<<expression===value>>>` trace into runs for highlighting.
 *
 * Purely cosmetic: joining the texts always gives back the input, even when
 * the source itself contains something that looks like a marker.
 */
export function tokenizeTrace(trace: string): TraceToken[] {
  // For each open `<<<`, the kind of text that follows at its level.
  const open: Array<TraceToken["kind"]> = [];
  const tokens: TraceToken[] = [];
  // With the capturing group, odd entries are the markers.
  for (const [index, text] of trace.split(MARKERS).entries()) {
    if (!text) {
      continue;
    }
    const isMarker = index % 2 === 1 && (text === "<<<" || open.length > 0);
    if (!isMarker) {
      tokens.push({ kind: open.at(-1) ?? "code", text });
      continue;
    }
    if (text === "<<<") {
      open.push("code");
    } else if (text === ">>>") {
      open.pop();
    } else {
      open[open.length - 1] = text === "==!" ? "error" : "value";
    }
    tokens.push({ kind: "marker", text });
  }
  return tokens;
}
