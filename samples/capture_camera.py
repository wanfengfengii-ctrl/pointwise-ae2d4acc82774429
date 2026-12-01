"""Drive exhibition playout and pass only the pictured badge to the report API."""
import argparse
import json
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from desk.server import DEFAULT_SEED, build_application, serve
from tests.fixture import ART, LEFT, RIGHT, SESSION, SESSION_PATH, http_request


class Rig:
    def __init__(self, directory, enabled):
        self.db = directory / 'gallery.sqlite3'
        self.seed = directory / 'session.json'
        seed = json.loads(DEFAULT_SEED.read_text(encoding='utf-8'))
        if enabled:
            seed['capture_badges'] = True
        self.seed.write_text(json.dumps(seed, ensure_ascii=False), encoding='utf-8')
        self.loads = {}
        self.pulses = set()

    def hold(self, envelope):
        self.loads[envelope.dispatch_id] = envelope

    @contextmanager
    def running(self):
        app = build_application(self.db, self.seed, send_load=self.hold)
        with serve(app, 0) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})
            thread.start()
            self.base = f'http://127.0.0.1:{server.server_port}'
            try:
                yield
            finally:
                server.shutdown()
                thread.join()

    def call(self, path, body=None, expected=200):
        status, data = http_request(self.base, path, body)
        assert status == expected, (path, expected, status, data)
        return data

    def sheet(self):
        revision = self.call('/artwork', {'art_id': 'orbit', 'pixels': ART})['revision_id']
        return self.call('/sheets', {'revision_id': revision, 'left': LEFT, 'right': RIGHT})

    def order(self, sheet, label, position='left'):
        body = {'session_id': SESSION, 'position': position, 'request_id': label,
                'frame_id': sheet[f'{position}_frame_id']}
        return self.call('/dispatches', body)['dispatch_id']

    def deliver(self, dispatch_id):
        envelope = self.loads[dispatch_id]
        return self.call(f'/screens/{envelope.screen_id}/loads', asdict(envelope))

    def pulse(self, number, *, replay=False):
        assert (number in self.pulses) == replay, number
        result = self.call('/pulses', {'session_id': SESSION, 'pulse': number})
        self.pulses.add(number)
        return result

    def open(self, name, a, b, expected=200):
        return self.call('/capture-windows', {'session_id': SESSION, 'request_id': name,
                         'position': 'left', 'dispatch_ids': [a, b]}, expected)

    def window(self, name):
        return self.call(f'/capture-windows/{name}?session_id={SESSION}')

    def report(self, name, badge, expected=200):
        return self.call(f'/capture-windows/{name}/report', {'session_id': SESSION,
                         'badge': badge}, expected)

    def cancel(self, name):
        return self.call(f'/capture-windows/{name}/cancel', {'session_id': SESSION})


def photograph(new_pulse, request_id):
    left = next(row for row in new_pulse['screens'] if row['position'] == 'left')
    assert request_id in left['capture_request_ids'], left
    assert left['badge'] in ('black', 'white'), left
    return left['badge']


def opposite(badge):
    return {'black': 'white', 'white': 'black'}[badge]


def assert_receipt(view, badge, dispatch_id, frame_id, pulse):
    assert view['status'] == 'signed', view
    assert view['receipt'] == {'badge': badge, 'dispatch_id': dispatch_id,
                               'frame_id': frame_id, 'first_shown_pulse': pulse}, view


def same_picture(rig, enabled):
    with rig.running():
        sheet = rig.sheet()
        a, b, c, d = [rig.order(sheet, name) for name in 'ABCD']
        right = rig.order(sheet, 'R', 'right')
        if enabled:
            rig.open('AB', a, b)
            rig.open('CD', c, d)
            rig.open('BD', b, d)
            rig.open('AD', a, d, 409)
        rig.deliver(a)
        first = rig.pulse(10)
        if enabled:
            photo = photograph(first, 'AB')
            rig.report('AB', opposite(photo), 409)
            assert rig.window('AB')['status'] == 'open'
        rig.deliver(b)
        rig.deliver(right)
        second = rig.pulse(11)
        assert [row['dispatch_id'] for row in second['shown']] == [b, right]
        if enabled:
            assert photograph(second, 'AB') == opposite(photo)
    with rig.running():
        assert rig.pulse(10, replay=True) == first
        history = rig.call(SESSION_PATH + '/shown?position=left')
        appearances = [[row['dispatch_id'], row['frame_id'], row['pulse']] for row in history]
        frame = sheet['left_frame_id']
        assert appearances == [[a, frame, 10], [b, frame, 11]], appearances
        evidence = {'appearances': appearances, 'right_at_11': right}
        if enabled:
            signed = rig.report('AB', photo)
            assert_receipt(signed, photo, a, frame, 10)
            assert rig.report('AB', photo) == signed
            assert rig.open('AB', a, b) == signed
            rig.open('AB', b, c, 409)
            rig.report('AB', opposite(photo), 409)
            assert rig.cancel('BD')['status'] == 'cancelled'
            rig.report('BD', photograph(second, 'BD'), 409)
            assert rig.window('CD')['status'] == 'open'
            evidence['receipt'] = signed['receipt']
        return evidence


def after_settlement(rig):
    with rig.running():
        sheet = rig.sheet()
        frame = sheet['left_frame_id']
        a, b, c = [rig.order(sheet, name) for name in 'ABC']
        policy = rig.open('AB', a, b)['policy']
        assert policy in ('fixed', 'relabel'), policy
        rig.open('AC', a, c)
        rig.deliver(a)
        first = rig.pulse(10)
        a_badge = photograph(first, 'AB')
        assert photograph(first, 'AC') == a_badge
        rig.deliver(b)
        second = rig.pulse(11)
        b_badge = photograph(second, 'AB')
        assert b_badge == opposite(a_badge)
        signed = rig.report('AB', b_badge)
        assert_receipt(signed, b_badge, b, frame, 11)
    with rig.running():
        status = 409 if policy == 'fixed' else 200
        rig.open('BC', b, c, status)
        assert rig.pulse(11, replay=True) == second
        if policy == 'relabel':
            rig.report('BC', b_badge, 409)
            rig.report('BC', a_badge, 409)
            third = rig.pulse(12)
            assert third['shown'] == [], third
            assert photograph(third, 'BC') == a_badge
        rig.deliver(c)
        fourth = rig.pulse(13)
        assert photograph(fourth, 'AC') == b_badge
        if policy == 'relabel':
            assert photograph(fourth, 'BC') == b_badge
            assert_receipt(rig.report('BC', a_badge), a_badge, b, frame, 11)
        assert_receipt(rig.report('AC', a_badge), a_badge, a, frame, 10)
        assert rig.report('AB', b_badge) == signed
        return {'policy': policy, 'open_BC_status': status, 'A_badge': a_badge,
                'B_original_badge': b_badge, 'C_badge': photograph(fourth, 'AC')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feature', action='store_true', help='exercise capture windows')
    enabled = parser.parse_args().feature
    with TemporaryDirectory() as path:
        evidence = same_picture(Rig(Path(path), enabled), enabled)
    if enabled:
        with TemporaryDirectory() as path:
            evidence['after_settlement'] = after_settlement(Rig(Path(path), True))
    print('CAPTURE_SCENARIO ' + json.dumps(evidence, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
