# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from marimo._messaging.notification import (
    CellTraceNotification,
    NotificationMessage,
)
from marimo._types.ids import CellId_t


class CellTraces(dict[CellId_t, CellTraceNotification]):
    """The latest trace of each cell, replayed when an editor reconnects."""

    def observe(self, notification: NotificationMessage) -> None:
        if not isinstance(notification, CellTraceNotification):
            return
        if notification.trace is None:
            self.pop(notification.cell_id, None)
        else:
            self[notification.cell_id] = notification
