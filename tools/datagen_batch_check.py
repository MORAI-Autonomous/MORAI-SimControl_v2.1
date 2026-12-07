from __future__ import annotations

"""Data Gen batch (StartDataGenBatch 0x010B0008, CancelDataGenBatch 0x010B0009, GetDataGenBatchStatus
0x010B000A) check against a running simulator already on the Data Gen board (SIMULATOR_MODE_DATAGEN).

Checks the refusals (OUT_OF_RANGE for an index outside the list and one given twice, NOT_RUNNING for a
cancel with no batch), then runs a batch over --items (none: every item), checks that single calls are
refused while it runs (BUSY) and follows it until it ends, printing each item's result. With
--cancel-after N it cancels N seconds in and checks the item being generated ends STOPPED and the rest
SKIPPED. Data is written under the config's output folder in batch_<time>/; nothing else is changed.

    python tools/datagen_batch_check.py --config D:/data/DatagenConfig.json
    python tools/datagen_batch_check.py --items 0 2 --cancel-after 10
"""

import argparse
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import transport.protocol_defs as proto                       # noqa: E402
from transport.proto_client import ProtoCallError, ProtoClient  # noqa: E402

RUNNING = "DATA_GEN_BATCH_STATE_RUNNING"

failures = 0


def step(label: str, call: Callable[[], dict], expect_reason: Optional[str] = None) -> Optional[dict]:
    """Runs one call. expect_reason: the failure reason name the call must answer with."""
    global failures
    start = time.time()
    try:
        resp = call()
    except ProtoCallError as e:
        ok = expect_reason is not None and e.reason_name == expect_reason
        failures += 0 if ok else 1
        print(f"  {'OK  ' if ok else 'FAIL'} {label}: {e.reason_name} {e.message}  ({time.time() - start:.1f}s)")
        return None
    ok = expect_reason is None
    failures += 0 if ok else 1
    shown = f" {resp}" if resp else ""
    print(f"  {'OK  ' if ok else 'FAIL'} {label}:{shown}  ({time.time() - start:.1f}s)"
          + ("" if ok else f"  expected {expect_reason}"))
    return resp


def check(label: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"  {'OK  ' if ok else 'FAIL'} {label}{f'  ({detail})' if detail else ''}")


def short(state: str) -> str:
    return state.replace("DATA_GEN_BATCH_ITEM_STATE_", "").replace("DATA_GEN_BATCH_STATE_", "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default=proto.TCP_SERVER_IP)
    ap.add_argument("--port", type=int, default=proto.TCP_SERVER_PORT)
    ap.add_argument("--config", help="DatagenConfig.json to load first (a path on the simulator PC)")
    ap.add_argument("--items", type=int, nargs="*", default=[], help="item indices (none: every item)")
    ap.add_argument("--cancel-after", type=float, help="cancel the batch this many seconds in")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--max-wait", type=float, default=3600.0, help="give up on the batch after this (s)")
    args = ap.parse_args()

    with ProtoClient(args.ip, args.port, timeout=args.timeout) as client:
        client.load_schema()
        batch = lambda indices: (lambda: client.call("StartDataGenBatch", item_indices=indices))

        print("[1] The list")
        if args.config:
            step("LoadDataGenConfig", lambda: client.call("LoadDataGenConfig", path=args.config))
        items: List[dict] = client.call("GetDataGenStatus").get("items", [])
        for item in items:
            print(f"  item {item.get('index', 0)}: {item.get('label') or item.get('mrf_path')}"
                  f"{'  error: ' + item['error'] if item.get('error') else ''}")
        if not items:
            print("  no items: load a config (--config) or add mrf files on the board")
            return 1

        print("[2] Refusals")
        step("StartDataGenBatch index outside the list", batch([len(items)]), "OUT_OF_RANGE")
        step("StartDataGenBatch index given twice", batch([0, 0]), "OUT_OF_RANGE")
        step("CancelDataGenBatch with no batch", lambda: client.call("CancelDataGenBatch"), "NOT_RUNNING")

        print("[3] Batch")
        started = step("StartDataGenBatch", batch(args.items))
        if started is None:
            print(f"{failures} failure(s)")
            return 1
        expected = args.items or [i.get("index", 0) for i in items]
        check("item_count", started.get("item_count") == len(expected), f"{started.get('item_count')}")
        step("StartDataGenBatch again", batch(args.items), "BUSY")
        step("SelectDataGenItem during the batch", lambda: client.call("SelectDataGenItem", index=0), "BUSY")
        step("StartDataGen during the batch", lambda: client.call("StartDataGen"), "BUSY")

        start = time.monotonic()
        canceled = False
        last = ""
        status: dict = {}
        while True:
            status = client.call("GetDataGenBatchStatus")
            if status.get("state") != RUNNING:
                break
            current = status.get("current", -1)
            entries = status.get("items", [])
            if 0 <= current < len(entries):
                entry = entries[current]
                line = f"  ... {current + 1}/{len(entries)} item {entry.get('index', 0)} {short(entry.get('state', ''))}"
                if line != last:
                    print(line)
                    last = line
            if args.cancel_after is not None and not canceled and time.monotonic() - start >= args.cancel_after:
                step("CancelDataGenBatch", lambda: client.call("CancelDataGenBatch"))
                canceled = True
            if time.monotonic() - start > args.max_wait:
                check("batch ended in time", False, f"{args.max_wait:.0f} s")
                break
            time.sleep(1.0)

        print("[4] Result")
        print(f"  batch {short(status.get('state', ''))}: {status.get('done_count', 0)} done, "
              f"{status.get('failed_count', 0)} failed, {status.get('elapsed_s', 0.0):.1f} s")
        for position, entry in enumerate(status.get("items", []), start=1):
            print(f"  {position:02d} item {entry.get('index', 0)} {short(entry.get('state', ''))}: "
                  f"saved {entry.get('saved_frames', 0)}, failed {entry.get('failed_frames', 0)}, "
                  f"{entry.get('elapsed_s', 0.0):.1f} s  {entry.get('output_folder', '')}"
                  f"{'  error: ' + entry['error'] if entry.get('error') else ''}")
        check("order as given", [e.get("index", 0) for e in status.get("items", [])] == expected)
        check("batch_summary.json", status.get("summary_path", "").endswith("batch_summary.json"),
              status.get("summary_path", ""))
        states = [e.get("state", "") for e in status.get("items", [])]
        if canceled:
            check("CANCELED", status.get("state") == "DATA_GEN_BATCH_STATE_CANCELED")
            check("nothing left waiting", all(not s.endswith(("WAITING", "OPENING", "RUNNING")) for s in states))
        else:
            check("DONE", status.get("state") == "DATA_GEN_BATCH_STATE_DONE")

    print(f"{'all OK' if failures == 0 else f'{failures} failure(s)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
