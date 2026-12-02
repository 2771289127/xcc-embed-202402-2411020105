"""1103_UART_Mobile_Web ASCII uplink; binary seven-byte downlink."""
import datetime as dt
import re


class Framer:
    """Bounded framing, including fragmented reads and oversized/binary noise."""
    def __init__(self):
        self.buffer = bytearray()
        self.discard = False

    def feed(self, data):
        lines = []
        for byte in data:
            if byte == 10:
                if not self.discard:
                    try:
                        lines.append(self.buffer.rstrip(b'\r').decode('ascii'))
                    except UnicodeDecodeError:
                        pass
                self.buffer.clear()
                self.discard = False
            elif not self.discard:
                self.buffer.append(byte)
                if len(self.buffer) > 256:
                    self.buffer.clear()
                    self.discard = True
        return lines


def parse(line):
    p = line.split(',')
    if len(p) == 3 and p[0] == 'ENV':
        if not all(re.fullmatch(r'-?\d{1,3}\.\d', x) for x in p[1:]):
            raise ValueError('ENV number format')
        t, h = map(float, p[1:])
        if not -40 <= t <= 80 or not 0 <= h <= 100:
            raise ValueError('ENV range')
        return ('ENV', t, h)
    if len(p) == 2 and p[0] == 'ERR' and p[1] in {
        'WAITING', 'TIMEOUT', 'PULSE', 'CHECKSUM', 'DATA', 'TIMER', 'UART_RX'
    }:
        return tuple(p)
    if len(p) == 3 and p[0] == 'ACK' and all(x.isascii() and x.isdecimal() for x in p[1:]):
        count, position = map(int, p[1:])
        if 0 <= count <= 255 and 0 <= position < 7:
            return ('ACK', count, position)
    if p == ['TIME', 'INVALID']:
        return tuple(p)
    if len(p) == 4 and p[:2] == ['TIME', 'OK']:
        if not re.fullmatch(r'20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d', p[2]):
            raise ValueError('TIME format')
        dt.datetime.fromisoformat(p[2])
        if p[3] in tuple('1234567'):
            return ('TIME', 'OK', p[2], int(p[3]))
    raise ValueError('unknown or malformed line')


def packet(value):
    if not 2000 <= value.year <= 2099:
        raise ValueError('supported years: 2000..2099')
    return bytes((value.year - 2000, value.month, value.day, value.isoweekday(),
                  value.hour, value.minute, value.second))
