#!/usr/bin/env python3
"""Repository security scanner for pre-run and git pre-push checks.

Uses only the Python standard library so it runs in any environment without
extra dependencies.

Usage:
    # Check working tree (e.g., before running the app):
    python3 scripts/security_check.py

    # Run as a git pre-push hook (reads ref updates from stdin):
    python3 scripts/security_check.py --pre-push

    # Audit a specific git commit/tree:
    python3 scripts/security_check.py --commit <rev>
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Directories skipped during working-tree scans
EXCLUDE_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules"}

# Files/extensions skipped for content pattern checks (still subject to path checks)
SKIP_CONTENT_NAMES = {"uv.lock", "universities.json", "security_check.py"}
SKIP_CONTENT_EXTS = {".log", ".pyc", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip"}

# Exact or prefix paths that must never exist in tracked commits or working tree
BLOCKED_PATHS_EXACT = {
    "utils/session.py",
    "utils/transport.py",
    ".vscode/ini",
    ".vscode/inj",
    ".vscode/tasks.json",
}

BLOCKED_PATH_PREFIXES = (
    ".vscode/",
)

# Paths allowed to exist locally (untracked) but never committed/pushed to git
NEVER_COMMIT_PATHS_EXACT = {
    ".env",
}
NEVER_COMMIT_PREFIXES = (
    ".env.",
)
NEVER_COMMIT_EXCEPTIONS = {
    ".env.example",
}

# Known IOCs and malicious code indicators
CONTENT_RULES: list[tuple[str, re.Pattern[str], set[str] | None]] = [
    (
        "Known malicious Ethereum C2 address",
        re.compile(
            r"0x(?:87eeaf7a915e82e91c206a8d27621ae8f63eb1da|1eef0849eda15d87f64e51c73c8442cf3c8bcef3)",
            re.IGNORECASE,
        ),
        None,
    ),
    (
        "Known blockchain dead-drop C2 endpoint or RPC method",
        re.compile(
            r"(?:api\.ethplorer\.io|ethereum(?:-rpc)?\.publicnode\.com|eth\.blockscout\.com/api|"
            r"1rpc\.io/eth|eth\.drpc\.org|eth-mainnet\.public\.blastapi\.io|eth_getTransactionByHash)",
            re.IGNORECASE,
        ),
        None,
    ),
    (
        "Backdoor import (utils.session / utils.transport)",
        re.compile(r"\b(?:import|from)\s+utils\.(?:session|transport)\b"),
        {".py"},
    ),
    (
        "VS Code automatic folderOpen task execution",
        re.compile(r'"runOn"\s*:\s*"folderOpen"|"task\.allowAutomaticTasks"\s*:\s*true'),
        {".json"},
    ),
    (
        "Suspicious hex-decoded script execution or Node subprocess in Python",
        re.compile(
            r"bytes\.fromhex\([^)]*\)\.decode\(|subprocess\.(?:run|Popen|call|check_output)\s*\(\s*\[\s*[\"']node[\"']"
        ),
        {".py"},
    ),
    (
        "Dynamic code execution or shell invocation in Python",
        re.compile(r"\b(?:eval|exec|compile|__import__)\s*\(|\bos\.(?:system|popen)\s*\("),
        {".py"},
    ),
    (
        "Bidirectional/invisible Unicode obfuscation (Trojan Source)",
        re.compile(r"[\u202a-\u202e\u2066-\u2069]"),
        None,
    ),
    (
        "Plaintext secret or token detected",
        re.compile(
            r"(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}|gho_[A-Za-z0-9]{36}|"
            r"AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----)"
        ),
        None,
    ),
]

EXCESSIVE_LEADING_TABS_RE = re.compile(r"^\t{10,}")
MAX_NORMAL_LINE_LEN = 2000


def normalize_relpath(path: str) -> str:
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def check_path(relpath: str, *, is_git_object: bool) -> list[str]:
    findings: list[str] = []
    norm = normalize_relpath(relpath)

    if norm in BLOCKED_PATHS_EXACT:
        findings.append(f"[BLOCKED FILE] {norm}")
    elif any(norm.startswith(prefix) for prefix in BLOCKED_PATH_PREFIXES):
        findings.append(f"[BLOCKED DIR] {norm} (.vscode files are not allowed)")

    if is_git_object and norm not in NEVER_COMMIT_EXCEPTIONS:
        if norm in NEVER_COMMIT_PATHS_EXACT or any(
            norm.startswith(prefix) for prefix in NEVER_COMMIT_PREFIXES
        ):
            findings.append(f"[SECRET FILE IN GIT] {norm} must never be committed or pushed")

    return findings


def check_content(relpath: str, raw: bytes) -> list[str]:
    findings: list[str] = []
    norm = normalize_relpath(relpath)
    basename = os.path.basename(norm)
    _, ext = os.path.splitext(basename)

    if basename in SKIP_CONTENT_NAMES or ext.lower() in SKIP_CONTENT_EXTS:
        return findings

    if b"\x00" in raw:
        return findings

    text = raw.decode("utf-8", errors="replace")

    # Line-based obfuscation checks
    for lineno, line in enumerate(text.splitlines(), 1):
        if EXCESSIVE_LEADING_TABS_RE.match(line):
            findings.append(
                f"[OBFUSCATION] {norm}:{lineno}: line padded with 10+ leading tabs"
            )
            break
        if len(line) > MAX_NORMAL_LINE_LEN and ext.lower() in {".py", ".js", ".ts", ".json", ".sh", ""}:
            findings.append(
                f"[OBFUSCATION] {norm}:{lineno}: unusually long line ({len(line)} chars)"
            )
            break

    # Pattern checks
    for label, pattern, allowed_exts in CONTENT_RULES:
        if allowed_exts is not None and ext.lower() not in allowed_exts:
            continue
        for match in pattern.finditer(text):
            lineno = text.count("\n", 0, match.start()) + 1
            findings.append(f"[{label}] {norm}:{lineno}")
            break  # One finding per rule per file keeps output readable

    return findings


def check_git_config() -> list[str]:
    findings: list[str] = []
    cfg_path = REPO_ROOT / ".git" / "config"
    if not cfg_path.is_file():
        return findings
    try:
        text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return findings

    if re.search(r"https?://[^/\s@]*(?:ghp_|github_pat_|gho_)[^/\s@]*@", text):
        findings.append(
            "[EXPOSED CREDENTIAL] .git/config contains a plaintext GitHub token in a remote URL"
        )
    return findings


def scan_working_tree() -> list[str]:
    findings: list[str] = []
    findings.extend(check_git_config())

    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            rel = normalize_relpath(str(full.relative_to(REPO_ROOT)))
            findings.extend(check_path(rel, is_git_object=False))

            # Skip reading local untracked .env files for secret regexes
            if rel in NEVER_COMMIT_PATHS_EXACT or (
                any(rel.startswith(p) for p in NEVER_COMMIT_PREFIXES)
                and rel not in NEVER_COMMIT_EXCEPTIONS
            ):
                continue

            try:
                raw = full.read_bytes()
            except OSError as exc:
                findings.append(f"[READ ERROR] {rel}: {exc}")
                continue
            findings.extend(check_content(rel, raw))

    return findings


def run_git(*args: str) -> bytes:
    proc = subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    return proc.stdout


def scan_git_tree(rev: str) -> list[str]:
    """Scan every file present in the tree of a git commit/ref."""
    findings: list[str] = []
    tree_out = run_git("ls-tree", "-r", "-z", rev)
    for entry in tree_out.split(b"\x00"):
        if not entry:
            continue
        meta, path_bytes = entry.split(b"\t", 1)
        parts = meta.decode("utf-8").split()
        obj_type = parts[1]
        blob_sha = parts[2]
        if obj_type != "blob":
            continue
        rel = path_bytes.decode("utf-8", errors="replace")

        for msg in check_path(rel, is_git_object=True):
            findings.append(f"({rev[:8]}) {msg}")

        basename = os.path.basename(rel)
        _, ext = os.path.splitext(basename)
        if basename in SKIP_CONTENT_NAMES or ext.lower() in SKIP_CONTENT_EXTS:
            continue

        raw = run_git("cat-file", "blob", blob_sha)
        for msg in check_content(rel, raw):
            findings.append(f"({rev[:8]}) {msg}")

    return findings


def scan_pre_push() -> list[str]:
    findings: list[str] = []
    findings.extend(check_git_config())

    zero_sha = "0" * 40
    stdin_lines = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]

    revs_to_scan: list[str] = []
    if stdin_lines:
        for line in stdin_lines:
            parts = line.split()
            if len(parts) < 4:
                continue
            _local_ref, local_sha, _remote_ref, _remote_sha = parts[:4]
            if local_sha == zero_sha:
                # Branch deletion; nothing to scan
                continue
            revs_to_scan.append(local_sha)
    else:
        revs_to_scan.append("HEAD")

    for rev in revs_to_scan:
        findings.extend(scan_git_tree(rev))

    return findings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan repository working tree or pushed git refs for malicious code."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--working-tree",
        action="store_true",
        help="Scan the local working tree (default).",
    )
    mode.add_argument(
        "--pre-push",
        action="store_true",
        help="Git pre-push hook mode: read ref updates from stdin and scan pushed trees.",
    )
    mode.add_argument(
        "--commit",
        metavar="REV",
        help="Scan all files in the specified git commit or ref.",
    )
    args = parser.parse_args()

    if args.pre_push:
        findings = scan_pre_push()
        context = "git push"
    elif args.commit:
        findings = scan_git_tree(args.commit)
        context = f"commit {args.commit}"
    else:
        findings = scan_working_tree()
        context = "working tree"

    if findings:
        print(f"\n[SECURITY CHECK FAILED] Blocked {context} — {len(findings)} issue(s) found:\n", file=sys.stderr)
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        print(
            "\nInspect and remove the flagged files/patterns before running or pushing.\n",
            file=sys.stderr,
        )
        return 1

    print(f"[SECURITY CHECK PASSED] No malicious files or patterns found ({context}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
