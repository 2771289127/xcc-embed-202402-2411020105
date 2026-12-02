"""One serial owner, in-memory cache, HTTP readers. No hardware data fabrication."""
import argparse
from collections import deque
import datetime as dt
import json
import logging
from pathlib import Path
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from protocol import Framer, packet, parse

LOG = logging.getLogger('gateway')
WEB = Path(__file__).with_name('web')


class State:
    def __init__(self, source='hardware', clock=time.monotonic):
        self.lock = threading.RLock()
        self.clock = clock
        self.source = source
        self.connected = False
        self.fresh_session = False
        self.latest = None
        self.received_mono = None
        self.error = None
        self.history = deque(maxlen=180)
        self.sync = {'status': 'idle', 'message': '尚未校时'}
        self.invalid_lines = 0
        self.commands = queue.Queue(maxsize=1)

    def connection(self, connected, error=None):
        with self.lock:
            self.connected = connected
            self.fresh_session = False
            self.error = error
            if not connected and self.sync['status'] in ('queued', 'probing', 'sending'):
                self.sync = {'status': 'failed', 'message': '设备断开，校时未确认'}

    def accept(self, event):
        with self.lock:
            kind = event[0]
            if kind == 'ENV':
                self.latest = {'temperature': event[1], 'humidity': event[2],
                               'received_at': dt.datetime.now().astimezone().isoformat(timespec='seconds')}
                self.received_mono = self.clock()
                self.history.append(dict(self.latest))
                self.error = None
                self.fresh_session = True
            elif kind == 'ERR':
                self.error = event[1]
                if event[1] in ('WAITING', 'UART_RX'):
                    self.fresh_session = False
                    if event[1] == 'WAITING':
                        self.sync = {'status': 'idle', 'message': '检测到设备启动，请重新校时'}

    def snapshot(self):
        with self.lock:
            age = None if self.received_mono is None else max(0, self.clock() - self.received_mono)
            stale = age is None or age > 7
            if not self.connected:
                status = 'disconnected'
            elif not self.fresh_session:
                status = 'waiting'
            elif stale:
                status = 'stale'
            elif self.error:
                status = 'sensor_error'
            else:
                status = 'ok'
            return {'source': self.source, 'connected': self.connected, 'status': status,
                    'error': self.error, 'stale': stale, 'age_seconds': age,
                    'latest': self.latest, 'history': list(self.history),
                    'sync': dict(self.sync), 'invalid_lines': self.invalid_lines}

    def enqueue_sync(self):
        with self.lock:
            if not self.connected:
                return 503, {'error': '串口未连接'}
            if self.sync['status'] in ('queued', 'probing', 'sending'):
                return 409, {'error': '已有校时任务正在执行'}
            self.sync = {'status': 'queued', 'message': '已排队，等待设备 TIME 确认'}
            self.commands.put_nowait(True)
            return 202, dict(self.sync)

    def set_sync(self, status, message, **extra):
        with self.lock:
            self.sync = {'status': status, 'message': message, **extra}


class SerialWorker(threading.Thread):
    def __init__(self, state, factory, stop=None):
        super().__init__(daemon=True)
        self.state, self.factory = state, factory
        self.stop = stop or threading.Event()
        self.serial = None
        self.framer = Framer()
        self.events = deque()

    def read(self):
        if self.events:
            return self.events.popleft()
        data = self.serial.read(256)
        for line in self.framer.feed(data):
            try:
                event = parse(line)
            except ValueError:
                with self.state.lock:
                    self.state.invalid_lines += 1
                LOG.warning('Rejected RX: %r', line[:256])
                continue
            LOG.info('RX %s', line)
            self.state.accept(event)
            self.events.append(event)
        return self.events.popleft() if self.events else None

    def wait_for(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while not self.stop.is_set() and time.monotonic() < deadline:
            event = self.read()
            if event and event[0] == 'ERR' and event[1] in ('WAITING', 'UART_RX'):
                raise RuntimeError('设备重启或 UART 丢字节，请重试校时')
            if event and predicate(event):
                return event
        raise TimeoutError('等待 ACK/TIME 超时，未确认校时成功')

    def drain(self):
        # Only the serial owner drains old responses, with a bounded deadline.
        self.events.clear()
        self.framer = Framer()
        deadline = time.monotonic() + .25
        while time.monotonic() < deadline:
            self.read()
        self.events.clear()

    def synchronize(self):
        try:
            self.state.set_sync('probing', '正在用 0xFF 恢复七字节边界')
            previous = self.align()
            value = dt.datetime.now().replace(microsecond=0)
            raw = packet(value)
            expected = value.isoformat(timespec='seconds')
            self.state.set_sync('sending', '已发送电脑本地时间，等待 TIME 确认', requested=expected)
            LOG.info('TX date %s bytes=%s', expected, raw.hex(' '))
            if self.serial.write(raw) != 7:
                raise OSError('串口短写')
            for i in range(7):
                ack = self.wait_for(lambda e: e[0] == 'ACK')
                if ack[1:] != ((previous + 1) % 256, (i + 1) % 7):
                    raise RuntimeError('ACK 计数或组包位置错误')
                previous = ack[1]
            result = self.wait_for(lambda e: e[0] == 'TIME')
            if result != ('TIME', 'OK', expected, value.isoweekday()):
                raise RuntimeError('TIME 拒绝或回报与请求不匹配')
            self.state.set_sync('success', '设备 TIME 确认：校时成功', requested=expected,
                                confirmed_at=dt.datetime.now().astimezone().isoformat(timespec='seconds'))
        except (TimeoutError, RuntimeError, ValueError) as exc:
            LOG.warning('Sync failed: %s', exc)
            self.state.set_sync('failed', str(exc))

    def align(self):
        self.drain()
        previous = None
        position = None
        for _ in range(7):
            if self.serial.write(b'\xff') != 1:
                raise OSError('串口短写')
            ack = self.wait_for(lambda e: e[0] == 'ACK')
            if previous is not None and (ack[1] != (previous + 1) % 256 or
                                          ack[2] != (position + 1) % 7):
                raise RuntimeError('探测 ACK 计数或组包位置不连续')
            previous, position = ack[1:]
            if position == 0:
                self.wait_for(lambda e: e[:2] == ('TIME', 'INVALID'))
                return previous
        raise RuntimeError('探测未恢复边界')

    def run(self):
        while not self.stop.is_set():
            try:
                self.serial = self.factory()
                self.framer = Framer()
                self.events.clear()
                self.state.connection(True)
                LOG.info('Serial connected (%s)', self.state.source)
                while not self.stop.is_set():
                    try:
                        self.state.commands.get_nowait()
                    except queue.Empty:
                        self.read()
                    else:
                        if self.state.snapshot()['sync']['status'] == 'queued':
                            self.synchronize()
            except (OSError, RuntimeError) as exc:
                LOG.warning('Serial disconnected: %s', exc)
                self.state.connection(False, str(exc))
            finally:
                if self.serial is not None:
                    self.serial.close()
                    self.serial = None
            self.stop.wait(2)
        self.state.connection(False, '服务已停止')


def handler_for(state):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body, content_type='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/api/data':
                self.reply(200, state.snapshot())
                return
            files = {'/': ('index.html', 'text/html; charset=utf-8'),
                     '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                     '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if path not in files:
                self.reply(404, {'error': 'Not found'})
                return
            name, mime = files[path]
            self.reply(200, (WEB / name).read_bytes(), mime)

        def do_POST(self):
            if self.path != '/api/sync':
                self.reply(404, {'error': 'Not found'})
                return
            origin = self.headers.get('Origin')
            if origin and urlsplit(origin).netloc != self.headers.get('Host'):
                self.reply(403, {'error': 'Origin mismatch'})
                return
            self.reply(*state.enqueue_sync())

        def log_message(self, fmt, *args):
            LOG.debug('HTTP ' + fmt, *args)
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', help='串口，例如 COM7；绝不自动猜选端口')
    parser.add_argument('--list', action='store_true', help='列出串口及描述后退出')
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--http-port', type=int, default=8765)
    parser.add_argument('--demo', action='store_true', help='确定性软件模拟，不能作实板证据')
    parser.add_argument('--log', default='gateway.log')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        handlers=[logging.StreamHandler(), logging.FileHandler(args.log, encoding='utf-8')])
    if args.demo and (args.port or args.list):
        parser.error('--demo 不能与真实串口参数混用')
    if args.demo:
        from simulator import DemoSerial
        factory = DemoSerial
    else:
        try:
            import serial
            import serial.tools.list_ports
        except ImportError:
            parser.error('需要 pyserial：python -m pip install -r gateway/requirements.txt')
        if args.list:
            for port in serial.tools.list_ports.comports():
                print(f'{port.device}\t{port.description}\t{port.hwid}')
            return
        if not args.port:
            parser.error('请指定 --port COMx，或显式使用 --demo')
        factory = lambda: serial.Serial(args.port, 115200, timeout=.1, write_timeout=1,
                                         rtscts=False, dsrdtr=False, xonxoff=False)
    state = State('simulation' if args.demo else 'hardware')
    server = ThreadingHTTPServer((args.host, args.http_port), handler_for(state))
    server.daemon_threads = True
    worker = SerialWorker(state, factory)
    worker.start()
    LOG.info('HTTP http://127.0.0.1:%s | source=%s | serial=%s', args.http_port, state.source, args.port)
    try:
        server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop.set()
        server.server_close()
        worker.join(timeout=4)


if __name__ == '__main__':
    main()
