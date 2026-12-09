"""One spend ledger for every paid entry point: benchmarks `--live`, the live chat model, the P2/P3 runners.

- `data/spend/ledger.json` is cumulative: it never resets between runs. `SPEND.md` is regenerated from it. A missing
  ledger is a refusal, never a fresh start: `python -m support_v2.spend --init` seeds it once.
- Every read-modify-write holds an OS-level lock file (`ledger.json.lock`), so several processes (the api, a live
  benchmark, a P2 runner) never lose each other's updates. Any file error is a refusal (fail closed).
- `start_run` refuses (and records the refusal) when the estimate is above `--max-cost`, or when `--max-cost` would take
  the lifetime total over the lifetime cap.
- Before each paid call the caller reserves the call's worst case (every UTF-8 byte of the request as one token, plus
  `max_tokens` of output). A reservation that could cross `--max-cost` raises `CapReached`: no call is made.
  Reservations are written to the file, so a crash leaves the worst case on the books.
"""

import argparse
import json
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from support_agent import costs  # type: ignore[import-untyped, unused-ignore]  # v1 has no py.typed

from support_v2.spend.history import HISTORY, LIFETIME_CAP_USD
from support_v2.spend.report import render

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_LEDGER = REPO_ROOT / "data" / "spend" / "ledger.json"
DEFAULT_REPORT = REPO_ROOT / "SPEND.md"
LOCK_TIMEOUT_S = 10.0
_EPS = 1e-9


class SpendRefused(RuntimeError):
    """The run may not start (or the ledger cannot be updated). Nothing was called."""


class CapRefused(SpendRefused):
    """A policy refusal (estimate above --max-cost, the lifetime cap, a missing OK): it stays true until a person acts,
    so a caller may remember it. Lock and file errors stay plain SpendRefused: they may pass."""


class CapReached(RuntimeError):
    """The next call could cross the run's `--max-cost` (or the lifetime cap). That call is not made."""


@dataclass(frozen=True)
class Reservation:
    usd: float


def worst_case_usd(request_text: str, max_output_tokens: int, model: str | None) -> float:
    """Upper bound of one call: a BPE token is at least one byte, so the request's UTF-8 length bounds its input
    tokens (chars / 3 does not: real v1 prompts measured up to 1.41x that). Plus every allowed output token."""
    usage = {"input_tokens": len(request_text.encode("utf-8")), "output_tokens": max_output_tokens}
    return float(costs.usage_cost_usd(usage, model))


def usage_cost_usd(usage: dict[str, int], model: str | None) -> float:
    return float(costs.usage_cost_usd(usage, model))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _spent(entry: dict[str, Any]) -> float:
    return float(entry.get("actual_usd") or 0.0) + float(entry.get("reserved_usd") or 0.0)


class SpendLedger:
    _lock = threading.Lock()  # in-process; the lock file covers other processes

    def __init__(self, path: Path = DEFAULT_LEDGER, report_path: Path | None = DEFAULT_REPORT) -> None:
        self.path = path
        self.report_path = report_path
        self.lock_timeout_s = LOCK_TIMEOUT_S

    # ---- file ----
    def _exists(self) -> bool:
        # Windows: another process's os.replace() can hide the file for a moment (re-review m1). Look again briefly.
        for _ in range(20):
            if self.path.exists():
                return True
            time.sleep(0.05)
        return False

    def load(self) -> dict[str, Any]:
        if not self._exists():
            raise SpendRefused(f"spend ledger {self.path} is missing; it is never re-created silently. If this is a "
                               "new checkout, restore it from git; only for a brand-new project run "
                               "`python -m support_v2.spend --init`")
        try:
            data = json.loads(self._read_text())
            if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
                raise ValueError("no runs list")
            return data
        except (OSError, ValueError) as exc:
            raise SpendRefused(f"spend ledger {self.path} is unreadable ({type(exc).__name__}); fix it first") from exc

    def _read_text(self) -> str:
        # Windows: a read that overlaps another process's os.replace() fails with PermissionError for a moment.
        # Retry briefly; a file that stays unreadable still refuses (fail closed) in load().
        for attempt in range(20):
            try:
                return self.path.read_text(encoding="utf-8")
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
        raise AssertionError("unreachable")

    def _save(self, data: dict[str, Any]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(data, indent=2) + "\n")
            for attempt in range(20):  # Windows refuses a replace while another process briefly has the file open
                try:
                    os.replace(tmp, self.path)  # atomic: a reader never sees a half-written file
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        lock = self.path.with_name(self.path.name + ".lock")
        deadline = time.monotonic() + self.lock_timeout_s
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except (FileExistsError, PermissionError):  # Windows: a lock being deleted is PermissionError for a moment
                if time.monotonic() > deadline:
                    raise SpendRefused(
                        f"spend ledger lock {lock} held for over {self.lock_timeout_s:g} s. A killed run can leave a "
                        f"stale lock: once no paid run is active, remove the file {lock} by hand (it is never "
                        "deleted automatically)") from None
                time.sleep(0.02)
        try:
            os.write(fd, str(os.getpid()).encode())
            yield
        finally:
            os.close(fd)
            lock.unlink(missing_ok=True)

    @contextmanager
    def _edit(self) -> Iterator[dict[str, Any]]:
        """Load, change and save under both locks. Any file error becomes SpendRefused (fail closed)."""
        self.load()  # a missing or unreadable ledger refuses before any lock file is made
        try:
            with self._lock, self._file_lock():
                data = self.load()
                yield data
                self._save(data)
        except OSError as exc:
            raise SpendRefused(f"spend ledger {self.path} could not be updated ({type(exc).__name__})") from exc

    def write_report(self, data: dict[str, Any] | None = None) -> None:
        """Best effort: a read-only report location must not block a paid call."""
        if self.report_path is None:
            return
        try:
            self.report_path.parent.mkdir(parents=True, exist_ok=True)
            self.report_path.write_text(render(data or self.load()), encoding="utf-8", newline="\n")
        except (OSError, SpendRefused):
            pass

    def init(self) -> None:
        """Create the ledger, seeded with the known history. Refuses if it exists (never a reset)."""
        if self.path.exists():
            raise SpendRefused(f"spend ledger {self.path} already exists; --init never overwrites it")
        data = {"version": 1, "lifetime_cap_usd": LIFETIME_CAP_USD,
                "runs": [dict(r, id=i + 1) for i, r in enumerate(HISTORY)]}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, self._file_lock():
                if self.path.exists():
                    raise SpendRefused(f"spend ledger {self.path} already exists")
                self._save(data)
        except OSError as exc:
            raise SpendRefused(f"spend ledger {self.path} could not be created ({type(exc).__name__})") from exc
        self.write_report(data)

    def total_usd(self) -> float:
        return sum(_spent(r) for r in self.load()["runs"])

    def close_run(self, entry_id: int, actual_usd: float, note: str = "closed by hand after a crash") -> None:
        """For John: settle a stale running/open entry (release its held money, set the measured actual)."""
        with self._edit() as data:
            entry = next((r for r in data["runs"] if r.get("id") == entry_id), None)
            if entry is None or entry.get("status") == "history":
                raise SpendRefused(f"no closable ledger entry {entry_id}")
            entry.update(reserved_usd=0.0, actual_usd=round(float(actual_usd), 9), status="closed",
                         finished=_now(), note=(str(entry.get("note") or "") + "; " + note).strip("; "))
        self.write_report(data)

    # ---- runs ----
    def start_run(
        self,
        name: str,
        estimate_usd: float,
        max_cost_usd: float,
        johns_ok: bool,
        *,
        resume: bool = False,
        note: str = "",
    ) -> "RunBudget":
        with self._edit() as data:
            entry = _open_entry(data, name) if resume else None
            reason = _refusal(data, entry, estimate_usd, max_cost_usd)
            if reason:
                last = data["runs"][-1] if data["runs"] else {}
                if (last.get("run"), last.get("status"), last.get("note")) != (name, "refused", reason):
                    _new_entry(data, name, estimate_usd, max_cost_usd, johns_ok, reason)["status"] = "refused"
            else:
                if entry is None:
                    entry = _new_entry(data, name, estimate_usd, max_cost_usd, johns_ok, note)
                entry.update(max_cost_usd=max_cost_usd, status="open" if resume else "running")
        self.write_report(data)
        if reason or entry is None:
            raise CapRefused(reason + ". Nothing was called.")
        return RunBudget(self, int(entry["id"]), max_cost_usd)


def _open_entry(data: dict[str, Any], name: str) -> dict[str, Any] | None:
    found = [e for e in data["runs"] if e.get("run") == name and e.get("status") == "open"]
    latest: dict[str, Any] | None = found[-1] if found else None
    return latest


def _new_entry(
    data: dict[str, Any], name: str, estimate: float, max_cost: float, johns_ok: bool, note: str
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": max((int(r.get("id", 0)) for r in data["runs"]), default=0) + 1,
        "date": _now(), "run": name, "estimate_usd": round(float(estimate), 6), "max_cost_usd": float(max_cost),
        "actual_usd": 0.0, "reserved_usd": 0.0, "johns_ok": bool(johns_ok), "status": "running", "calls": 0,
        "note": note,
    }
    data["runs"].append(entry)
    return entry


def _refusal(data: dict[str, Any], entry: dict[str, Any] | None, estimate: float, max_cost: float) -> str:
    if not max_cost > 0:
        return f"--max-cost must be above 0 (got {max_cost:g})"
    if estimate > max_cost + _EPS:
        return f"estimate USD {estimate:.4f} is above --max-cost USD {max_cost:.4f}"
    cap = float(data.get("lifetime_cap_usd", LIFETIME_CAP_USD))
    others = sum(_spent(r) for r in data["runs"] if r is not entry)
    if others + max(max_cost, _spent(entry) if entry else 0.0) > cap + _EPS:
        return (f"--max-cost USD {max_cost:.2f} on top of USD {others:.4f} already spent would pass the lifetime cap "
                f"USD {cap:.2f} (only John can raise it, in {DEFAULT_LEDGER.name})")
    return ""


class RunBudget:
    """One run's budget: reserve the worst case before each call, settle the actual cost after it."""

    def __init__(self, ledger: SpendLedger, entry_id: int, max_cost_usd: float) -> None:
        self.ledger = ledger
        self.entry_id = entry_id
        self.max_cost_usd = max_cost_usd
        self.stopped = False

    def _entry(self, data: dict[str, Any]) -> dict[str, Any]:
        return next(r for r in data["runs"] if r.get("id") == self.entry_id)

    def reserve(self, usd: float) -> Reservation:
        """Hold `usd` (a call's worst case; a whole Batch's worst case for a batch) or raise CapReached."""
        with self.ledger._edit() as data:
            entry = self._entry(data)
            cap = float(data.get("lifetime_cap_usd", LIFETIME_CAP_USD))
            total = sum(_spent(r) for r in data["runs"])
            held = _spent(entry)
            refused = held + usd > self.max_cost_usd + _EPS or total + usd > cap + _EPS
            if refused:
                entry["stopped_at_cap"] = True  # saved: the refusal is part of the record
            else:
                entry["reserved_usd"] = round(float(entry.get("reserved_usd") or 0.0) + usd, 9)
        if refused:
            self.stopped = True
            raise CapReached(
                f"next call (worst case USD {usd:.6f}) could cross --max-cost USD {self.max_cost_usd:.4f} "
                f"or the lifetime cap (spent or held USD {held:.6f}); no call made"
            )
        return Reservation(usd)

    def settle(self, reservation: Reservation, actual_usd: float) -> None:
        with self.ledger._edit() as data:
            entry = self._entry(data)
            entry["reserved_usd"] = max(round(float(entry.get("reserved_usd") or 0.0) - reservation.usd, 9), 0.0)
            entry["actual_usd"] = round(float(entry.get("actual_usd") or 0.0) + actual_usd, 9)
            entry["calls"] = int(entry.get("calls") or 0) + 1

    def finish(self, status: str | None = None) -> None:
        with self.ledger._edit() as data:
            entry = self._entry(data)
            stopped = self.stopped or bool(entry.get("stopped_at_cap"))
            entry["status"] = status or ("stopped_at_cap" if stopped else "done")
            entry["finished"] = _now()
        self.ledger.write_report(data)


def default_ledger() -> SpendLedger:
    """The ledger named by P2V2_SPEND_LEDGER_FILE / P2V2_SPEND_REPORT_FILE (tests point both at tmp)."""
    path = Path(os.environ.get("P2V2_SPEND_LEDGER_FILE") or DEFAULT_LEDGER)
    report = Path(os.environ.get("P2V2_SPEND_REPORT_FILE") or DEFAULT_REPORT)
    return SpendLedger(path, report)


def _positive_usd(value: str) -> float:
    usd = float(value)
    if not usd > 0:
        raise argparse.ArgumentTypeError("must be above 0")
    return usd


def add_max_cost_argument(parser: argparse.ArgumentParser, required: bool = True) -> None:
    parser.add_argument(
        "--max-cost", dest="max_cost", type=_positive_usd, required=required, metavar="USD",
        help="hard cap for this paid run in USD: refused if the estimate is above it, stopped before a call could "
        "cross it (recorded in data/spend/ledger.json and SPEND.md)",
    )
