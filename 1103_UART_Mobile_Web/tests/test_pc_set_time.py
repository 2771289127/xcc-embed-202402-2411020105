import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pc_set_time import check_acks, exchange, make_packet


class FakePort:
    def __init__(self):
        self.next_ack = 1
        self.frames = []

    def write(self, frame):
        self.frames.append(frame)
        return len(frame)

    def read(self, n):
        output = bytes((self.next_ack + i) & 0xff for i in range(n))
        self.next_ack = (self.next_ack + n) & 0xff
        return output


class SerialToolTest(unittest.TestCase):
    def test_example_and_weekday_override(self):
        value = datetime(2026, 11, 28, 9, 41, 33)
        self.assertEqual(make_packet(value), bytes.fromhex("1A 0B 1C 06 09 29 21"))
        self.assertEqual(make_packet(value, 1)[3], 1)
        with self.assertRaises(ValueError):
            make_packet(value, 0)
        with self.assertRaises(ValueError):
            make_packet(datetime(2100, 1, 1))

    def test_280_acks_and_sequence_error(self):
        port = FakePort()
        first, last, acks = exchange(port, 40, 0, datetime(2026, 11, 28, 9, 41, 33), expected=1)
        self.assertEqual(len(port.frames), 40)
        self.assertEqual(first, last)
        self.assertEqual(len(acks), 280)
        self.assertEqual(acks[254:257], b"\xff\x00\x01")
        self.assertEqual(acks[-1], 0x18)
        with self.assertRaises(ValueError):
            check_acks(bytes.fromhex("FE FF 01"))


if __name__ == "__main__":
    unittest.main()
