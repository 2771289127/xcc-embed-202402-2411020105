"""All test inputs below are software fixtures, never hardware measurements."""
import datetime as dt
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from protocol import Framer, packet, parse
from server import SerialWorker, State, handler_for
from simulator import DeviceModel


class FakeSerial:
    def __init__(self, model=None, transform=None):
        self.model = model or DeviceModel()
        self.data = bytearray()
        self.writes = []
        self.transform = transform or (lambda x: x)
        self.closed = False

    def write(self, value):
        self.writes.append(value)
        self.data.extend(self.transform(self.model.push(value)))
        return len(value)

    def read(self, size):
        if not self.data:
            time.sleep(.001)
        # Fragment every response, including CRLF and TIME.
        value = bytes(self.data[:3])
        del self.data[:3]
        return value

    def close(self):
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def test_framing_fragmentation_noise_oversize(self):
        f = Framer()
        self.assertEqual(f.feed(b'ENV,20.'), [])
        self.assertEqual(f.feed(b'8,63.0\r\nERR,TIMEOUT\n'), ['ENV,20.8,63.0', 'ERR,TIMEOUT'])
        self.assertEqual(f.feed(b'x' * 300 + b'ENV,1.0,2.0\nACK,1,1\n'), ['ACK,1,1'])
        self.assertEqual(f.feed(b'\xff\x00\nTIME,INVALID\r\n'), ['TIME,INVALID'])

    def test_parse_all_messages_and_reject_bad_values(self):
        self.assertEqual(parse('ENV,20.8,63.0'), ('ENV', 20.8, 63.0))
        for line in ('ERR,CHECKSUM', 'ACK,255,6', 'ACK,0,0', 'TIME,INVALID',
                     'TIME,OK,2026-12-02T12:34:56,3'):
            self.assertTrue(parse(line))
        for line in ('ENV,nan,60.0', 'ENV,20.8,101.0', 'ENV,20.8,63', 'ENV,999.0,1.0',
                     'ACK,256,0', 'ACK,2,7', 'TIME,OK,2026-02-30T12:00:00,1',
                     'TIME,OK,2026-12-02T12:00:00,0', 'ERR,UNKNOWN', 'ENV,1.0,2.0,3'):
            with self.subTest(line=line), self.assertRaises(ValueError):
                parse(line)

    def test_packet_uses_binary_fields_and_monday_one(self):
        self.assertEqual(packet(dt.datetime(2026, 12, 2, 12, 34, 56)), bytes([26, 12, 2, 3, 12, 34, 56]))
        with self.assertRaises(ValueError):
            packet(dt.datetime(2100, 1, 1))


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.s = State(clock=lambda: self.now)
        self.s.connection(True)

    def test_error_preserves_valid_value_and_timestamp_and_stales(self):
        self.s.accept(('ENV', 20.8, 63.0))
        before = self.s.snapshot()['latest']
        self.now += 2
        self.s.accept(('ERR', 'CHECKSUM'))
        self.assertEqual(self.s.snapshot()['status'], 'sensor_error')
        self.assertEqual(self.s.snapshot()['latest'], before)
        self.now = 17
        self.assertFalse(self.s.snapshot()['stale'])
        self.now = 17.01
        self.assertEqual(self.s.snapshot()['status'], 'stale')
        self.assertEqual(self.s.snapshot()['error'], 'CHECKSUM')

    def test_disconnect_reconnect_needs_new_sample(self):
        self.s.accept(('ENV', 20.8, 63.0))
        self.s.connection(False, 'test unplug')
        self.assertEqual(self.s.snapshot()['status'], 'disconnected')
        self.assertEqual(self.s.enqueue_sync()[0], 503)
        self.s.connection(True)
        self.assertEqual(self.s.snapshot()['status'], 'waiting')
        self.s.accept(('ENV', 20.8, 63.0))
        self.assertEqual(self.s.snapshot()['status'], 'ok')
        self.s.accept(('ERR', 'WAITING'))
        self.assertEqual(self.s.snapshot()['status'], 'waiting')

    def test_history_bound_repeated_identical_samples_and_restart(self):
        for _ in range(181):
            self.s.accept(('ENV', 20.8, 63.0))
        self.assertEqual(len(self.s.snapshot()['history']), 180)
        self.assertEqual(State().snapshot()['history'], [])

    def test_queue_and_ack_alone_never_success(self):
        self.assertEqual(self.s.enqueue_sync()[0], 202)
        self.assertEqual(self.s.enqueue_sync()[0], 409)
        self.s.accept(('ACK', 7, 0))
        self.s.accept(('TIME', 'OK', '2026-12-02T12:00:00', 3))
        self.assertEqual(self.s.snapshot()['sync']['status'], 'queued')


class SyncTests(unittest.TestCase):
    def setup_worker(self, serial):
        state = State('simulation')
        state.connection(True)
        worker = SerialWorker(state, lambda: serial)
        worker.serial = serial
        return state, worker

    def test_offsets_zero_through_six_and_counter_wrap(self):
        for offset in range(7):
            with self.subTest(offset=offset):
                device = DeviceModel()
                device.count = 253
                device.push(b'\xff' * offset)
                serial = FakeSerial(device)
                state, worker = self.setup_worker(serial)
                worker.synchronize()
                self.assertEqual(state.snapshot()['sync']['status'], 'success')
                self.assertEqual(len(device.pending), 0)
                self.assertEqual(serial.writes[:-1], [b'\xff'] * (7 - offset))
                self.assertEqual(len(serial.writes[-1]), 7)
                self.assertIsNotNone(device.value)

    def test_invalid_complete_date_preserves_model_clock(self):
        device = DeviceModel()
        device.push(packet(dt.datetime(2026, 12, 2, 12, 34, 56)))
        before = device.value
        output = device.push(bytes((26, 2, 30, 1, 12, 0, 0)))
        self.assertTrue(output.endswith(b'TIME,INVALID\r\n'))
        self.assertEqual(device.value, before)

    def test_missing_time_is_failure_after_all_acks(self):
        def remove_ok(value):
            return value.split(b'TIME,OK')[0] if b'TIME,OK' in value else value
        state, worker = self.setup_worker(FakeSerial(transform=remove_ok))
        original_wait = worker.wait_for
        worker.wait_for = lambda predicate, timeout=2: original_wait(predicate, .08)
        worker.synchronize()
        self.assertEqual(state.snapshot()['sync']['status'], 'failed')

    def test_mismatched_time_and_missing_ack_are_failures(self):
        for transform in (lambda b: b.replace(b'TIME,OK,20', b'TIME,OK,21'),
                          lambda b: b.replace(b'ACK,1,1\r\n', b'')):
            with self.subTest(transform=transform):
                state, worker = self.setup_worker(FakeSerial(transform=transform))
                original_wait = worker.wait_for
                worker.wait_for = lambda predicate, timeout=2: original_wait(predicate, .08)
                worker.synchronize()
                self.assertEqual(state.snapshot()['sync']['status'], 'failed')

    def test_reconnect_worker_closes_old_serial(self):
        first = FakeSerial()
        second = FakeSerial()
        second.data.extend(b'ENV,20.8,63.0\r\n')
        first.read = lambda _: (_ for _ in ()).throw(OSError('controlled unplug'))
        state = State('simulation')
        connections = iter((first, second))
        worker = SerialWorker(state, lambda: next(connections))
        worker.start()
        deadline = time.monotonic() + 3
        try:
            while state.snapshot()['status'] != 'ok' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(state.snapshot()['status'], 'ok')
            self.assertTrue(first.closed)
        finally:
            worker.stop.set()
            worker.join(1)
        self.assertTrue(second.closed)


class HttpTests(unittest.TestCase):
    def test_http_cache_assets_queue_and_unavailable(self):
        state = State('simulation')
        state.connection(True)
        state.accept(('ENV', 20.8, 63.0))
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(state))
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            for path in ('/', '/style.css', '/app.js'):
                with urllib.request.urlopen(base + path) as r:
                    self.assertEqual(r.status, 200)
                    self.assertGreater(len(r.read()), 100)
            for _ in range(3):
                with urllib.request.urlopen(base + '/api/data') as r:
                    self.assertEqual(len(json.load(r)['history']), 1)
            with urllib.request.urlopen(urllib.request.Request(base + '/api/sync', method='POST')) as r:
                self.assertEqual(r.status, 202)
                self.assertEqual(json.load(r)['status'], 'queued')
            with self.assertRaises(urllib.error.HTTPError) as conflict:
                urllib.request.urlopen(urllib.request.Request(base + '/api/sync', method='POST'))
            self.assertEqual(conflict.exception.code, 409)
            state.connection(False)
            with self.assertRaises(urllib.error.HTTPError) as unavailable:
                urllib.request.urlopen(urllib.request.Request(base + '/api/sync', method='POST'))
            self.assertEqual(unavailable.exception.code, 503)
        finally:
            server.shutdown()
            server.server_close()
            t.join()


if __name__ == '__main__':
    unittest.main(verbosity=2)
