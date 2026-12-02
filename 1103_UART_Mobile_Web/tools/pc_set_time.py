"""Send binary clock packets and verify the board's cumulative acknowledgments."""
import argparse
from datetime import datetime
import math
import time


def make_packet(value, weekday=None):
    if not 2000 <= value.year <= 2099:
        raise ValueError("year must be in 2000–2099")
    day = value.isoweekday() if weekday is None else weekday
    if not 1 <= day <= 7:
        raise ValueError("weekday must be in 1–7 (Monday–Sunday)")
    return bytes((value.year - 2000, value.month, value.day, day,
                  value.hour, value.minute, value.second))


def check_acks(data, expected=None):
    for offset, actual in enumerate(data, 1):
        if expected is not None and actual != expected:
            raise ValueError(f"ACK #{offset}: expected {expected:02X}, received {actual:02X}")
        expected = (actual + 1) & 0xff
    return expected


def exchange(port, count, interval, fixed=None, weekday=None, expected=None):
    received = bytearray()
    first_packet = last_packet = b""
    for i in range(count):
        start = time.monotonic()
        packet = make_packet(fixed if fixed is not None else datetime.now(), weekday)
        if i == 0:
            first_packet = packet
        last_packet = packet
        if port.write(packet) != len(packet):
            raise OSError(f"frame {i + 1}: incomplete serial write")
        response = port.read(len(packet))
        if len(response) != len(packet):
            raise OSError(f"frame {i + 1}: expected 7 ACK bytes; got {len(response)} ({response.hex(' ').upper()})")
        try:
            expected = check_acks(response, expected)
        except ValueError as exc:
            raise ValueError(f"frame {i + 1}: {exc}") from exc
        received.extend(response)
        wait = interval - (time.monotonic() - start)
        if i + 1 < count and wait > 0:
            time.sleep(wait)
    return first_packet, last_packet, bytes(received)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", help="serial port, e.g. COM7")
    parser.add_argument("--list", action="store_true", help="list serial ports and exit")
    parser.add_argument("--time", type=datetime.fromisoformat, metavar="'YYYY-MM-DD HH:MM:SS'",
                        help="fixed date/time (default: computer's local time)")
    parser.add_argument("--weekday", type=int, choices=range(1, 8), help="override weekday (1=Monday)")
    parser.add_argument("--repeat", type=int, default=1, help="number of complete frames")
    parser.add_argument("--interval", type=float, default=0.2, help="seconds between frame starts")
    parser.add_argument("--first-ack", type=lambda v: int(v, 16), metavar="HEX",
                        help="expected first ACK (01 after reset); optional for an already running board")
    args = parser.parse_args(argv)
    if not args.list and not args.port:
        parser.error("give a serial port or use --list")
    if (args.repeat < 1 or not math.isfinite(args.interval) or args.interval < 0 or
            (args.first_ack is not None and not 0 <= args.first_ack <= 255)):
        parser.error("require --repeat >= 1, --interval >= 0, and --first-ack 00..FF")
    if args.time is not None and args.time.tzinfo is not None:
        parser.error("--time expects the local wall-clock value, without a UTC offset")
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        parser.exit(2, "pyserial is required. Run: uv run --with pyserial python tools/pc_set_time.py --list\n")
    if args.list:
        for item in list_ports.comports():
            print(f"{item.device}: {item.description}")
        return 0
    try:
        with serial.Serial(args.port, 115200, bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                           stopbits=serial.STOPBITS_ONE, timeout=1.0, write_timeout=1.0,
                           xonxoff=False, rtscts=False, dsrdtr=False) as port:
            port.reset_input_buffer()
            first, last, acks = exchange(port, args.repeat, args.interval, args.time,
                                         args.weekday, args.first_ack)
            time.sleep(0.05)
            if port.in_waiting:
                raise OSError(f"unexpected trailing RX bytes: {port.read(port.in_waiting).hex(' ').upper()}")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Serial test failed: {exc}\n")
    print(f"First TX: {first.hex(' ').upper()}")
    if args.repeat > 1:
        print(f"Last  TX: {last.hex(' ').upper()}")
    print(f"RX {len(acks)} ACK bytes: {acks.hex(' ').upper()}")
    print(f"Counter continuous; wraps: {sum(a == 0xff and b == 0 for a, b in zip(acks, acks[1:]))}.")
    print("ACK confirms byte processing only; verify the applied date/time on the board.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
