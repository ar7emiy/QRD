"""Checks that what git tracks is safe to publish. Run in CI and before every push.

1. No secrets: API key and private key patterns.
2. No private project names. They are matched by hash, so this file does not contain them.
3. No files that must stay local: .env, ledgers, data caches, keys, private notes.
4. No data we may not republish: data files, or study outputs with derived return series.
5. Commit authors use a no-reply address, not a personal email.
Exit code 1 lists every problem.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(r"(?<![\w-])(sk-(proj-|ant-)?[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
                    r"|ghp_[A-Za-z0-9]{30,}|xox[baprs]-[A-Za-z0-9-]{10,})")
PRIVATE_NAME_HASHES = {"1e34c0eecd38f6f5", "06dd132fe84c72e5", "bf6ee6c7bb6ce3e6", "0dcfafab5f8035e7"}
FORBIDDEN = [re.compile(p) for p in (r"(^|/)\.env$", r"\.sqlite3?$", r"(^|/)var/", r"(^|/)private/",
                                     r"(^|/)tls/.*\.pem$", r"-key\.pem$", r"\.(csv|zip|parquet|feather)$",
                                     r"(^|/)datasets/")]
DERIVED_SERIES = re.compile(r'"(curves|primary_weight)"\s*:')
WORD = re.compile(r"[A-Za-z_]{4,}")
SKIP_TEXT_SCAN = {"scripts/check_public.py"}


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def main() -> int:
    problems: list[str] = []
    for rel in tracked():
        for pat in FORBIDDEN:
            if pat.search(rel):
                problems.append(f"{rel}: this kind of file must not be committed")
        path = ROOT / rel
        if not path.is_file() or rel in SKIP_TEXT_SCAN:
            continue
        data = path.read_bytes()
        if len(data) > 5_000_000:
            problems.append(f"{rel}: larger than 5 MB")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if SECRET.search(text):
            problems.append(f"{rel}: looks like it contains a secret")
        if any(hashlib.sha256(w.lower().encode()).hexdigest()[:16] in PRIVATE_NAME_HASHES
               for w in set(WORD.findall(text))):
            problems.append(f"{rel}: contains a private project name")
        if rel.endswith(".json") and DERIVED_SERIES.search(text):
            problems.append(f"{rel}: contains return series derived from licensed data")
    log = subprocess.run(["git", "log", "--all", "--format=%ae%n%ce"], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout
    for email in sorted(set(filter(None, log.splitlines()))):
        if not email.endswith("noreply.github.com") and email != "noreply@anthropic.com":
            problems.append(f"git history: commit email {email.split('@')[0][:2]}…@{email.split('@')[-1]} is not a no-reply address")
    for p in problems:
        print("FAIL", p)
    print(f"{'OK' if not problems else 'FAILED'}: {len(tracked())} tracked files checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
