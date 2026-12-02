"""Fixed, reproducible software-only input. Does not open any COM port."""
import datetime as dt
import time


class DeviceModel:
    def __init__(self):
        self.pending = bytearray()
        self.count = 0
        self.value = None

    def push(self, raw):
        output = bytearray()
        for byte in raw:
            self.pending.append(byte)
            self.count = (self.count + 1) % 256
            output.extend(f'ACK,{self.count},{len(self.pending) % 7}\r\n'.encode())
            if len(self.pending) == 7:
                y, m, d, w, h, minute, sec = self.pending
                self.pending.clear()
                try:
                    if y > 99 or not 1 <= w <= 7:
                        raise ValueError()
                    value = dt.datetime(2000 + y, m, d, h, minute, sec)
                except ValueError:
                    output.extend(b'TIME,INVALID\r\n')
                else:
                    self.value = value
                    output.extend(f'TIME,OK,{value.isoformat()},{w}\r\n'.encode())
        return bytes(output)


class DemoSerial:
    def __init__(self):
        self.model = DeviceModel()
        self.output = bytearray(b'ERR,WAITING\r\n')
        self.next_sample = time.monotonic() + 2.1
        self.index = 0

    def write(self, raw):
        self.output.extend(self.model.push(raw))
        return len(raw)

    def read(self, size):
        if time.monotonic() >= self.next_sample:
            trace = (b'ENV,20.8,63.0\r\n', b'ENV,20.9,63.1\r\n',
                     b'ENV,21.0,63.2\r\n', b'ERR,CHECKSUM\r\n',
                     b'ERR,TIMEOUT\r\n', b'ENV,20.8,63.0\r\n')
            self.output.extend(trace[self.index % len(trace)])
            self.index += 1
            self.next_sample = time.monotonic() + 2.1
        if not self.output:
            time.sleep(.02)
        result = bytes(self.output[:size])
        del self.output[:size]
        return result

    def close(self):
        pass
