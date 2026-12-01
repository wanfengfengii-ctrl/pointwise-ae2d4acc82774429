"""Regression tests for the capture-badge (不停屏核照) feature.

The public drill ``samples.capture_camera`` already encodes the two scenario
groups from CAPTURE.md; these tests run that drill under both hall policies and
add the HTTP status/contract edge cases and restart recovery.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from desk.bootstrap import seed_session
from desk.server import DEFAULT_SEED
from samples import capture_camera as cc
from tests.fixture import SESSION, http_request


class PolicyRig(cc.Rig):
    """The sample Rig with an explicit hall-wide capture policy in its seed."""

    def __init__(self, directory: Path, policy: str):
        super().__init__(directory, True)
        seed = json.loads(DEFAULT_SEED.read_text(encoding='utf-8'))
        seed['capture_badges'] = True
        seed['capture_policy'] = policy
        self.seed.write_text(json.dumps(seed, ensure_ascii=False), encoding='utf-8')

    def raw(self, path: str, body: object = None):
        return http_request(self.base, path, body)


class CaptureFeatureTests(unittest.TestCase):
    def make_rig(self, policy: str = 'fixed') -> PolicyRig:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return PolicyRig(Path(directory.name), policy)

    def make_plain_rig(self) -> cc.Rig:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return cc.Rig(Path(directory.name), False)

    # ------------------------------------------------- the documented drills
    def test_group1_same_pixels_a_then_b(self):
        for policy in ('fixed', 'relabel'):
            with self.subTest(policy=policy):
                rig = self.make_rig(policy)
                evidence = cc.same_picture(rig, True)
                self.assertEqual(evidence['appearances'], [[1, 1, 10], [2, 1, 11]])
                self.assertEqual(evidence['receipt'], {
                    'badge': evidence['receipt']['badge'], 'dispatch_id': 1,
                    'frame_id': 1, 'first_shown_pulse': 10,
                })

    def test_group2_policy_branches(self):
        for policy, open_bc_status in (('fixed', 409), ('relabel', 200)):
            with self.subTest(policy=policy):
                rig = self.make_rig(policy)
                settlement = cc.after_settlement(rig)
                self.assertEqual(settlement['policy'], policy)
                self.assertEqual(settlement['open_BC_status'], open_bc_status)
                # C's color is always opposite A's in the settled coloring.
                self.assertNotEqual(settlement['A_badge'], settlement['C_badge'])

    # ------------------------------------------------------------- 400 forms
    def test_open_request_format_errors(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            valid = {'session_id': SESSION, 'position': 'left',
                     'request_id': 'V', 'dispatch_ids': [a, b]}
            bad_bodies = [
                [], 'x', {},
                {**valid, 'session_id': 1},
                {**valid, 'session_id': '   '},
                {**valid, 'position': ''},
                {**valid, 'request_id': ''},
                {**valid, 'dispatch_ids': [a]},
                {**valid, 'dispatch_ids': [a, b, a]},
                {**valid, 'dispatch_ids': [a, a]},
                {**valid, 'dispatch_ids': [0, b]},
                {**valid, 'dispatch_ids': [-1, b]},
                {**valid, 'dispatch_ids': [a, 1.5]},
                {**valid, 'dispatch_ids': [a, True]},
                {**valid, 'dispatch_ids': [2**63, b]},
                {**valid, 'dispatch_ids': 'ab'},
            ]
            for body in bad_bodies:
                status, data = rig.raw('/capture-windows', body)
                self.assertEqual(status, 400, (body, status, data))
            # The valid request still works after all malformed attempts.
            self.assertEqual(rig.open('V', a, b)['status'], 'open')

            status, data = rig.raw('/capture-windows/V/report',
                                   {'session_id': SESSION, 'badge': 'red'})
            self.assertEqual(status, 400, data)
            status, data = rig.raw('/capture-windows/V/report',
                                   {'session_id': SESSION})
            self.assertEqual(status, 400, data)
            status, data = rig.raw('/capture-windows/V?session_id=', None)
            self.assertEqual(status, 400, data)

    # ------------------------------------------------------------- 404 unknown
    def test_unknown_targets_return_404(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            self.assertEqual(rig.raw('/capture-windows', {
                'session_id': 'unknown', 'position': 'left',
                'request_id': 'X', 'dispatch_ids': [a, b]})[0], 404)
            self.assertEqual(rig.raw('/capture-windows', {
                'session_id': SESSION, 'position': 'roof',
                'request_id': 'X', 'dispatch_ids': [a, b]})[0], 404)
            self.assertEqual(rig.raw('/capture-windows', {
                'session_id': SESSION, 'position': 'left',
                'request_id': 'X', 'dispatch_ids': [a, 999999]})[0], 404)
            self.assertEqual(
                rig.raw(f'/capture-windows/NOPE?session_id={SESSION}')[0], 404)
            self.assertEqual(
                rig.raw(f'/capture-windows/NOPE/report',
                        {'session_id': SESSION, 'badge': 'black'})[0], 404)
            self.assertEqual(
                rig.raw(f'/capture-windows/NOPE/cancel',
                        {'session_id': SESSION})[0], 404)
            self.assertEqual(
                rig.raw('/capture-windows/NOPE?session_id=unknown')[0], 404)

    # --------------------------------------------- scope and eligibility 409
    def test_dispatch_must_share_session_and_position(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            a = rig.order(sheet, 'A')
            right_dispatch = rig.order(sheet, 'R', position='right')
            status, data = rig.raw('/capture-windows', {
                'session_id': SESSION, 'position': 'left', 'request_id': 'SCOPE-P',
                'dispatch_ids': [a, right_dispatch]})
            self.assertEqual(status, 409, data)

            conn = sqlite3.connect(rig.db)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute('BEGIN IMMEDIATE')
                seed_session(conn, {
                    'session_id': 'evening', 'name': '夜场',
                    'placements': [{'position': 'left', 'screen_id': 'panel-E',
                                    'name': '夜左屏'}],
                })
                conn.commit()
            finally:
                conn.close()
            evening = rig.call('/dispatches', {
                'session_id': 'evening', 'position': 'left',
                'frame_id': sheet['left_frame_id'], 'request_id': 'E1'})['dispatch_id']
            status, data = rig.raw('/capture-windows', {
                'session_id': SESSION, 'position': 'left', 'request_id': 'SCOPE-S',
                'dispatch_ids': [a, evening]})
            self.assertEqual(status, 409, data)

    def test_candidate_eligibility_current_front_or_never_shown(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            c = rig.order(sheet, 'C')
            rig.open('AB', a, b)
            rig.deliver(a)
            rig.pulse(10)
            rig.deliver(b)
            rig.pulse(11)  # B is now front; A has left the slot
            rig.open('AC', a, c, 409)  # A was shown and is not current front
            view = rig.open('BC', b, c)  # B current front, C never shown
            self.assertEqual(view['status'], 'open')

    def test_triangle_is_rejected_and_old_orders_kept(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            a, b, c, d = [rig.order(sheet, name) for name in 'ABCD']
            rig.open('AB', a, b)
            rig.open('CD', c, d)
            rig.open('BD', b, d)
            rig.open('AD', a, d, 409)
            self.assertEqual(rig.window('AB')['status'], 'open')
            self.assertEqual(rig.window('CD')['status'], 'open')
            self.assertEqual(rig.window('BD')['status'], 'open')
            self.assertEqual(rig.raw(f'/capture-windows/AD?session_id={SESSION}')[0], 404)
            # Reusing a number with changed parameters is a 409.
            rig.open('AB', a, c, 409)

    # ------------------------------------------------------- report lifecycle
    def test_report_signs_against_opened_fact_and_is_idempotent(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            frame = sheet['left_frame_id']
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            view = rig.open('AB', a, b)
            self.assertEqual(set(view), {
                'session_id', 'position', 'request_id', 'dispatch_ids',
                'policy', 'status', 'receipt'})
            self.assertEqual(view['dispatch_ids'], [a, b])
            self.assertIsNone(view['receipt'])

            rig.deliver(a)
            pulse = rig.pulse(10)
            left = next(row for row in pulse['screens'] if row['position'] == 'left')
            self.assertEqual(set(left), {
                'position', 'screen_id', 'frame_id', 'badge', 'capture_request_ids'})
            self.assertEqual(left['frame_id'], frame)
            self.assertEqual(left['capture_request_ids'], ['AB'])
            photo = left['badge']
            self.assertIn(photo, ('black', 'white'))
            opposite = 'white' if photo == 'black' else 'black'

            status, data = rig.raw(f'/capture-windows/AB/report',
                                   {'session_id': SESSION, 'badge': opposite})
            self.assertEqual(status, 409, data)
            self.assertEqual(rig.window('AB')['status'], 'open')

            signed = rig.report('AB', photo)
            self.assertEqual(signed['status'], 'signed')
            self.assertEqual(signed['receipt'], {
                'badge': photo, 'dispatch_id': a, 'frame_id': frame,
                'first_shown_pulse': 10})
            self.assertEqual(rig.report('AB', photo), signed)
            rig.report('AB', opposite, 409)
            status, data = rig.raw(f'/capture-windows/AB/cancel',
                                   {'session_id': SESSION})
            self.assertEqual(status, 409, data)
            self.assertEqual(rig.window('AB'), signed)

    def test_cancel_is_idempotent_and_blocks_late_report(self):
        rig = self.make_rig()
        with rig.running():
            sheet = rig.sheet()
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            rig.open('W', a, b)
            cancelled = rig.cancel('W')
            self.assertEqual(cancelled['status'], 'cancelled')
            self.assertIsNone(cancelled['receipt'])
            self.assertEqual(rig.cancel('W'), cancelled)
            rig.report('W', 'black', 409)
            self.assertEqual(rig.window('W')['status'], 'cancelled')

    # ------------------------------------------------------------- restart
    def test_restart_recovers_orders_and_receipts(self):
        rig = self.make_rig('relabel')
        with rig.running():
            sheet = rig.sheet()
            frame = sheet['left_frame_id']
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            c = rig.order(sheet, 'C')
            rig.open('AB', a, b)
            rig.open('CD', c, a)
            rig.deliver(a)
            pulse = rig.pulse(10)
            photo = next(row for row in pulse['screens']
                         if row['position'] == 'left')['badge']
            signed = rig.report('AB', photo)
            self.assertEqual(signed['receipt'], {
                'badge': photo, 'dispatch_id': a, 'frame_id': frame,
                'first_shown_pulse': 10})
        with rig.running():
            self.assertEqual(rig.report('AB', photo), signed)
            self.assertEqual(rig.open('AB', a, b), signed)
            self.assertEqual(rig.window('CD')['status'], 'open')
            self.assertEqual(rig.cancel('CD')['status'], 'cancelled')
            rig.report('CD', photo, 409)

    # --------------------------------------------- pulse shape and disabled
    def test_switch_to_standby_candidate_keeps_opposite_color(self):
        # Order opened while the first candidate is current front and the
        # second waits in standby; the next pulse switches screens.  The ended
        # instance's final color stays a constraint, so the new candidate is
        # always the opposite color for the open order.
        for policy in ('fixed', 'relabel'):
            with self.subTest(policy=policy):
                rig = self.make_rig(policy)
                with rig.running():
                    sheet = rig.sheet()
                    frame = sheet['left_frame_id']
                    standby_dispatch = rig.order(sheet, 'X')
                    front_dispatch = rig.order(sheet, 'Y')
                    rig.deliver(front_dispatch)
                    first = rig.pulse(10)
                    front_badge = next(
                        row for row in first['screens'] if row['position'] == 'left')['badge']
                    rig.deliver(standby_dispatch)
                    rig.open('O1', front_dispatch, standby_dispatch)
                    switched = rig.pulse(11)
                    row = next(r for r in switched['screens']
                               if r['position'] == 'left')
                    self.assertEqual(row['capture_request_ids'], ['O1'])
                    self.assertNotEqual(row['badge'], front_badge)
                    signed = rig.report('O1', row['badge'])
                    self.assertEqual(signed['receipt'], {
                        'badge': row['badge'],
                        'dispatch_id': standby_dispatch,
                        'frame_id': frame, 'first_shown_pulse': 11})

    def test_empty_screen_reports_null_badge_and_no_grants(self):
        rig = self.make_rig()
        with rig.running():
            pulse = rig.pulse(0)
            self.assertEqual(len(pulse['screens']), 2)
            for row in pulse['screens']:
                self.assertIsNone(row['badge'])
                self.assertEqual(row['capture_request_ids'], [])

    def test_disabled_session_keeps_legacy_pulse_shape(self):
        rig = self.make_plain_rig()
        with rig.running():
            sheet = rig.sheet()
            a = rig.order(sheet, 'A')
            b = rig.order(sheet, 'B')
            rig.deliver(a)
            pulse = rig.pulse(10)
            left = next(row for row in pulse['screens'] if row['position'] == 'left')
            self.assertNotIn('badge', left)
            self.assertNotIn('capture_request_ids', left)
            status, data = http_request(
                rig.base, '/capture-windows',
                {'session_id': SESSION, 'position': 'left', 'request_id': 'DUP',
                 'dispatch_ids': [a, a]})
            self.assertEqual(status, 400, data)
            status, data = http_request(
                rig.base, '/capture-windows',
                {'session_id': SESSION, 'position': 'left', 'request_id': 'OFF',
                 'dispatch_ids': [a, b]})
            self.assertEqual(status, 409, data)


if __name__ == '__main__':
    unittest.main()
