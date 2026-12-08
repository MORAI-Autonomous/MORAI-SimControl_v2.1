"""Thin Automation API client for the tests: TCP frames, datamodel.Reply, schema from the simulator.

Message classes come from GetApiSchema (a FileDescriptorSet), so no generated code is needed and the
tests always match the build they talk to. Only Proto opcodes (domain 0x01 and up) are callable.

    with ApiClient("127.0.0.1", 20000) as client:
        client.load_schema()
        client.call("GetTimeMode")

The frame layout and the Reply message are described in Docs/AutomationApi.md, 2.1 and 2.2.
"""

from __future__ import annotations

import contextlib
import socket
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from google.protobuf import descriptor_pb2, descriptor_pool, json_format, message_factory

MAGIC = 0x4D  # 'M'
MSG_CLASS_REQ = 0x01
MSG_CLASS_RESP = 0x02
MSG_CLASS_NOTI = 0x03
HEADER_FMT = "<BBIIIH"  # magic, msg_class, msg_type, payload_size, request_id, flag
HEADER_SIZE = struct.calcsize(HEADER_FMT)

OPCODE_GET_API_INFO = 0x01010001
OPCODE_GET_API_SCHEMA = 0x01010002

_MAX_PAYLOAD = 64 * 1024 * 1024

# Calls that load or rebuild the scene and may take minutes; every other call answers in seconds.
LONG_CALLS = {"OpenMap", "OpenSuite", "SelectScenario", "SetScenarioMode", "SaveSuite", "ControlScenario",
              "StartContinuousSession", "StopContinuousSession", "LoadContinuousScenarios"}

# Notifications the client keeps for wait_notification(): opcode -> (name, payload message). Others are skipped.
KEPT_NOTIFICATIONS = {
    0x010C8001: ("ContinuousHandleCompleted", "datamodel.ContinuousHandleCompleted"),
    0x010C8002: ("ContinuousSessionEnded", "datamodel.ContinuousSessionEnded"),
}
_MAX_KEPT_NOTIFICATIONS = 256


@dataclass
class CallRecord:
    """One call() as the reports show it."""
    op_name: str
    request: Dict[str, Any]
    ok: bool
    elapsed_ms: float
    response: Dict[str, Any] = field(default_factory=dict)
    reason_name: str = ""
    message: str = ""
    # Name of the step() the call was made in, "" outside any step.
    step: str = ""
    # Set by expect_error() when this refusal was the one the test asked for.
    expected_refusal: bool = False


class SimulatorNotAnswering(Exception):
    """No answer within the call's time limit, or the connection broke: the simulator is stopped (a
    debugger break, an ensure, a hang) or gone. The connection is not usable after this."""


class ApiError(Exception):
    """The simulator answered with a non-zero result code. reason_name drops the ERROR_REASON_ prefix
    (OUT_OF_RANGE, BUSY, ...), so tests compare against the short name."""

    def __init__(self, op_name: str, code: int, reason: int, reason_name: str, message: str):
        super().__init__(f"{op_name} failed: code={code} reason={reason_name}: {message}")
        self.op_name = op_name
        self.code = code
        self.reason = reason
        self.reason_name = reason_name
        self.message = message
        # The CallRecord of the refused call, filled in by ApiClient.call().
        self.record: Optional[CallRecord] = None


def _message_class(pool: descriptor_pool.DescriptorPool, full_name: str):
    descriptor = pool.FindMessageTypeByName(full_name)
    if hasattr(message_factory, "GetMessageClass"):
        return message_factory.GetMessageClass(descriptor)
    return message_factory.MessageFactory(pool).GetPrototype(descriptor)


def _bootstrap_reply_class():
    """datamodel.Reply built by hand, so the GetApiSchema answer itself can be read. Enums travel as
    varints, so int32 fields read them the same way."""
    F = descriptor_pb2.FieldDescriptorProto
    file_proto = descriptor_pb2.FileDescriptorProto(
        name="automation_tests_reply.proto", package="datamodel", syntax="proto3")
    message = file_proto.message_type.add(name="Reply")
    for name, number, field_type in (("code", 1, F.TYPE_INT32), ("reason", 2, F.TYPE_INT32),
                                     ("message", 3, F.TYPE_STRING), ("body", 4, F.TYPE_BYTES)):
        message.field.add(name=name, number=number, type=field_type, label=F.LABEL_OPTIONAL)
    pool = descriptor_pool.DescriptorPool()
    pool.Add(file_proto)
    return _message_class(pool, "datamodel.Reply")


_Reply = _bootstrap_reply_class()


class ApiClient:
    def __init__(self, host: str, port: int, timeout: float = 310.0, call_timeout: float = 30.0):
        """timeout: limit for the LONG_CALLS (map and suite loads); call_timeout: for every other call."""
        self.host = host
        self.port = port
        self.timeout = timeout
        self.call_timeout = call_timeout
        # Set once a call got no answer; later calls fail at once instead of waiting again.
        self.broken = ""
        self.sock: Optional[socket.socket] = None
        self.pool: Optional[descriptor_pool.DescriptorPool] = None
        self.simulator_version = ""
        self.protocol_version = 0
        # name -> {"opcode", "request_type", "response_type"}
        self.opcodes: Dict[str, Dict[str, Any]] = {}
        self._next_request_id = 1
        # Every call() in order; the test reports read slices of it.
        self.call_log: List[CallRecord] = []
        self.current_step = ""
        # Kept notifications not yet taken by wait_notification(), oldest first: (opcode, payload).
        self.notifications: List[tuple] = []

    # ---- connection ---------------------------------------------------------

    def connect(self) -> "ApiClient":
        self.sock = socket.create_connection((self.host, self.port), timeout=self.call_timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return self

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def __enter__(self) -> "ApiClient":
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- schema -------------------------------------------------------------

    def load_schema(self) -> None:
        """GetApiSchema -> message classes, GetApiInfo -> opcode names."""
        schema = descriptor_pb2.FileDescriptorSet.FromString(
            self.request(OPCODE_GET_API_SCHEMA, b"", "GetApiSchema"))
        pool = descriptor_pool.DescriptorPool()
        for file_proto in schema.file:  # imports come first
            pool.AddSerializedFile(file_proto.SerializeToString())
        self.pool = pool

        info = _message_class(pool, "datamodel.GetApiInfoResponse").FromString(
            self.request(OPCODE_GET_API_INFO, b"", "GetApiInfo"))
        self.simulator_version = info.simulator_version
        self.protocol_version = info.protocol_version
        self.opcodes = {op.name: {"opcode": op.opcode, "request_type": op.request_type,
                                  "response_type": op.response_type}
                        for op in info.opcodes if (op.opcode >> 24) != 0}

    def has(self, op_name: str) -> bool:
        return op_name in self.opcodes

    # ---- calls --------------------------------------------------------------

    @contextlib.contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Names the calls made inside it for the report: with client.step("10 스텝 진행"): ..."""
        previous, self.current_step = self.current_step, name
        try:
            yield
        finally:
            self.current_step = previous

    def call(self, op_name: str, **fields: Any) -> Dict[str, Any]:
        """Calls a Proto opcode by name with .proto field names; returns the response as a dict with the
        same names ({} for a void response). Raises ApiError on a non-zero result code.
        Note: MessageToDict writes 64-bit integers as strings and leaves proto3 defaults (0, "") out."""
        op = self.opcodes.get(op_name)
        if op is None:
            raise KeyError(f"{op_name} is not in GetApiInfo of this build")
        if self.broken:
            raise SimulatorNotAnswering(f"{op_name} not sent: {self.broken}")
        request = json_format.ParseDict(fields, _message_class(self.pool, op["request_type"])())
        limit = self.timeout if op_name in LONG_CALLS else self.call_timeout
        self.sock.settimeout(limit)
        start = time.perf_counter()
        try:
            body = self.request(op["opcode"], request.SerializeToString(), op_name)
        except (socket.timeout, ConnectionError, OSError) as e:
            no_answer = isinstance(e, socket.timeout)
            self.broken = (f"{op_name} got no answer in {limit:.0f} s" if no_answer
                           else f"connection lost during {op_name}: {e}")
            self.call_log.append(CallRecord(op_name, fields, False, (time.perf_counter() - start) * 1000,
                                            reason_name="NO_ANSWER" if no_answer else "CONNECTION_LOST",
                                            message="the simulator is stopped (debugger break, ensure, hang) "
                                                    "or gone; the run stops here",
                                            step=self.current_step))
            raise SimulatorNotAnswering(self.broken) from e
        except ApiError as e:
            e.record = CallRecord(op_name, fields, False, (time.perf_counter() - start) * 1000,
                                  reason_name=e.reason_name, message=e.message, step=self.current_step)
            self.call_log.append(e.record)
            raise
        result: Dict[str, Any] = {}
        if op["response_type"]:
            response = _message_class(self.pool, op["response_type"]).FromString(body)
            result = json_format.MessageToDict(response, preserving_proto_field_name=True)
        self.call_log.append(CallRecord(op_name, fields, True, (time.perf_counter() - start) * 1000, result,
                                        step=self.current_step))
        return result

    def request(self, opcode: int, payload: bytes, op_name: str) -> bytes:
        """Sends one request and returns Reply.body of its answer. Notifications and other answers on
        the connection are skipped."""
        request_id = self._next_request_id
        self._next_request_id += 1
        header = struct.pack(HEADER_FMT, MAGIC, MSG_CLASS_REQ, opcode, len(payload), request_id, 0)
        self.sock.sendall(header + payload)
        while True:
            msg_class, msg_type, resp_id, body = self._recv_frame()
            if msg_class == MSG_CLASS_RESP and msg_type == opcode and resp_id == request_id:
                break
            self._keep_notification(msg_class, msg_type, body)
        reply = _Reply.FromString(body)
        if reply.code != 0:
            raise ApiError(op_name, reply.code, reply.reason, self._reason_name(reply.reason), reply.message)
        return reply.body

    def request_legacy(self, opcode: int, payload: bytes) -> tuple:
        """Sends one legacy request (domain 0x00, hand-packed payload) and returns its answer as
        (result_code, detail_code, body). Legacy answers carry no Reply envelope: an 8-byte result
        (uint32 result_code, uint32 detail_code, the ErrorReason) and then the body."""
        request_id = self._next_request_id
        self._next_request_id += 1
        header = struct.pack(HEADER_FMT, MAGIC, MSG_CLASS_REQ, opcode, len(payload), request_id, 0)
        self.sock.sendall(header + payload)
        while True:
            msg_class, msg_type, resp_id, body = self._recv_frame()
            if msg_class == MSG_CLASS_RESP and msg_type == opcode and resp_id == request_id:
                break
            self._keep_notification(msg_class, msg_type, body)
        if len(body) < 8:
            raise ConnectionError(f"legacy answer shorter than its result ({len(body)} bytes)")
        result_code, detail_code = struct.unpack_from("<II", body)
        return result_code, detail_code, body[8:]

    # ---- notifications ------------------------------------------------------

    def clear_notifications(self) -> None:
        """Drops the kept notifications, so a wait sees only what comes after."""
        self.notifications.clear()

    def wait_notification(self, name: str, timeout: float = 30.0,
                          match: Optional[Any] = None) -> Optional[Dict[str, Any]]:
        """The first kept notification called name (KEPT_NOTIFICATIONS) for which match(dict) is true, as a
        dict with .proto field names; taken out of the kept list. Reads the connection for up to timeout
        seconds when none is kept yet. None when none came."""
        deadline = time.monotonic() + timeout
        while True:
            for index, (opcode, payload) in enumerate(self.notifications):
                kept_name, type_name = KEPT_NOTIFICATIONS[opcode]
                if kept_name != name:
                    continue
                message = _message_class(self.pool, type_name).FromString(payload)
                fields = json_format.MessageToDict(message, preserving_proto_field_name=True)
                if match is None or match(fields):
                    del self.notifications[index]
                    return fields
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.sock.settimeout(remaining)
            try:
                msg_class, msg_type, _resp_id, body = self._recv_frame()
            except socket.timeout:
                return None
            self._keep_notification(msg_class, msg_type, body)

    def _keep_notification(self, msg_class: int, msg_type: int, body: bytes) -> None:
        if msg_class != MSG_CLASS_NOTI or msg_type not in KEPT_NOTIFICATIONS:
            return
        self.notifications.append((msg_type, body))
        del self.notifications[:-_MAX_KEPT_NOTIFICATIONS]

    def reason_name(self, reason: int) -> str:
        """ErrorReason number -> short name (OUT_OF_RANGE, ...)."""
        return self._reason_name(reason)

    def _reason_name(self, reason: int) -> str:
        if self.pool is not None:
            try:
                value = self.pool.FindEnumTypeByName("datamodel.ErrorReason").values_by_number.get(reason)
                if value is not None:
                    return value.name.replace("ERROR_REASON_", "", 1)
            except KeyError:
                pass
        return str(reason)

    def _recv_frame(self):
        magic, msg_class, msg_type, size, request_id, _flag = struct.unpack(
            HEADER_FMT, self._recv_exact(HEADER_SIZE))
        if magic != MAGIC or size > _MAX_PAYLOAD:
            raise ConnectionError(f"invalid header: magic=0x{magic:02X} size={size}")
        return msg_class, msg_type, request_id, self._recv_exact(size) if size else b""

    def _recv_exact(self, size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            chunk = self.sock.recv(size - len(buf))
            if not chunk:
                raise ConnectionError("socket closed by the simulator")
            buf.extend(chunk)
        return bytes(buf)
