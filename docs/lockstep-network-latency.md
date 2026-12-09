# Lockstep Network Latency

## FixedStep timestamps

To split lockstep (Fixed + UserControl) latency into client processing time and network transfer
time, the FixedStep command (`0x1201`) carries two client timestamps.

### Payload

```text
[uint32 step_count][uint8 save_mode][uint64 client_recv_ns][uint64 client_send_ns]
```

- Total size: 21 bytes
- Byte order: little-endian
- Python struct format: `<IBQQ`

| Field | Type | Captured |
|---|---|---|
| `step_count` | `uint32` | number of simulation steps to run |
| `save_mode` | `uint8` | how the steps are saved |
| `client_recv_ns` | `uint64` | right after the previous FixedStep response payload was fully received |
| `client_send_ns` | `uint64` | right before this FixedStep request is sent |

`save_mode` values:

| Value | Name | Behavior |
|---:|---|---|
| `0` | `SAVE_MODE_SKIP` | do not save the step; backward-compatible default |
| `1` | `SAVE_MODE_DEFAULT` | follow the interface save option; same as the old SaveDataCommand |
| `2` | `SAVE_MODE_FORCE` | save everything regardless of the interface save option |

Field layout:

- offset 0: `step_count` (4 bytes)
- offset 4: `save_mode` (1 byte)
- offset 5: `client_recv_ns` (8 bytes)
- offset 13: `client_send_ns` (8 bytes)

The parser reads `step_count` from a 4-byte payload, `save_mode` from 5 bytes or more, and both echo
timestamps from 21 bytes or more.

Both timestamps come from the same client monotonic clock (`time.perf_counter_ns()` in the Python
client). The simulator uses only their difference, so the clocks of the simulator and the client do
not need to be synchronized.

The first FixedStep request has no previous response, so it sends the same value for
`client_recv_ns` and `client_send_ns`: a client processing time of 0.

The simulator still accepts the old 4-byte payload, so the change is backward compatible.

## Client send order

In StepAD with UDP VehicleInfo and a Save Mode:

```text
send FixedStep
-> wait for the FixedStep ACK
-> wait for VehicleInfo
-> send the control command
-> send the next FixedStep
```

StepAD does not send a separate SaveDataCommand; the Save Mode chosen in the UI is part of every
FixedStep command. The Save Mode decides only the save policy and does not affect whether
VehicleInfo is received. With `SKIP`, `DEFAULT` and `FORCE` alike, the VehicleInfo event is reset
before FixedStep is sent, and the next FixedStep is sent after the ACK and after that step's
VehicleInfo and control are handled.

The single FixedStep in the Commands panel and the AutoCaller use the same Save Mode combo. Neither
sends a separate SaveDataCommand; the AutoCaller waits for one FixedStep ACK per iteration.

## TCP socket options

The TCP sockets of the main GUI, the CLI, the lightweight GUI and the standalone Autonomous Driving
Runner set this option before connecting:

```python
sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
```

So Nagle's algorithm is off on the main FixedStep paths. `TCP_NODELAY` does not guarantee that
consecutive `sendall()` calls go out as separate TCP segments.
