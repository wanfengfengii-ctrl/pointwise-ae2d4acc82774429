"""HTTP adapters for the capture-window endpoints."""

import sqlite3

from capture.service import CaptureService
from capture.store import CaptureConflict, CaptureFormat, CaptureMissing


def _respond(call):
    try:
        return 200, call()
    except CaptureFormat as error:
        return 400, {'error': str(error)}
    except CaptureMissing as error:
        return 404, {'error': str(error)}
    except CaptureConflict as error:
        return 409, {'error': str(error)}


def handle_open_capture(db: sqlite3.Connection, body: object) -> tuple[int, dict]:
    return _respond(lambda: CaptureService(db).open_window(body))


def handle_get_capture(db: sqlite3.Connection, request_id: str,
                       query: dict[str, list[str]]) -> tuple[int, dict]:
    return _respond(lambda: CaptureService(db).get_view(request_id, query))


def handle_report_capture(db: sqlite3.Connection, request_id: str,
                          body: object) -> tuple[int, dict]:
    return _respond(lambda: CaptureService(db).report(request_id, body))


def handle_cancel_capture(db: sqlite3.Connection, request_id: str,
                          body: object) -> tuple[int, dict]:
    return _respond(lambda: CaptureService(db).cancel(request_id, body))
