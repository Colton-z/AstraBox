#!/usr/bin/env python3
"""Fail if commercial/Cloud-only files or strings enter the open-source tree."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN_PATH_PREFIXES = (
    "examples/beta-templates/",
    "website/src/pages/cloud.tsx",
    "website/src/pages/cloud.module.css",
    "website/src/data/cloudConfig.ts",
    "astrabox_cloud/",
    "frontend/src/components/CloudPageHost.tsx",
    "frontend/src/settings/CloudExtensionPanel.tsx",
    "frontend/src/routes/account.tsx",
    "frontend/src/routes/admin.ops.tsx",
    "frontend/src/routes/billing.tsx",
    "frontend/src/routes/connect-chatgpt.tsx",
    "frontend/src/routes/forgot-password.tsx",
    "frontend/src/routes/legal.$.tsx",
    "frontend/src/routes/legal.index.tsx",
    "frontend/src/routes/models.tsx",
    "frontend/src/routes/redeem.tsx",
    "frontend/src/routes/reset-password.tsx",
    "frontend/src/routes/signup.tsx",
    "frontend/src/routes/support.tsx",
    "frontend/src/routes/usage.tsx",
)

FORBIDDEN_PATTERNS = (
    re.compile(r"cloud\.astrabox\.ai", re.IGNORECASE),
    re.compile(r"auth\.cloud\.astrabox\.ai", re.IGNORECASE),
    re.compile(r"dvbgvqqbis0kx\.cloudfront\.net", re.IGNORECASE),
    re.compile(r"astrabox-cloud-server", re.IGNORECASE),
    re.compile(r"token[- ]?pass", re.IGNORECASE),
    re.compile(r"ccode\.dev", re.IGNORECASE),
    re.compile(r"opendesign", re.IGNORECASE),
    re.compile(r"routerplus", re.IGNORECASE),
    re.compile(r"\bAlipay\b(?!\.com)", re.IGNORECASE),
    re.compile(r"WeChat Pay", re.IGNORECASE),
    re.compile(r"支付宝|微信支付"),
)

SELF_REL = "scripts/checks/no_commercial_leak.py"
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg", ".woff", ".woff2",
    ".ttf", ".otf", ".pdf", ".zip", ".gz", ".br", ".lock", ".rive",
}


def main() -> int:
    repo_root = Path(
        subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
    )
    files = subprocess.check_output(["git", "ls-files"], cwd=repo_root, text=True).splitlines()

    violations: list[str] = []
    for rel in files:
        if rel == SELF_REL:
            continue
        for prefix in FORBIDDEN_PATH_PREFIXES:
            if rel == prefix or rel.startswith(prefix):
                violations.append(f"PATH {rel} matches forbidden prefix {prefix}")
                break

        path = repo_root / rel
        if not path.is_file() or path.suffix.lower() in BINARY_EXTS or rel.endswith("package-lock.json"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pat in FORBIDDEN_PATTERNS:
                if pat.search(line):
                    violations.append(f"CONTENT {rel}:{lineno} matched /{pat.pattern}/")

    if violations:
        print("Commercial leak guard FAILED:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"Commercial leak guard PASSED ({len(files)} tracked files checked).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
