/* Copyright 2026 Marimo. All rights reserved. */
import { StreamLanguage } from "@codemirror/language";
import { clojure } from "@codemirror/legacy-modes/mode/clojure";
import type { Extension } from "@codemirror/state";
import { filenameAtom } from "@/core/saving/file-state";
import { store } from "@/core/state/jotai";

/**
 * The language support for cells of a `.hy` notebook, or null in any other.
 *
 * Python tooling would only get in the way there. Clojure's highlighting is the
 * closest to Hy's.
 */
export function hyLanguageSupport(): Extension | null {
  return store.get(filenameAtom)?.endsWith(".hy")
    ? StreamLanguage.define(clojure)
    : null;
}
