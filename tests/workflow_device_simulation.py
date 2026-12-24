"""仅监听本机回环的 Modbus 测试端，记录真实 TCP 连接、收发与故障顺序。"""

from __future__ import annotations

import socketserver
import struct
import threading
import time
from contextlib import contextmanager


class ModbusSimulation(socketserver.ThreadingTCPServer):
    """可控制丢失回执、错误回显和响应时间的单个 PLC。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, host="127.0.0.1", port=0):
        super().__init__((host, port), _ModbusHandler)
        self.opens = self.closes = 0
        self.calls = []
        self.received_ns = []
        self.faults = {}
        self.registers = {}
        self.delay = 0.0
        self.lock = threading.Condition()
        self.host, self.port = self.server_address

    def wait_for(self, check, timeout=3):
        """按服务端实际接收情况确认连接生命周期。"""
        with self.lock:
            return self.lock.wait_for(check, timeout=timeout)


class _ModbusHandler(socketserver.StreamRequestHandler):
    """只执行测试所需的读写动作。"""

    def handle(self):
        server = self.server
        with server.lock:
            server.opens += 1
            connection = server.opens
            server.lock.notify_all()
        try:
            while head := self.rfile.read(7):
                if len(head) != 7:
                    return
                tx, protocol, size, unit = struct.unpack(">HHHB", head)
                data = self.rfile.read(size - 1)
                code, addr, value = struct.unpack(">BHH", data[:5])
                with server.lock:
                    server.received_ns.append(time.monotonic_ns())
                    server.calls.append((connection, tx, unit, code, addr, value))
                    fault = server.faults.get(len(server.calls))
                    server.lock.notify_all()
                if server.delay:
                    time.sleep(server.delay)
                if fault == "reject":
                    result = bytes((code | 128, 2))
                elif code in (5, 6, 16):
                    values = struct.unpack(f">{value}H", data[6:]) if code == 16 else [value]
                    for i, item in enumerate(values):
                        server.registers[unit, addr + i] = item
                    result = data[:5]
                elif code in (3, 4):
                    values = [server.registers.get((unit, i), i) for i in range(addr, addr + value)]
                    result = struct.pack(f">BB{value}H", code, value * 2, *values)
                else:
                    n = (value + 7) // 8
                    result = bytes((code, n)) + bytes(n)
                if fault == "drop":
                    return
                if fault == "mismatch":
                    result = result[:-1] + bytes([result[-1] ^ 1])
                header = struct.pack(">HHHB", tx + int(fault == "late"), protocol, len(result) + 1, unit)
                self.wfile.write(header + result)
        except OSError:
            return
        finally:
            with server.lock:
                server.closes += 1
                server.lock.notify_all()


@contextmanager
def simulated_plc(*args, **kwargs):
    """保证每个测试单独启动和回收模拟端。"""
    with ModbusSimulation(*args, **kwargs) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
