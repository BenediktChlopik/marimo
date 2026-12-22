/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { afterEach, describe, expect, it } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { CellId } from "@/core/cells/ids";
import {
  type CellTrace,
  cellTracesAtom,
  updateCellTraces,
} from "@/core/cells/trace-state";
import { CellTraceView } from "../CellTraceView";
import { tokenizeTrace } from "../tokenize";

const CELL = "a" as CellId;
const MESSAGE: CellTrace = {
  cell_id: CELL,
  code: "y = x + 1",
  trace: "y = <<<<<<x===4>>> + 1===5>>>",
};

afterEach(cleanup);

describe("tokenizeTrace", () => {
  it("round-trips and classifies nested values", () => {
    const tokens = tokenizeTrace(MESSAGE.trace ?? "");
    expect(tokens.map((t) => t.text).join("")).toBe(MESSAGE.trace);
    expect(tokens.filter((t) => t.kind === "value").map((t) => t.text)).toEqual(
      ["4", "5"],
    );
  });

  it("marks exceptions", () => {
    const tokens = tokenizeTrace("<<<f()==!ValueError: no>>>");
    expect(tokens.find((t) => t.kind === "error")?.text).toBe("ValueError: no");
  });

  it("leaves comparisons outside a trace alone", () => {
    expect(tokenizeTrace("a === b >>> c")).toSatisfy((tokens) =>
      (tokens as ReturnType<typeof tokenizeTrace>).every(
        (t) => t.kind === "code",
      ),
    );
  });
});

describe("updateCellTraces", () => {
  it("stores and removes traces", () => {
    const stored = updateCellTraces(new Map(), MESSAGE);
    expect(stored.get(CELL)).toBe(MESSAGE);
    const removed = updateCellTraces(stored, { ...MESSAGE, trace: null });
    expect(removed.size).toBe(0);
  });
});

function renderView(traced: boolean, code = MESSAGE.code, skipped = false) {
  const store = createStore();
  if (traced) {
    store.set(cellTracesAtom, new Map([[CELL, MESSAGE]]));
  }
  return render(
    <Provider store={store}>
      <TooltipProvider>
        <CellTraceView
          cellId={CELL}
          code={code}
          skipped={skipped}
          hidden={false}
        >
          <div data-testid="editor" />
        </CellTraceView>
      </TooltipProvider>
    </Provider>,
  );
}

describe("CellTraceView", () => {
  it("shows only the editor without a trace", () => {
    renderView(false);
    expect(screen.queryByTestId("cell-trace-switch")).toBeNull();
    expect(screen.getByTestId("editor")).toBeTruthy();
  });

  it("switches between code, trace and both", () => {
    renderView(true);
    const editorWrapper = () => screen.getByTestId("editor").parentElement;
    expect(screen.queryByTestId("cell-trace")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Trace" }));
    expect(screen.getByTestId("cell-trace").textContent).toContain(
      MESSAGE.trace,
    );
    expect(editorWrapper()?.className).toBe("hidden");

    fireEvent.click(screen.getByRole("button", { name: "Both" }));
    expect(screen.getByTestId("cell-trace")).toBeTruthy();
    expect(editorWrapper()?.className).toBe("contents");
  });

  it("says when the trace is out of date", () => {
    renderView(true, "y = x + 2");
    fireEvent.click(screen.getByRole("button", { name: "Trace" }));
    expect(screen.getByText("Code has changed since this run.")).toBeTruthy();
  });
});
