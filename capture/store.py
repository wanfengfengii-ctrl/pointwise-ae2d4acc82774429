"""Persistence for capture-badge windows, capture facts and instance colors."""

import json
import sqlite3
from dataclasses import dataclass


MAX_INTEGER = 2**63 - 1
BADGES = ('black', 'white')
POLICIES = ('fixed', 'relabel')
OPEN = 'open'
SIGNED = 'signed'
CANCELLED = 'cancelled'


class CaptureFormat(ValueError):
    """The request body or parameters are malformed (HTTP 400)."""


class CaptureMissing(LookupError):
    """A referenced session, position, dispatch or window does not exist (404)."""


class CaptureConflict(ValueError):
    """A known object fails an eligibility/consistency rule (HTTP 409)."""


@dataclass(frozen=True)
class CaptureWindow:
    session_id: str
    request_id: str
    position: str
    screen_id: str
    dispatch_ids: tuple[int, int]
    policy: str
    status: str
    receipt_badge: str | None
    receipt_dispatch_id: int | None
    receipt_frame_id: int | None
    receipt_first_pulse: int | None

    def receipt(self) -> dict | None:
        if self.status != SIGNED:
            return None
        return {
            'badge': self.receipt_badge,
            'dispatch_id': self.receipt_dispatch_id,
            'frame_id': self.receipt_frame_id,
            'first_shown_pulse': self.receipt_first_pulse,
        }

    def view(self) -> dict:
        return {
            'session_id': self.session_id,
            'position': self.position,
            'request_id': self.request_id,
            'dispatch_ids': list(self.dispatch_ids),
            'policy': self.policy,
            'status': self.status,
            'receipt': self.receipt(),
        }


def _read_window(row: sqlite3.Row) -> CaptureWindow:
    return CaptureWindow(
        row['session_id'], row['request_id'], row['position'], row['screen_id'],
        tuple(json.loads(row['dispatch_ids_json'])), row['policy'], row['status'],
        row['receipt_badge'], row['receipt_dispatch_id'], row['receipt_frame_id'],
        row['receipt_first_pulse'],
    )


class CaptureStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    @staticmethod
    def install_schema(db: sqlite3.Connection) -> None:
        db.execute('''
            CREATE TABLE IF NOT EXISTS capture_sessions (
                session_id TEXT PRIMARY KEY REFERENCES sessions,
                policy TEXT NOT NULL CHECK (policy IN ('fixed', 'relabel'))
            )
        ''')
        db.execute('''
            CREATE TABLE IF NOT EXISTS capture_windows (
                session_id TEXT NOT NULL REFERENCES sessions,
                request_id TEXT NOT NULL,
                position TEXT NOT NULL,
                screen_id TEXT NOT NULL,
                dispatch_ids_json TEXT NOT NULL,
                policy TEXT NOT NULL CHECK (policy IN ('fixed', 'relabel')),
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'signed', 'cancelled')),
                receipt_badge TEXT CHECK (receipt_badge IN ('black', 'white')),
                receipt_dispatch_id INTEGER,
                receipt_frame_id INTEGER,
                receipt_first_pulse INTEGER,
                PRIMARY KEY (session_id, request_id),
                FOREIGN KEY (session_id, position) REFERENCES placements (session_id, position)
            )
        ''')
        db.execute('''
            CREATE TABLE IF NOT EXISTS capture_facts (
                fact_id INTEGER PRIMARY KEY,
                session_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                pulse INTEGER NOT NULL CHECK (pulse >= 0),
                position TEXT NOT NULL,
                screen_id TEXT NOT NULL,
                dispatch_id INTEGER NOT NULL,
                frame_id INTEGER NOT NULL,
                first_shown_pulse INTEGER NOT NULL,
                badge TEXT NOT NULL CHECK (badge IN ('black', 'white')),
                UNIQUE (session_id, request_id, pulse)
            )
        ''')
        db.execute('''
            CREATE TABLE IF NOT EXISTS capture_instance_badges (
                session_id TEXT NOT NULL,
                screen_id TEXT NOT NULL,
                dispatch_id INTEGER NOT NULL,
                first_shown_pulse INTEGER NOT NULL,
                badge TEXT NOT NULL CHECK (badge IN ('black', 'white')),
                PRIMARY KEY (session_id, screen_id, dispatch_id)
            )
        ''')

    def configure_seed(self, document: object) -> None:
        """Persist the seed-level capture switch and hall-wide policy."""
        if not isinstance(document, dict) or document.get('capture_badges') is not True:
            return
        policy = document.get('capture_policy', 'fixed')
        if policy not in POLICIES:
            raise CaptureFormat('capture_policy must be "fixed" or "relabel"')
        session_id = document.get('session_id')
        self.db.execute('''
            INSERT INTO capture_sessions (session_id, policy) VALUES (?, ?)
            ON CONFLICT (session_id) DO UPDATE SET policy = excluded.policy
        ''', (session_id, policy))

    def get_policy(self, session_id: str) -> str | None:
        row = self.db.execute(
            'SELECT policy FROM capture_sessions WHERE session_id = ?', (session_id,),
        ).fetchone()
        return row['policy'] if row is not None else None

    def get_window(self, session_id: str, request_id: str) -> CaptureWindow | None:
        row = self.db.execute(
            'SELECT * FROM capture_windows WHERE session_id = ? AND request_id = ?',
            (session_id, request_id),
        ).fetchone()
        return _read_window(row) if row is not None else None

    def list_windows(self, session_id: str, position: str | None = None,
                     status: str | None = None) -> list[CaptureWindow]:
        sql = 'SELECT * FROM capture_windows WHERE session_id = ?'
        params: list[object] = [session_id]
        if position is not None:
            sql += ' AND position = ?'
            params.append(position)
        if status is not None:
            sql += ' AND status = ?'
            params.append(status)
        sql += ' ORDER BY rowid'
        return [_read_window(row) for row in self.db.execute(sql, params)]

    def insert_window(self, *, session_id: str, request_id: str, position: str,
                     screen_id: str, dispatch_ids: tuple[int, int], policy: str) -> CaptureWindow:
        self.db.execute('''
            INSERT INTO capture_windows
                (session_id, request_id, position, screen_id, dispatch_ids_json, policy, status)
            VALUES (?, ?, ?, ?, ?, ?, 'open')
        ''', (session_id, request_id, position, screen_id,
              json.dumps(list(dispatch_ids)), policy))
        window = self.get_window(session_id, request_id)
        if window is None:
            raise RuntimeError('capture window was not persisted')
        return window

    def sign_window(self, session_id: str, request_id: str, *, badge: str,
                     dispatch_id: int, frame_id: int, first_shown_pulse: int) -> bool:
        cursor = self.db.execute('''
            UPDATE capture_windows
               SET status = 'signed', receipt_badge = ?, receipt_dispatch_id = ?,
                   receipt_frame_id = ?, receipt_first_pulse = ?
             WHERE session_id = ? AND request_id = ? AND status = 'open'
        ''', (badge, dispatch_id, frame_id, first_shown_pulse, session_id, request_id))
        return cursor.rowcount == 1

    def cancel_window(self, session_id: str, request_id: str) -> bool:
        cursor = self.db.execute('''
            UPDATE capture_windows SET status = 'cancelled'
             WHERE session_id = ? AND request_id = ? AND status = 'open'
        ''', (session_id, request_id))
        return cursor.rowcount == 1

    def add_fact(self, *, session_id: str, request_id: str, pulse: int, position: str,
                 screen_id: str, dispatch_id: int, frame_id: int,
                 first_shown_pulse: int, badge: str) -> None:
        self.db.execute('''
            INSERT INTO capture_facts
                (session_id, request_id, pulse, position, screen_id, dispatch_id,
                 frame_id, first_shown_pulse, badge)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (session_id, request_id, pulse, position, screen_id, dispatch_id,
              frame_id, first_shown_pulse, badge))

    def list_facts(self, session_id: str, request_id: str) -> list[sqlite3.Row]:
        return self.db.execute('''
            SELECT * FROM capture_facts
            WHERE session_id = ? AND request_id = ?
            ORDER BY pulse, fact_id
        ''', (session_id, request_id)).fetchall()

    def has_open_order_fact(self, session_id: str, screen_id: str, dispatch_id: int) -> bool:
        row = self.db.execute('''
            SELECT 1 FROM capture_facts AS f
            JOIN capture_windows AS w
              ON w.session_id = f.session_id AND w.request_id = f.request_id
            WHERE f.session_id = ? AND f.screen_id = ? AND f.dispatch_id = ?
              AND w.status = 'open'
            LIMIT 1
        ''', (session_id, screen_id, dispatch_id)).fetchone()
        return row is not None

    def get_instance_badge(self, session_id: str, screen_id: str,
                           dispatch_id: int) -> sqlite3.Row | None:
        return self.db.execute('''
            SELECT * FROM capture_instance_badges
            WHERE session_id = ? AND screen_id = ? AND dispatch_id = ?
        ''', (session_id, screen_id, dispatch_id)).fetchone()

    def list_instance_badges(self, session_id: str, screen_id: str) -> list[sqlite3.Row]:
        return self.db.execute('''
            SELECT * FROM capture_instance_badges
            WHERE session_id = ? AND screen_id = ?
            ORDER BY dispatch_id
        ''', (session_id, screen_id)).fetchall()

    def upsert_instance_badge(self, *, session_id: str, screen_id: str, dispatch_id: int,
                              first_shown_pulse: int, badge: str) -> None:
        self.db.execute('''
            INSERT INTO capture_instance_badges
                (session_id, screen_id, dispatch_id, first_shown_pulse, badge)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (session_id, screen_id, dispatch_id) DO UPDATE SET
                first_shown_pulse = excluded.first_shown_pulse,
                badge = excluded.badge
        ''', (session_id, screen_id, dispatch_id, first_shown_pulse, badge))

    def first_shown_pulse(self, session_id: str, screen_id: str, dispatch_id: int) -> int | None:
        row = self.db.execute('''
            SELECT MIN(pulse) AS first_pulse FROM shown
            WHERE session_id = ? AND screen_id = ? AND dispatch_id = ?
        ''', (session_id, screen_id, dispatch_id)).fetchone()
        return row['first_pulse'] if row is not None else None

    def has_been_shown(self, dispatch_id: int) -> bool:
        row = self.db.execute(
            'SELECT 1 FROM shown WHERE dispatch_id = ? LIMIT 1', (dispatch_id,),
        ).fetchone()
        return row is not None
