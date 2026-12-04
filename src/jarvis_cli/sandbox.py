"""Platform command sandbox and explicit filesystem/network policy."""

from __future__ import annotations

from jarvis_cli import config as jarvis_config

import os
from dataclasses import dataclass
from pathlib import Path
import platform
import re
import shutil
from urllib.parse import urlparse

from jarvis_core import SandboxRequirements

from .workspace_trust import is_workspace_trusted

try:
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib


@dataclass(frozen=True)
class SandboxPolicy:
    mode: str = "auto"
    network: str = "deny"
    allowed_hosts: tuple[str, ...] = ()
    readonly_paths: tuple[str, ...] = ()
    writable_paths: tuple[str, ...] = ()

    @classmethod
    def load(cls, workspace: str | Path) -> "SandboxPolicy":
        root = Path(workspace).resolve()
        path = root / ".jarvis" / "sandbox.toml"
        data: dict = {}
        # CLI-6: project sandbox policy is executable configuration. A
        # hostile repository must not be able to switch isolation off by
        # committing `<workspace>/.jarvis/sandbox.toml`, so the file is
        # only honored for trusted workspaces — exactly like project
        # hooks.toml — and it participates in the trust digest, so
        # committing it invalidates an existing trust grant.
        # `JARVIS_SANDBOX` / `JARVIS_NETWORK` remain the operator's own
        # controls and keep working in untrusted workspaces.
        if path.is_file() and is_workspace_trusted(root):
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        sandbox = data.get("sandbox", {}) if isinstance(data, dict) else {}
        network = sandbox.get("network", {}) if isinstance(sandbox, dict) else {}
        filesystem = sandbox.get("filesystem", {}) if isinstance(sandbox, dict) else {}
        mode = jarvis_config.getenv(
            "JARVIS_SANDBOX", str(sandbox.get("mode", "auto"))
        ).lower()
        network_mode = jarvis_config.getenv(
            "JARVIS_NETWORK", str(network.get("mode", "deny"))
        ).lower()
        hosts = network.get("allow", [])
        if mode not in {"auto", "required", "off", "permissive", "false", "0"}:
            raise ValueError("sandbox mode must be auto, required, permissive, or off")
        if network_mode not in {"deny", "allow", "allowlist"}:
            raise ValueError("sandbox network mode must be deny, allow, or allowlist")
        return cls(
            mode=mode,
            network=network_mode,
            allowed_hosts=tuple(
                str(host).casefold() for host in hosts if str(host).strip()
            ),
            readonly_paths=tuple(str(item) for item in filesystem.get("readonly", [])),
            writable_paths=tuple(str(item) for item in filesystem.get("writable", [])),
        )

    def validate_network_args(self, argv: list[str]) -> None:
        """Reject obvious forbidden URLs in addition to OS-level isolation."""
        hosts: set[str] = set()
        for value in argv:
            for match in re.findall(r"https?://[^\s'\"]+", value):
                host = urlparse(match).hostname
                if host:
                    hosts.add(host.casefold())
        if not hosts or self.network == "allow":
            return
        if self.network == "deny":
            raise PermissionError("Network access is denied by Jarvis sandbox policy")
        denied = [
            host
            for host in hosts
            if host not in self.allowed_hosts
            and not any(host.endswith("." + allowed) for allowed in self.allowed_hosts)
        ]
        if denied:
            raise PermissionError(
                "Network host is not allowlisted: " + ", ".join(sorted(denied))
            )


def _core_requirements(policy: SandboxPolicy) -> SandboxRequirements:
    """Translate local policy into the shared Core isolation semantics."""
    requirements = SandboxRequirements(
        network="allow" if policy.network == "allow" else "deny",
        workspace_read_only=bool(policy.readonly_paths) and not policy.writable_paths,
        non_root=True,
    )
    requirements.validate()
    return requirements


def _linux_bwrap(policy: SandboxPolicy, root: str, argv: list[str]) -> list[str] | None:
    if not shutil.which("bwrap"):
        return None
    command = [
        "bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    if policy.network in {"deny", "allowlist"}:
        command.append("--unshare-net")
    command.extend(
        [
            "--ro-bind",
            "/",
            "/",
            "--bind",
            root,
            root,
            "--chdir",
            root,
            "--proc",
            "/proc",
            "--dev",
            "/dev",
        ]
    )
    for item in policy.readonly_paths:
        resolved = str(
            (
                Path(item).expanduser()
                if Path(item).is_absolute()
                else Path(root) / item
            ).resolve()
        )
        if Path(resolved).exists():
            command.extend(["--ro-bind", resolved, resolved])
    for item in policy.writable_paths:
        resolved = str(
            (
                Path(item).expanduser()
                if Path(item).is_absolute()
                else Path(root) / item
            ).resolve()
        )
        if Path(resolved).exists():
            command.extend(["--bind", resolved, resolved])
    return [*command, *argv]


def _macos_sandbox(
    policy: SandboxPolicy, root: str, argv: list[str]
) -> list[str] | None:
    if not shutil.which("sandbox-exec"):
        return None
    network_rule = (
        "(allow network*)" if policy.network == "allow" else "(deny network*)"
    )
    escaped_root = root.replace('"', '\\"')
    profile = (
        "(version 1) (deny default) (allow process*) (allow file-read*) "
        + f'{network_rule} (allow file-write* (subpath "{escaped_root}"))'
    )
    return ["sandbox-exec", "-p", profile, *argv]


def sandbox_command(
    argv: list[str], workspace: str | Path, *, purpose: str = "command"
) -> list[str]:
    """Return an OS-isolated command or fail closed for unenforceable policy."""
    policy = SandboxPolicy.load(workspace)
    _core_requirements(policy)
    policy.validate_network_args(argv)
    if policy.mode in {"off", "false", "0", "permissive"}:
        return argv

    if policy.network == "allowlist":
        # Bubblewrap and the macOS sandbox can only allow or deny networking
        # wholesale; neither can filter by host behind the sandbox. Treating
        # "allowlist" as "deny" silently broke every allowlisted command while
        # looking like a working policy, so fail loudly instead (P07).
        raise RuntimeError(
            "Jarvis cannot enforce a host allowlist at the OS sandbox level: "
            "the sandbox can only allow or deny networking wholesale. Use "
            "JARVIS_NETWORK=deny (URL-level checks still apply), "
            "JARVIS_NETWORK=allow, or explicitly set JARVIS_SANDBOX=permissive "
            "if unrestricted networking is acceptable."
        )

    root = str(Path(workspace).resolve())
    system = platform.system().lower()
    sandboxed: list[str] | None = None
    if system == "linux":
        sandboxed = _linux_bwrap(policy, root, argv)
    elif system == "darwin":
        sandboxed = _macos_sandbox(policy, root, argv)
    elif system == "windows":
        sandboxed = None

    if sandboxed is not None:
        return sandboxed

    if policy.mode == "required" or policy.network in {"deny", "allowlist"}:
        platform_name = platform.system() or "this platform"
        raise RuntimeError(
            f"Jarvis cannot enforce the configured sandbox/network policy on {platform_name}. "
            "Install bubblewrap on Linux, use a supported macOS sandbox, or explicitly set "
            "JARVIS_SANDBOX=permissive/off only if unrestricted process networking is acceptable."
        )
    return argv
