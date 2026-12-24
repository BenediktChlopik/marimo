;; Copyright 2026 Marimo. All rights reserved.
;; What a `.hy` notebook needs to be runnable Hy. marimo reads the file's
;; forms itself, so the macros only have to expand to nothing.

(defmacro cell [#* _forms]
  None)

(defmacro app-options [#* _forms]
  None)

(defn run [path]
  "Run the notebook at `path`, with cells in dependency order."
  (import marimo._ast.load [load-app])
  (.run (load-app path)))
