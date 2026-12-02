"""Capture local service with Edge/CDP using only Python's standard library."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time
import urllib.request


class CDP:
    def __init__(self, url):
        from urllib.parse import urlsplit
        target = urlsplit(url)
        self.sock = socket.create_connection((target.hostname, target.port), timeout=8)
        nonce = base64.b64encode(os.urandom(16)).decode()
        request = (f'GET {target.path} HTTP/1.1\r\nHost: {target.netloc}\r\n'
                   f'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                   f'Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n\r\n')
        self.sock.sendall(request.encode())
        response = bytearray()
        while not response.endswith(b'\r\n\r\n'):
            response.extend(self.sock.recv(1))
        if not response.startswith(b'HTTP/1.1 101 '):
            raise RuntimeError(bytes(response))
        self.number = 0
        self.events = []

    def exact(self, size):
        result = bytearray()
        while len(result) < size:
            part = self.sock.recv(size - len(result))
            if not part:
                raise EOFError('CDP closed')
            result.extend(part)
        return bytes(result)

    def call(self, method, params=None):
        self.number += 1
        body = json.dumps({'id': self.number, 'method': method, 'params': params or {}}).encode()
        mask = os.urandom(4)
        length = len(body)
        head = bytes([0x81, 0x80 | length]) if length < 126 else bytes([0x81, 0xfe]) + struct.pack('!H', length)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(body)))
        while True:
            first, second = self.exact(2)
            length = second & 127
            if length == 126:
                length = struct.unpack('!H', self.exact(2))[0]
            elif length == 127:
                length = struct.unpack('!Q', self.exact(8))[0]
            message = json.loads(self.exact(length))
            if message.get('id') == self.number:
                if 'error' in message:
                    raise RuntimeError(message['error'])
                return message.get('result', {})
            self.events.append(message)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', default='http://127.0.0.1:8765')
    p.add_argument('--prefix', default='evidence/hardware_browser')
    args = p.parse_args()
    root = Path(__file__).resolve().parents[1]
    edge = Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')
    process = subprocess.Popen([str(edge), '--headless=new', '--disable-gpu', '--no-first-run',
                                '--remote-debugging-port=9223',
                                '--user-data-dir=' + str(root / 'runtime' / 'edge-cdp-profile'), 'about:blank'],
                               creationflags=subprocess.CREATE_NO_WINDOW,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = None
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                targets = json.load(urllib.request.urlopen('http://127.0.0.1:9223/json', timeout=1))
                target = next(t for t in targets if t['type'] == 'page')
                break
            except (OSError, StopIteration):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.2)
        client = CDP(target['webSocketDebuggerUrl'])
        client.call('Page.enable')
        client.call('Runtime.enable')
        records = []
        for label, width, height, mobile in [('desktop', 1440, 1100, False), ('mobile', 430, 932, True)]:
            client.call('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height,
                        'deviceScaleFactor': 1, 'mobile': mobile})
            client.call('Page.navigate', {'url': args.url})
            time.sleep(3)
            expression = "JSON.stringify({width:innerWidth,scrollWidth:document.documentElement.scrollWidth,status:document.getElementById('status')?.textContent||document.body.innerText,temperature:document.getElementById('temperature')?.textContent||null,sync:document.getElementById('sync-result')?.textContent||null,source:document.getElementById('simulation')?(document.getElementById('simulation').hidden?'hardware':'simulation'):'service_unavailable',overflow:[...document.querySelectorAll('main *')].filter(e=>e.getBoundingClientRect().right>innerWidth+1).map(e=>({tag:e.tagName,id:e.id,class:e.className.baseVal||e.className,right:e.getBoundingClientRect().right}))})"
            result = client.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True})
            metrics = json.loads(result['result']['value'])
            metrics['viewport'] = label
            layout = client.call('Page.getLayoutMetrics')['cssContentSize']
            screenshot = client.call('Page.captureScreenshot', {'format': 'png', 'captureBeyondViewport': True,
                'clip': {'x': 0, 'y': 0, 'width': width, 'height': layout['height'], 'scale': 1}})
            Path(args.prefix + '_' + label + '.png').write_bytes(base64.b64decode(screenshot['data']))
            records.append(metrics)
        exceptions = [e for e in client.events if e.get('method') == 'Runtime.exceptionThrown']
        Path(args.prefix + '.json').write_text(json.dumps({'views': records, 'js_exceptions': exceptions},
                                                       ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(records, ensure_ascii=False, indent=2))
        if exceptions or any(v['scrollWidth'] > v['width'] for v in records):
            raise SystemExit('Browser check failed: JS errors or horizontal overflow')
    finally:
        if client:
            try:
                client.call('Browser.close')
            except (OSError, EOFError):
                pass
            client.sock.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()


if __name__ == '__main__':
    main()
