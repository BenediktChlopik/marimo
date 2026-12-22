/* Copyright 2026 Marimo. All rights reserved. */
import { useAtom, useAtomValue } from "jotai";
import type React from "react";
import { useMemo } from "react";
import { CopyClipboardIcon } from "@/components/icons/copy-icon";
import type { CellId } from "@/core/cells/ids";
import {
  cellTracesAtom,
  type TraceViewMode,
  traceViewModesAtom,
} from "@/core/cells/trace-state";
import { cn } from "@/utils/cn";
import { type TraceToken, tokenizeTrace } from "./tokenize";

const MODES: Array<{ mode: TraceViewMode; label: string }> = [
  { mode: "code", label: "Code" },
  { mode: "trace", label: "Trace" },
  { mode: "both", label: "Both" },
];

const TOKEN_CLASS: Record<TraceToken["kind"], string | undefined> = {
  code: undefined,
  marker: "text-muted-foreground",
  value: "text-(--blue-11)",
  error: "text-(--red-11)",
};

interface Props {
  cellId: CellId;
  /** The current source, to tell whether the trace is out of date. */
  code: string;
  /** Whether the last run request did not execute this cell. */
  skipped: boolean;
  /** Whether the cell's code is collapsed, which also hides the trace. */
  hidden: boolean;
  /** The code editor. It stays mounted while the trace is shown alone. */
  children: React.ReactNode;
}

/**
 * Wraps a cell's editor with a switch between the source and the traced
 * source. Renders only the editor until the kernel has sent a trace.
 */
export const CellTraceView: React.FC<Props> = ({
  cellId,
  code,
  skipped,
  hidden,
  children,
}) => {
  const trace = useAtomValue(cellTracesAtom).get(cellId);
  const [modes, setModes] = useAtom(traceViewModesAtom);
  const available = trace?.trace != null && !hidden;
  const mode = available ? (modes.get(cellId) ?? "code") : "code";

  const text = trace?.trace ?? "";
  const tokens = useMemo(() => tokenizeTrace(text), [text]);

  let note: string | null = null;
  if (trace && trace.code !== code) {
    note = "Code has changed since this run.";
  } else if (skipped) {
    note = "This cell did not run; the trace is from an earlier run.";
  }

  // The wrapper is always present, so that the editor is not remounted when the
  // first trace arrives. Without a trace, `contents` removes it from layout.
  return (
    <div className={available ? "flex w-full min-w-0 flex-col" : "contents"}>
      {available && (
        <fieldset
          className="flex gap-0.5 px-2 pt-1 print:hidden"
          aria-label="Cell view"
          data-testid="cell-trace-switch"
        >
          {MODES.map((option) => (
            <button
              type="button"
              key={option.mode}
              aria-pressed={mode === option.mode}
              className={cn(
                "rounded-sm px-1.5 text-xs text-muted-foreground hover:text-foreground",
                mode === option.mode && "bg-muted text-foreground",
              )}
              onClick={(event) => {
                event.stopPropagation();
                setModes(new Map(modes).set(cellId, option.mode));
              }}
            >
              {option.label}
            </button>
          ))}
        </fieldset>
      )}
      {/* `contents` keeps the editor's layout as if there were no wrapper. */}
      <div className={mode === "trace" ? "hidden" : "contents"}>{children}</div>
      {mode !== "code" && (
        <div
          className={cn("group relative", mode === "both" && "border-t")}
          data-testid="cell-trace"
          // Double-clicking selects text here; it must not reach the cell.
          onDoubleClick={(event) => event.stopPropagation()}
        >
          {note && (
            <div className="px-3 pt-1 text-xs text-muted-foreground">
              {note}
            </div>
          )}
          <pre className="max-h-96 overflow-auto px-3 py-2 font-code text-sm whitespace-pre-wrap break-words">
            {tokens.map((token, index) => (
              <span key={index} className={TOKEN_CLASS[token.kind]}>
                {token.text}
              </span>
            ))}
          </pre>
          <CopyClipboardIcon
            value={text}
            buttonClassName="absolute top-1 right-2 opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
            className="h-3.5 w-3.5"
          />
        </div>
      )}
    </div>
  );
};
