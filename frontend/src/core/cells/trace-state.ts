/* Copyright 2026 Marimo. All rights reserved. */
import { atom, type createStore } from "jotai";
import type {
  NotificationMessage,
  NotificationMessageData,
} from "@/core/kernel/messages";
import type { CellId } from "./ids";

export type CellTrace = NotificationMessageData<"cell-trace">;

/** What a traced cell shows: its source, the source with values, or both. */
export type TraceViewMode = "code" | "trace" | "both";

/** The latest trace of each cell, as sent by the kernel. */
export const cellTracesAtom = atom<ReadonlyMap<string, CellTrace>>(new Map());

/** The view chosen per cell; cells without an entry show code. */
export const traceViewModesAtom = atom<ReadonlyMap<CellId, TraceViewMode>>(
  new Map(),
);

/** Store a `cell-trace` message. A null trace removes the previous one. */
export function updateCellTraces(
  traces: ReadonlyMap<string, CellTrace>,
  message: CellTrace,
): ReadonlyMap<string, CellTrace> {
  if (message.trace == null && !traces.has(message.cell_id)) {
    return traces;
  }
  const next = new Map(traces);
  if (message.trace == null) {
    next.delete(message.cell_id);
  } else {
    next.set(message.cell_id, message);
  }
  return next;
}

/** Handle a `cell-trace` message. Returns false for every other message. */
export function receiveCellTrace(
  store: ReturnType<typeof createStore>,
  message: NotificationMessage,
): message is Extract<NotificationMessage, { op: "cell-trace" }> {
  if (message.op === "kernel-ready") {
    // The session replay that follows restores the retained traces.
    store.set(cellTracesAtom, new Map());
  }
  if (message.op !== "cell-trace") {
    return false;
  }
  store.set(cellTracesAtom, (traces) => updateCellTraces(traces, message));
  return true;
}
