"""Controlled real-board tests. Close gateway and serial assistant first."""
import argparse
import logging
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gateway'))
from server import SerialWorker, State


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', required=True)
    p.add_argument('--test', required=True, choices=['invalid', 'offset'])
    p.add_argument('--offset', type=int, choices=range(1, 7), default=1)
    args = p.parse_args()
    import serial
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    with serial.Serial(args.port, 115200, timeout=.1, write_timeout=1) as uart:
        state = State()
        state.connection(True)
        worker = SerialWorker(state, lambda: uart)
        worker.serial = uart
        previous = worker.align()
        if args.test == 'invalid':
            raw = bytes([26, 2, 30, 1, 12, 0, 0])
            logging.info('TX invalid date 2026-02-30: %s', raw.hex(' '))
            uart.write(raw)
            for i in range(7):
                ack = worker.wait_for(lambda e: e[0] == 'ACK')
                if ack[1:] != ((previous + i + 1) % 256, (i + 1) % 7):
                    raise RuntimeError('ACK mismatch')
            worker.wait_for(lambda e: e[:2] == ('TIME', 'INVALID'))
            print('Received TIME,INVALID. Inspect LCD: original clock must continue; record evidence.')
        else:
            uart.write(b'\xff' * args.offset)
            logging.info('Injected exactly %d bytes of FF (safe invalid prefix)', args.offset)
            worker.synchronize()
            print(state.snapshot()['sync'])
            if state.snapshot()['sync']['status'] != 'success':
                return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
