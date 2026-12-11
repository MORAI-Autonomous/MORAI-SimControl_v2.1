from __future__ import annotations

"""UDP receiver for any message template that has a .tmpl file: one datagram = one message."""

import socket
import threading
from typing import Any, Callable, Dict, Optional

from receivers.template_parser import TemplateParser

RECV_BUF = 65535


class MessageReceiver(threading.Thread):
    def __init__(self, port: int, tmpl_path: str,
                 on_message: Callable[[Optional[Dict[str, Any]], int], None], ip: str = "0.0.0.0") -> None:
        super().__init__(daemon=True)
        self.parser = TemplateParser(tmpl_path)
        self.on_message = on_message
        self._stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.sock.bind((ip, port))
        self.sock.settimeout(0.5)

    def stop(self) -> None:
        # Close now so the port can be bound again right away (recvfrom then raises and the loop ends).
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    data, _ = self.sock.recvfrom(RECV_BUF)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    parsed = self.parser.parse(data)
                except Exception:
                    parsed = None
                self.on_message(parsed, len(data))
        finally:
            self.sock.close()
