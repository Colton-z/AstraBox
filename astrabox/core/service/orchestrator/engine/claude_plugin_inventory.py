"""Inspect Claude's installed local plugin manifests without starting the engine."""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

from astrabox.common.logger.logger_factory import get_logger
from astrabox.core.service.orchestrator.engine.claude_code_config import CLAUDE_PLUGIN_KIND
from astrabox.core.service.orchestrator.runtime.packages import template_packages
from astrabox.core.service.orchestrator.runtime.storage._plugin_cache import (
    _build_plugin_repo_cache_checkout_dir,
)
from astrabox.seams.runtime_preparation import ResolvedPackage, SessionMCPServer

logger = get_logger(__name__)

# Inspect the installed files without loading the Plugin or executing its hooks.
_INSPECT = """
import json
import subprocess
import sys
from pathlib import Path

TOOL_HOOKS = {"PreToolUse", "PostToolUse", "PostToolUseFailure"}

def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "safe.directory=" + str(root), "-C", str(root), *args],
        stderr=subprocess.DEVNULL, text=True, timeout=10,
    ).strip()

def local_path(root, value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{value!r}: non-local plugin path")
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{value!r}: symlink in plugin declaration")
    return current

def read_object(root, field):
    path = local_path(root, field)
    if not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError(f"{field}: expected a bounded JSON file")
    try:
        with path.open("rb") as handle:
            value = json.loads(handle.read(1024 * 1024 + 1))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError(f"{field}: invalid JSON") from None
    if not isinstance(value, dict):
        raise ValueError(f"{field}: expected a JSON object")
    return value

def mcp_map(value, field, *, file=False):
    if file and "mcpServers" in value:
        if any(name not in {"mcpServers", "_comment", "_note"} or
               (name != "mcpServers" and not isinstance(entry, str)) for name, entry in value.items()):
            raise ValueError(f"{field}: expected mcpServers with only text _comment or _note siblings")
        value = value["mcpServers"]
    if not isinstance(value, dict) or any(not isinstance(server, dict) for server in value.values()):
        raise ValueError(f"{field}: expected MCP server objects keyed by name")
    return value

def hook_events(events, field):
    if not isinstance(events, dict) or any(not isinstance(matchers, list) for matchers in events.values()):
        raise ValueError(f"{field}: expected hook event lists")
    for event in sorted(events.keys() - TOOL_HOOKS):
        raise ValueError(f"{field}.{event}: hook requires Session-bound initialization")

def hook_file(root, field):
    hook_events(read_object(root, field).get("hooks"), f"{field}.hooks")

def plugin_names(root):
    manifest_field = ".claude-plugin/plugin.json"
    has_manifest = local_path(root, manifest_field).exists()
    manifest = read_object(root, manifest_field) if has_manifest else {}
    for field in ("dependencies", "experimental"):
        if manifest.get(field):
            raise ValueError(f"{manifest_field}.{field}: dynamically loaded Plugin component")
    if local_path(root, "hooks/hooks.json").exists():
        hook_file(root, "hooks/hooks.json")
    hooks = manifest.get("hooks", [])
    for item in hooks if isinstance(hooks, list) else [hooks]:
        if isinstance(item, str) and item.startswith("./") and item.endswith(".json"):
            hook_file(root, item)
        else:
            hook_events(item, f"{manifest_field}.hooks")
    names = set()
    if local_path(root, ".mcp.json").exists():
        names.update(mcp_map(read_object(root, ".mcp.json"), ".mcp.json", file=True))
    mcp_field = f"{manifest_field}.mcpServers"
    declared = manifest.get("mcpServers", {})
    for item in declared if isinstance(declared, list) else [declared]:
        if isinstance(item, str) and item.startswith("./") and item.endswith(".json"):
            names.update(mcp_map(read_object(root, item), item, file=True))
        elif isinstance(item, dict):
            names.update(mcp_map(item, mcp_field))
        else:
            raise ValueError(f"{mcp_field}: unresolved MCP declaration")
    # --plugin-dir uses the supplied directory name when the manifest is absent.
    plugin = manifest.get("name") if has_manifest else root.name
    if names and (not isinstance(plugin, str) or not plugin.strip()):
        raise ValueError(f"{manifest_field}.name: missing native Plugin name")
    return [{"plugin": plugin, "name": name} for name in sorted(names)]

def checkout_commit(item):
    root = Path(item["checkout"])
    if root.is_symlink():
        raise ValueError("checkout is a symlink")
    commit = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if item["sha"] and commit != item["sha"]:
        raise ValueError("checkout is not the declared immutable commit")
    if git(root, "status", "--porcelain", "--untracked-files=all", "--ignored=matching"):
        raise ValueError("plugin checkout has local changes")
    return commit

def inspect(items):
    packages = []
    for item in items:
        path = "."
        try:
            commit = checkout_commit(item)
            servers = []
            for path in item["paths"]:
                servers.extend(plugin_names(local_path(Path(item["checkout"]), path)))
        except (OSError, subprocess.SubprocessError) as exc:
            return {"package": item["index"], "path": path, "reason": f"checkout read failed: {type(exc).__name__}"}
        except ValueError as exc:
            return {"package": item["index"], "path": path, "reason": str(exc)}
        packages.append({"index": item["index"], "commit": commit, "mcp_servers": servers})
    return packages

print(json.dumps(inspect(json.loads(sys.argv[1]))))
"""


async def inspect_prepared_plugins(sandbox: Any, template: Any) -> tuple[ResolvedPackage, ...] | None:
    """Return each clean checkout's commit and native MCP names."""
    options = getattr(template, "engine_options", None) or {}
    sdk_options = options.get("sdk_options") or {}
    if getattr(template, "default_repo", None) or sdk_options.get("plugins") or sdk_options.get("settings"):
        return None
    extra_args = sdk_options.get("extra_args") or {}
    if "plugin-dir" in extra_args or "plugin-url" in extra_args:
        return None
    declared = []
    for index, package in enumerate(template_packages(template)):
        commit = str(package.get("sha") or "").lower()
        if package["kind"] != CLAUDE_PLUGIN_KIND or (commit and not re.fullmatch(r"[0-9a-f]{40}", commit)):
            return None
        declared.append({
            "index": index, "sha": commit, "paths": package["paths"],
            "checkout": _build_plugin_repo_cache_checkout_dir(index, package),
        })
    if not declared:
        return None
    result = await sandbox.commands.run(
        f"python3 -c {shlex.quote(_INSPECT)} {shlex.quote(json.dumps(declared))}", timeout=30,
    )
    if result.exit_code != 0:
        logger.warning("Claude Plugin inventory command failed: sandbox=%s exit=%s", sandbox.sandbox_id, result.exit_code)
        return None
    try:
        rows = json.loads(result.stdout)
        if isinstance(rows, dict):
            logger.info(
                "Claude Plugin inventory unavailable: sandbox=%s package=%s path=%r reason=%r",
                sandbox.sandbox_id, rows["package"], rows["path"], str(rows["reason"])[:400],
            )
            return None
        packages = tuple(ResolvedPackage(
            index=row["index"], commit=row["commit"],
            mcp_servers=tuple(SessionMCPServer(**ref) for ref in row["mcp_servers"]),
        ) for row in rows)
    except (KeyError, TypeError, ValueError):
        logger.warning("Claude Plugin inventory returned an invalid result: sandbox=%s", sandbox.sandbox_id)
        return None
    names = [ref for package in packages for ref in package.mcp_servers]
    if len(set(names)) != len(names):
        return None
    return packages
