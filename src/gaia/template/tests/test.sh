#!/bin/bash
# Grades /app/answer.txt with the official GAIA scorer (question_scorer,
# vendored unchanged apart from one import in gaia_scorer.py next to this file).

set -euo pipefail

echo "=== STARTING GAIA TEST EXECUTION ==="

mkdir -p /logs/verifier
# Never trust a reward file that is already there.
rm -rf /logs/verifier/reward.txt /logs/verifier/reward.json

# The scorer receives the file contents unmodified, as the leaderboard receives
# the submitted answer; it ignores whitespace itself. Exit 0 = correct,
# 10 = incorrect, anything else = the verifier could not grade.
status=0
python3 -I - <<'PY' || status=$?
import io
import os
import runpy
import stat
import sys

MAX_ANSWER_BYTES = 1_048_576

# Run the scorer from its source by path: nothing else in /tests is imported,
# and no bytecode cache is read or written.
question_scorer = runpy.run_path("/tests/gaia_scorer.py")["question_scorer"]

with open("/tests/expected_answer.txt", encoding="utf-8") as f:
    expected_answer = f.read()
if not expected_answer.strip():
    raise ValueError("/tests/expected_answer.txt is empty")

fd = -1
try:
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open("/app/answer.txt", flags)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise OSError("not a regular file")
    if st.st_size > MAX_ANSWER_BYTES:
        raise OSError(f"size {st.st_size} exceeds {MAX_ANSWER_BYTES} bytes")
    os.set_blocking(fd, True)
    with os.fdopen(fd, "rb") as f:
        fd = -1
        raw = f.read(MAX_ANSWER_BYTES + 1)
    if len(raw) > MAX_ANSWER_BYTES:
        raise OSError(f"content exceeds {MAX_ANSWER_BYTES} bytes")
    agent_answer = io.TextIOWrapper(
        io.BytesIO(raw), encoding="utf-8", errors="replace"
    ).read()
except OSError as exc:
    if fd >= 0:
        os.close(fd)
    print(f"Cannot read /app/answer.txt: {exc}")
    sys.exit(10)

print(f"Agent answer: {agent_answer!r}")
print(f"Expected answer: {expected_answer!r}")
sys.exit(0 if question_scorer(agent_answer, expected_answer) else 10)
PY

case "$status" in
    0)
        echo "✓ Test passed - answer is correct"
        echo 1 > /logs/verifier/reward.txt
        ;;
    10)
        echo "✗ Test failed - answer is incorrect"
        echo 0 > /logs/verifier/reward.txt
        ;;
    *)
        # No reward file, so Harbor reports a verifier error instead of a wrong answer.
        echo "ERROR: scorer exited with status $status; no reward written" >&2
        exit 1
        ;;
esac

echo "=== SCRIPT FINISHED ==="
exit 0
