# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations


def hy(code: str) -> None:
    """Write a cell in Hy.

    Use it as the only statement of a cell; see `marimo._ast.hy_cells`.

    ```python
    mo.hy(r'''
    (setv y (+ x 1))
    y
    ''')
    ```

    Args:
        code: Hy source, as a string literal.
    """
    del code
    raise RuntimeError(
        "`mo.hy` must be the only statement of a cell, with a string literal."
    )
