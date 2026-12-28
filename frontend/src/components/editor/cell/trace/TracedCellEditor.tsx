/* Copyright 2026 Marimo. All rights reserved. */
import { atom, useAtomValue } from "jotai";
import { type ComponentProps, useMemo } from "react";
import { cellExecutionInputsAtom } from "@/core/executions/atoms";
import { cellExecutionView } from "@/core/executions/select";
import { CellEditor } from "../code/cell-editor";
import { CellTraceView } from "./CellTraceView";

/** A `CellEditor` that can also show the cell's trace. Takes the same props. */
export const TracedCellEditor = (props: ComponentProps<typeof CellEditor>) => {
  const { id: cellId, code, hidden = false } = props;
  const skippedAtom = useMemo(
    () =>
      atom(
        (get) =>
          cellExecutionView(get(cellExecutionInputsAtom), cellId).outcome ===
          "skipped",
      ),
    [cellId],
  );
  return (
    <CellTraceView
      cellId={cellId}
      code={code}
      skipped={useAtomValue(skippedAtom)}
      hidden={hidden}
    >
      <CellEditor {...props} />
    </CellTraceView>
  );
};
