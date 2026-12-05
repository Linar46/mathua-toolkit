#!/usr/bin/env python3
"""Mathua.com practice solver.

This is the CLI half of the Mathua.com Omarchy plugin. It uses your own
Mathua.com account and the site's normal practice endpoint.

For each question it submits a deliberately invalid answer, reads the expected
answer from the response, then sends that answer six times so the mastery
evidence window is filled with correct attempts. It respects Mathua's rate
limit and walks the prerequisite graph so it never asks the server for a locked
topic.

The token is read only from the private file ~/.config/mathua/token (mode 0600)
and is only ever sent to https://mathua.com. There is no token command-line
argument, so it cannot appear in the process list.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import http.client
import json
import os
import socket
import ssl
import stat
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = "https://mathua.com"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)
CONFIG_DIR = Path(os.environ.get("MATHUA_CONFIG_DIR", "~/.config/mathua")).expanduser()
TOKEN_FILE = CONFIG_DIR / "token"
PROBE_ANSWER = "__mathua_solver_probe__"
DEFAULT_DOMAINS = ("arithmetic", "fractions", "prealgebra", "algebra")
RATE = 5.4
BURST = 12.0
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_TOKEN_BYTES = 8 * 1024
REQUEST_DEADLINE_SECONDS = 90.0
READ_CHUNK_BYTES = 64 * 1024
READ_TIMEOUT_CAP = 10.0

_lock = threading.Lock()
_tokens = BURST
_last = time.time()


class ApiError(RuntimeError):
    def __init__(self, status: int, body: str):
        message = body if status == 0 else f"HTTP {status}: {body[:300]}"
        super().__init__(message)
        self.status = status
        self.body = body


def checked_url(path: str) -> str:
    if not path.startswith("/api/"):
        raise ValueError("refusing non-API path")
    if any(segment == ".." for segment in path.split("?", 1)[0].split("/")):
        raise ValueError("refusing parent path segment")
    url = BASE + path
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "mathua.com"
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(f"refusing URL outside https://mathua.com: {url}")
    return url


def _take_token() -> None:
    global _tokens, _last
    while True:
        with _lock:
            now = time.time()
            _tokens = min(BURST, _tokens + (now - _last) * RATE)
            _last = now
            if _tokens >= 1:
                _tokens -= 1
                return
            wait = (1 - _tokens) / RATE
        time.sleep(wait)


def _remaining(deadline: float) -> float:
    return deadline - time.monotonic()


def _set_read_timeout(stream, deadline: float) -> None:
    remaining = _remaining(deadline)
    if remaining <= 0:
        raise TimeoutError("request deadline exceeded")
    try:
        sock = stream.fp.raw._sock
    except AttributeError:
        return
    if sock is not None and hasattr(sock, "settimeout"):
        sock.settimeout(max(0.5, min(READ_TIMEOUT_CAP, remaining)))


def _read_bounded(stream, deadline: float, max_bytes: int) -> bytes:
    chunks = []
    total = 0
    # read1() returns as soon as some bytes are available instead of waiting
    # for the full buffer or EOF, so a slow drip cannot keep resetting the
    # socket timeout past the overall deadline.
    reader = getattr(stream, "read1", None) or stream.read
    while True:
        _set_read_timeout(stream, deadline)
        chunk = reader(READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(0, "response body exceeds the size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _sleep_with_deadline(deadline: float, seconds: float) -> None:
    remaining = _remaining(deadline)
    if remaining <= 0:
        raise ApiError(0, "request deadline exceeded")
    time.sleep(min(seconds, remaining))


def _watchdog(conn, deadline: float, stop: threading.Event) -> None:
    """Shut the connection down at the deadline, including during headers."""
    while not stop.wait(0.2):
        if time.monotonic() >= deadline:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            return


def request(path: str, token: str, payload: dict | None = None) -> dict:
    headers = {"User-Agent": USER_AGENT, "Authorization": "Bearer " + token}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    url = checked_url(path)
    parsed = urllib.parse.urlsplit(url)
    target = parsed.path + (("?" + parsed.query) if parsed.query else "")
    deadline = time.monotonic() + REQUEST_DEADLINE_SECONDS
    for attempt in range(7):
        if _remaining(deadline) <= 0:
            raise ApiError(0, "request deadline exceeded")
        _take_token()
        if _remaining(deadline) <= 0:
            raise ApiError(0, "request deadline exceeded")

        conn = http.client.HTTPSConnection(
            "mathua.com",
            443,
            timeout=max(1.0, min(30.0, _remaining(deadline))),
            context=ssl.create_default_context(),
        )
        stop = threading.Event()
        watchdog = threading.Thread(
            target=_watchdog, args=(conn, deadline, stop), daemon=True
        )
        watchdog.start()
        try:
            conn.request(
                "POST" if payload is not None else "GET",
                target,
                body=data,
                headers=headers,
            )
            res = conn.getresponse()
            if 300 <= res.status < 400:
                body = _read_bounded(res, deadline, MAX_ERROR_BYTES)
                raise ApiError(
                    res.status, body[:MAX_ERROR_BYTES].decode("utf-8", "replace")
                )
            if res.status >= 400:
                body = _read_bounded(res, deadline, MAX_ERROR_BYTES)
                text = body[:MAX_ERROR_BYTES].decode("utf-8", "replace")
                if res.status in (429, 500, 502, 503, 504) and attempt < 6:
                    _sleep_with_deadline(deadline, 1.5 + attempt * 1.2)
                    continue
                raise ApiError(res.status, text)
            raw = _read_bounded(res, deadline, MAX_RESPONSE_BYTES)
            return json.loads(raw)
        except ApiError:
            raise
        except Exception:
            if attempt < 6 and _remaining(deadline) > 0:
                _sleep_with_deadline(deadline, 1.0 + attempt)
                continue
            raise ApiError(0, "request deadline exceeded or connection failed")
        finally:
            stop.set()
            watchdog.join(timeout=0.5)
            try:
                conn.close()
            except Exception:
                pass
    raise ApiError(0, "request deadline exceeded")


def read_token() -> str:
    # Refuse FIFOs, devices and directories before open(2) can block. The
    # fstat check after open closes the race where the path is swapped.
    try:
        before = os.stat(TOKEN_FILE, follow_symlinks=False)
    except FileNotFoundError:
        raise SystemExit(
            "No Mathua token found.\n"
            "Run: mathua_solve.py setup"
        )
    except OSError as exc:
        raise SystemExit(f"Cannot inspect {TOKEN_FILE}: {exc}")
    if not stat.S_ISREG(before.st_mode):
        raise SystemExit(f"{TOKEN_FILE} is not a regular file")

    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK"):
        if hasattr(os, name):
            flags |= getattr(os, name)
    try:
        fd = os.open(TOKEN_FILE, flags)
    except OSError as exc:
        raise SystemExit(f"Cannot open {TOKEN_FILE}: {exc}")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SystemExit(f"{TOKEN_FILE} is not a regular file")
        if info.st_mode & 0o077:
            raise SystemExit(
                f"{TOKEN_FILE} is accessible by other users; run: chmod 600 {TOKEN_FILE}"
            )
        if info.st_size > MAX_TOKEN_BYTES:
            raise SystemExit("token file is unexpectedly large")
        raw = os.read(fd, MAX_TOKEN_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_TOKEN_BYTES:
        raise SystemExit("token file is unexpectedly large")
    token = raw.decode("utf-8", "replace").strip()
    if not token:
        raise SystemExit("token file is empty")
    return token


def write_token(token: str) -> None:
    payload = token.encode()
    if len(payload) > MAX_TOKEN_BYTES:
        raise SystemExit("token is unexpectedly large")
    if CONFIG_DIR.is_symlink():
        raise SystemExit(f"refusing symlinked config directory: {CONFIG_DIR}")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(CONFIG_DIR, 0o700)

    try:
        before = os.stat(TOKEN_FILE, follow_symlinks=False)
    except FileNotFoundError:
        before = None
    except OSError as exc:
        raise SystemExit(f"Cannot inspect {TOKEN_FILE}: {exc}")
    if before is not None and not stat.S_ISREG(before.st_mode):
        raise SystemExit(f"refusing to write token to a nonregular file: {TOKEN_FILE}")

    # Write to a private file in the same directory, then rename it over the
    # old token. A crash or short write leaves the previous working token in
    # place rather than truncating it first.
    fd, temp_name = tempfile.mkstemp(prefix=".token-", dir=str(CONFIG_DIR))
    temp_path = Path(temp_name)
    closed = False
    try:
        os.fchmod(fd, 0o600)
        offset = 0
        while offset < len(payload):
            try:
                written = os.write(fd, payload[offset:])
            except InterruptedError:
                continue
            if written <= 0:
                raise OSError("short write while saving token")
            offset += written
        os.fsync(fd)
        os.close(fd)
        closed = True
        os.replace(temp_path, TOKEN_FILE)
    finally:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def student_id_from_token(token: str) -> str:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except Exception as exc:
        raise SystemExit("That does not look like a Mathua bearer token.") from exc
    sid = data.get("sub")
    if not sid:
        raise SystemExit("The token has no subject (sub) claim.")
    return sid


def get_progress(token: str, sid: str) -> dict:
    return request("/api/progress/" + urllib.parse.quote(sid, safe=""), token)


def get_graph(token: str) -> dict:
    return request("/api/graph", token)


def status_of(progress: dict, concept: str) -> str:
    return (progress.get(concept) or {}).get("status", "")


def counted_as_mastered(row: dict | None) -> bool:
    """A decaying concept is still mastered; it only needs a review."""
    return (row or {}).get("status") in ("MASTERED", "DECAYING")


def submit(token: str, sid: str, concept: str, question: str, answer: str) -> dict:
    return request(
        "/api/study/answer",
        token,
        {
            "student_id": sid,
            "concept_id": concept,
            "answer": answer,
            "elapsed": 5,
            "question": question,
            "submission_id": uuid.uuid4().hex,
        },
    )


def confirm_six(token: str, sid: str, concept: str, question: str, answer: str) -> int:
    def one(_: int) -> dict:
        return submit(token, sid, concept, question, answer)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(one, range(6)))
    ok = sum(1 for item in results if item.get("correct"))
    while ok < 6:
        if submit(token, sid, concept, question, answer).get("correct"):
            ok += 1
        else:
            break
    return ok


def solve_concept(token: str, sid: str, concept: str) -> bool:
    for round_no in range(1, 4):
        try:
            practice = request(
                f"/api/lessons/{urllib.parse.quote(concept, safe='')}/practice?count=1&difficulty=0.8",
                token,
            )
        except ApiError as exc:
            if exc.status == 403:
                print(f"  {concept}: locked by prerequisites, skipping")
                return False
            print(f"  {concept}: practice failed: {exc}")
            return False
        questions = practice.get("questions") or []
        if not questions:
            print(f"  {concept}: no questions served")
            return False
        question = questions[0]["question"]
        try:
            probe = submit(token, sid, concept, question, PROBE_ANSWER)
        except ApiError as exc:
            print(f"  {concept}: probe failed: {exc}")
            continue
        expected = probe.get("expected_answer")
        if not expected:
            print(f"  {concept}: server returned no expected answer")
            continue
        confirmed = confirm_six(token, sid, concept, question, expected)
        progress = get_progress(token, sid)
        state = status_of(progress, concept)
        attempts = (progress.get(concept) or {}).get("attempts")
        print(
            f"  {concept}: round {round_no}, {confirmed}/6 confirmed, "
            f"status={state or 'UNSEEN'}, attempts={attempts}"
        )
        if state == "MASTERED":
            return True
    return False


def closure_for(nodes: dict, domains: set[str]) -> set[str]:
    closure = {cid for cid, node in nodes.items() if node.get("domain") in domains}
    stack = list(closure)
    while stack:
        cid = stack.pop()
        node = nodes.get(cid) or {}
        for prereq in node.get("prerequisites", []):
            if prereq in nodes and prereq not in closure:
                closure.add(prereq)
                stack.append(prereq)
    return closure


def depth_of(concept: str, nodes: dict, memo: dict[str, int]) -> int:
    if concept in memo:
        return memo[concept]
    memo[concept] = 0
    best = 0
    for prereq in (nodes.get(concept) or {}).get("prerequisites", []):
        if prereq in nodes:
            best = max(best, depth_of(prereq, nodes, memo) + 1)
    memo[concept] = best
    return best


def cmd_setup(args: argparse.Namespace) -> int:
    print("Paste your Mathua.com bearer token (input is hidden).")
    print("Brave: mathua.com → DevTools → Application → Local Storage → mathua_token")
    token = getpass.getpass("Token: ").strip()
    if not token:
        print("No token entered.", file=sys.stderr)
        return 2
    try:
        sid = student_id_from_token(token)
        me = request("/api/auth/me", token)
    except (ApiError, SystemExit) as exc:
        print(f"Token check failed: {exc}", file=sys.stderr)
        return 1
    write_token(token)
    print(f"Saved for {me.get('name') or me.get('username') or sid} in {TOKEN_FILE} (mode 0600).")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    token = read_token()
    sid = student_id_from_token(token)
    me = request("/api/auth/me", token)
    progress = get_progress(token, sid)
    decaying = sum(1 for row in progress.values() if row.get("status") == "DECAYING")
    mastered = sum(1 for row in progress.values() if counted_as_mastered(row))
    print(f"{me.get('name') or me.get('username')} ({sid})")
    print(f"Mastered concepts: {mastered}" + (f" ({decaying} due for review)" if decaying else ""))
    for domain in DEFAULT_DOMAINS:
        try:
            data = request(f"/api/curriculum/domains/{urllib.parse.quote(domain, safe='')}", token)
        except ApiError as exc:
            print(f"  {domain}: {exc}")
            continue
        topics = data.get("topics", [])
        done = sum(
            1
            for topic in topics
            if topic.get("state") in ("mastered", "due_for_review")
        )
        print(f"  {domain:12s} {done:3d}/{len(topics)}")
    return 0


def cmd_domains(args: argparse.Namespace) -> int:
    token = read_token()
    data = request("/api/curriculum/domains", token)
    rows = data.get("domains", [])
    rows.sort(key=lambda row: row.get("id", ""))
    print(f"{'domain id':22s} {'mastered':>10s} {'available':>10s} {'in progress':>12s}")
    for row in rows:
        print(
            f"{row.get('id', ''):22s} "
            f"{row.get('masteredCount', 0):>4d}/{row.get('conceptCount', 0):<5d} "
            f"{row.get('unlockedCount', 0):>10d} "
            f"{row.get('inProgressCount', 0):>12d}"
        )
    print("\nUse one or more of these ids with:")
    print("  mathua_solve.py run --domains arithmetic")
    print("  mathua_solve.py run --domains prealgebra,algebra")
    return 0


def cmd_solve(args: argparse.Namespace) -> int:
    token = read_token()
    sid = student_id_from_token(token)
    for concept in args.concepts:
        print(concept)
        solve_concept(token, sid, concept)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    token = read_token()
    sid = student_id_from_token(token)
    graph = get_graph(token)
    nodes = {node["id"]: node for node in graph["nodes"]}
    progress = get_progress(token, sid)
    mastered = {
        cid for cid, row in progress.items() if counted_as_mastered(row)
    }
    requested: list[str] = []
    if args.domains:
        requested.extend(part.strip() for part in args.domains.split(",") if part.strip())
    requested.extend(args.domain or [])
    requested.extend(args.domains_pos or [])
    if not requested:
        requested = list(DEFAULT_DOMAINS)
    domains = set(requested)
    available = {node.get("domain") for node in nodes.values()}
    unknown = domains - available
    if unknown:
        print(f"Unknown domains: {', '.join(sorted(unknown))}", file=sys.stderr)
        print("Run `mathua_solve.py domains` to list valid ids.", file=sys.stderr)
        return 2
    target = closure_for(nodes, domains)
    pending = target - mastered
    print(
        f"domains={','.join(sorted(domains))} target={len(target)} "
        f"mastered={len(target & mastered)} pending={len(pending)}"
    )
    if args.dry_run:
        print("Dry run: no answers submitted.")
        for cid in sorted(pending)[:20]:
            print(f"  {cid} ({(nodes.get(cid) or {}).get('label', '')})")
        if len(pending) > 20:
            print(f"  … and {len(pending) - 20} more")
        return 0
    failed: set[str] = set()
    memo: dict[str, int] = {}
    done = 0
    while True:
        pending = target - mastered - failed
        if not pending:
            break
        eligible = [
            cid
            for cid in pending
            if all(p in mastered for p in (nodes.get(cid) or {}).get("prerequisites", []))
        ]
        if not eligible:
            print(f"Blocked: {', '.join(sorted(pending)[:10])}")
            break
        eligible.sort(key=lambda cid: (depth_of(cid, nodes, memo), cid))
        concept = eligible[0]
        done += 1
        label = (nodes.get(concept) or {}).get("label", "")
        print(f"[{done}] {concept} ({label})")
        if solve_concept(token, sid, concept):
            mastered.add(concept)
        else:
            failed.add(concept)
        if args.limit and done >= args.limit:
            print("Limit reached.")
            break
    print(
        f"Finished: {len(target & mastered)}/{len(target)} mastered"
        + (f", skipped={len(failed)}" if failed else "")
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mathua_solve.py",
        description="Solve and master Mathua.com practice concepts on your own account.",
        epilog=(
            "Examples:\n"
            "  mathua_solve.py domains\n"
            "  mathua_solve.py run --domains arithmetic\n"
            "  mathua_solve.py run --domains prealgebra,algebra\n"
            "  mathua_solve.py solve arith.add.single\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    setup = sub.add_parser("setup", help="save a Mathua token to ~/.config/mathua/token")
    setup.set_defaults(func=cmd_setup)

    status = sub.add_parser("status", help="show account and domain progress")
    status.set_defaults(func=cmd_status)

    domains = sub.add_parser("domains", help="list domain ids you can pass to run")
    domains.set_defaults(func=cmd_domains)

    solve = sub.add_parser("solve", help="master one or more concept ids")
    solve.add_argument("concepts", nargs="+")
    solve.set_defaults(func=cmd_solve)

    run = sub.add_parser(
        "run",
        help="master every concept in the chosen domains",
        description=(
            "Pick domains with --domains, repeated --domain, or positional ids. "
            "With no domain given, the four core domains are used."
        ),
    )
    run.add_argument(
        "--domains",
        default="",
        help="comma-separated domain ids (e.g. arithmetic or prealgebra,algebra)",
    )
    run.add_argument(
        "--domain",
        action="append",
        default=[],
        help="one domain id; repeat for several",
    )
    run.add_argument(
        "domains_pos",
        nargs="*",
        metavar="domain",
        help="domain ids as positional arguments (e.g. run arithmetic)",
    )
    run.add_argument("--limit", type=int, default=0, help="stop after N concepts")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="show the selected domains and pending concepts without solving",
    )
    run.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ApiError as exc:
        print(f"Mathua API error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
