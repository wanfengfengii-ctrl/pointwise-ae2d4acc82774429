"""Capture-window business rules and per-pulse badge emission."""

import sqlite3

from capture.coloring import BADGE_BY_COLOR, BLACK, COLOR_BY_BADGE, solve_bicoloring
from capture.store import (
    BADGES,
    CANCELLED,
    OPEN,
    SIGNED,
    CaptureConflict,
    CaptureFormat,
    CaptureMissing,
    CaptureStore,
    MAX_INTEGER,
)
from desk.dispatch import DispatchStore
from desk.placements import PlacementStore
from desk.session import SessionStore, is_label
from wall.buffers import BufferStore


def parse_open_body(body: object) -> tuple[str, str, str, tuple[int, int]]:
    if not isinstance(body, dict):
        raise CaptureFormat('expected a capture-window object')
    session_id = body.get('session_id')
    position = body.get('position')
    request_id = body.get('request_id')
    if not all(is_label(value) for value in (session_id, position, request_id)):
        raise CaptureFormat('session_id, position and request_id must be printable strings')
    raw_ids = body.get('dispatch_ids')
    if not isinstance(raw_ids, list) or len(raw_ids) != 2:
        raise CaptureFormat('dispatch_ids must contain exactly two dispatch ids')
    ids = []
    for value in raw_ids:
        if type(value) is not int or not 1 <= value <= MAX_INTEGER:
            raise CaptureFormat('dispatch ids must be positive integers')
        ids.append(value)
    if ids[0] == ids[1]:
        raise CaptureFormat('the two dispatch ids must be different')
    return session_id, position, request_id, (ids[0], ids[1])


def parse_session_badge_body(body: object) -> tuple[str, str]:
    if not isinstance(body, dict):
        raise CaptureFormat('expected a report object')
    session_id = body.get('session_id')
    badge = body.get('badge')
    if not is_label(session_id):
        raise CaptureFormat('session_id must be a printable string')
    if not isinstance(badge, str) or badge not in BADGES:
        raise CaptureFormat('badge must be "black" or "white"')
    return session_id, badge


def parse_session_body(body: object) -> str:
    if not isinstance(body, dict):
        raise CaptureFormat('expected a cancel object')
    session_id = body.get('session_id')
    if not is_label(session_id):
        raise CaptureFormat('session_id must be a printable string')
    return session_id


def build_constraints(store: CaptureStore, session_id: str, position: str,
                     screen_id: str, policy: str, current_dispatch_id: int | None,
                     extra_edge: tuple[int, int] | None = None):
    """Build ``(edges, fixed_colors)`` for the open-order graph.

    Every open order is an edge.  Already-ended display instances keep their
    last emitted color (their 实显 is over).  The current front instance may
    still be re-labeled under the relabel policy unless one of its colors was
    already opened to a still-unsettled order; under the fixed policy its
    color is immutable for the whole instance life.
    """
    windows = store.list_windows(session_id, position, status=OPEN)
    edges = [(window.dispatch_ids[0], window.dispatch_ids[1]) for window in windows]
    if extra_edge is not None:
        edges.append(extra_edge)
    fixed = {}
    for row in store.list_instance_badges(session_id, screen_id):
        dispatch_id = row['dispatch_id']
        if dispatch_id != current_dispatch_id:
            fixed[dispatch_id] = COLOR_BY_BADGE[row['badge']]
        elif policy == 'fixed' or store.has_open_order_fact(
                session_id, screen_id, dispatch_id):
            fixed[dispatch_id] = COLOR_BY_BADGE[row['badge']]
    return edges, fixed


class CaptureService:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.store = CaptureStore(db)

    # ------------------------------------------------------------------ opens
    def open_window(self, body: object) -> dict:
        session_id, position, request_id, dispatch_ids = parse_open_body(body)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if SessionStore(self.db).get_session(session_id) is None:
                raise CaptureMissing('unknown session')
            policy = self.store.get_policy(session_id)
            if policy is None:
                raise CaptureConflict('capture badges are not enabled for this session')
            placement = PlacementStore(self.db).get_placement(session_id, position)
            if placement is None:
                raise CaptureMissing('unknown screen position')

            existing = self.store.get_window(session_id, request_id)
            if existing is not None:
                if (existing.position != position
                        or tuple(existing.dispatch_ids) != dispatch_ids):
                    raise CaptureConflict(
                        'request_id already binds different position or dispatch ids')
                return existing.view()

            for dispatch_id in dispatch_ids:
                order = DispatchStore(self.db).get_dispatch(dispatch_id)
                if order is None:
                    raise CaptureMissing(f'unknown dispatch {dispatch_id}')
                if order.session_id != session_id or order.position != position:
                    raise CaptureConflict(
                        'both candidates must be dispatches of this session and position')

            front = BufferStore(self.db).get_buffer(
                session_id, placement.screen_id).front
            front_dispatch = front.dispatch_id if front is not None else None
            for dispatch_id in dispatch_ids:
                if dispatch_id == front_dispatch:
                    continue
                if self.store.has_been_shown(dispatch_id):
                    raise CaptureConflict(
                        'candidate must be the current front picture or a dispatch never shown')

            edges, fixed = build_constraints(
                self.store, session_id, position, placement.screen_id, policy,
                front_dispatch, dispatch_ids)
            if solve_bicoloring(edges, fixed) is None:
                raise CaptureConflict(
                    'the new order cannot be honored together with the open orders')

            window = self.store.insert_window(
                session_id=session_id, request_id=request_id, position=position,
                screen_id=placement.screen_id, dispatch_ids=dispatch_ids, policy=policy)
            return window.view()

    # ------------------------------------------------------------------ query
    def get_view(self, request_id: str, query: dict[str, list[str]]) -> dict:
        supplied = query.get('session_id', []) if query else []
        if len(supplied) != 1 or not is_label(supplied[0]):
            raise CaptureFormat('session_id query parameter is required')
        session_id = supplied[0]
        if SessionStore(self.db).get_session(session_id) is None:
            raise CaptureMissing('unknown session')
        window = self.store.get_window(session_id, request_id)
        if window is None:
            raise CaptureMissing('unknown capture window')
        return window.view()

    # ----------------------------------------------------------------- report
    def report(self, request_id: str, body: object) -> dict:
        session_id, badge = parse_session_badge_body(body)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if SessionStore(self.db).get_session(session_id) is None:
                raise CaptureMissing('unknown session')
            window = self.store.get_window(session_id, request_id)
            if window is None:
                raise CaptureMissing('unknown capture window')
            if window.status == SIGNED:
                if window.receipt_badge == badge:
                    return window.view()
                raise CaptureConflict('signed window cannot be reported with another badge')
            if window.status == CANCELLED:
                raise CaptureConflict('cancelled window cannot receive a report')

            matches = [fact for fact in self.store.list_facts(session_id, request_id)
                       if fact['badge'] == badge]
            if not matches:
                raise CaptureConflict(
                    'badge color was never opened as a capture fact for this window')

            identities = {
                (fact['dispatch_id'], fact['frame_id'], fact['first_shown_pulse'])
                for fact in matches
            }
            if len(identities) == 1:
                dispatch_id, frame_id, first_pulse = next(iter(identities))
            else:
                earliest = min(matches, key=lambda fact: (fact['pulse'], fact['fact_id']))
                dispatch_id = earliest['dispatch_id']
                frame_id = earliest['frame_id']
                first_pulse = earliest['first_shown_pulse']

            if not self.store.sign_window(
                    session_id, request_id, badge=badge, dispatch_id=dispatch_id,
                    frame_id=frame_id, first_shown_pulse=first_pulse):
                window = self.store.get_window(session_id, request_id)
                if window is not None and window.status == SIGNED \
                        and window.receipt_badge == badge:
                    return window.view()
                raise CaptureConflict('window state changed before signing')
            return self.store.get_window(session_id, request_id).view()

    # ----------------------------------------------------------------- cancel
    def cancel(self, request_id: str, body: object) -> dict:
        session_id = parse_session_body(body)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if SessionStore(self.db).get_session(session_id) is None:
                raise CaptureMissing('unknown session')
            window = self.store.get_window(session_id, request_id)
            if window is None:
                raise CaptureMissing('unknown capture window')
            if window.status == CANCELLED:
                return window.view()
            if window.status == SIGNED:
                raise CaptureConflict('signed window cannot be cancelled')
            self.store.cancel_window(session_id, request_id)
            return self.store.get_window(session_id, request_id).view()


def enrich_pulse_screens(db: sqlite3.Connection, session_id: str, pulse: int,
                         placements: list, screens: list[dict]) -> None:
    """Add ``badge`` and ``capture_request_ids`` to one fresh pulse result.

    Runs inside the pulse transaction.  Replayed pulses return their stored
    result before this function is reached, so replay never grants new facts.
    """
    store = CaptureStore(db)
    policy = store.get_policy(session_id)
    if policy is None:
        return

    buffers = BufferStore(db)
    for placement, screen in zip(placements, screens):
        screen_id = placement.screen_id
        front = buffers.get_buffer(session_id, screen_id).front
        if front is None:
            screen['badge'] = None
            screen['capture_request_ids'] = []
            continue

        position = placement.position
        open_windows = store.list_windows(session_id, position, status=OPEN)
        granted = [window for window in open_windows
                   if front.dispatch_id in window.dispatch_ids]

        edges, fixed = build_constraints(
            store, session_id, position, screen_id, policy, front.dispatch_id)
        coloring = solve_bicoloring(edges, fixed)
        if coloring is None:
            raise RuntimeError('capture badge coloring has no consistent assignment')

        existing = store.get_instance_badge(session_id, screen_id, front.dispatch_id)
        if front.dispatch_id in fixed:
            badge = existing['badge'] if existing is not None else \
                BADGE_BY_COLOR[fixed[front.dispatch_id]]
        else:
            fallback = (COLOR_BY_BADGE[existing['badge']] if existing is not None
                        else BLACK)
            badge = BADGE_BY_COLOR[coloring.get(front.dispatch_id, fallback)]

        first_shown_pulse = store.first_shown_pulse(
            session_id, screen_id, front.dispatch_id)
        if first_shown_pulse is None:
            raise RuntimeError('front dispatch has no recorded first shown pulse')

        store.upsert_instance_badge(
            session_id=session_id, screen_id=screen_id,
            dispatch_id=front.dispatch_id, first_shown_pulse=first_shown_pulse,
            badge=badge)

        request_ids = [window.request_id for window in granted]
        for window in granted:
            store.add_fact(
                session_id=session_id, request_id=window.request_id, pulse=pulse,
                position=position, screen_id=screen_id,
                dispatch_id=front.dispatch_id, frame_id=front.frame_id,
                first_shown_pulse=first_shown_pulse, badge=badge)

        screen['badge'] = badge
        screen['capture_request_ids'] = request_ids
