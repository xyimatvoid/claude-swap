"""Other Claude Code profiles that are open at the same time as this one.

A profile is a config home: ``~/.claude``, or the directory a
``CLAUDE_CONFIG_DIR`` names. Someone can keep several open at once, for
example two editor windows each started with its own ``CLAUDE_CONFIG_DIR``,
and run cswap against each of them (cswap follows ``CLAUDE_CONFIG_DIR``).
They all share one backup root, so every profile switches among the same
slots.

Two profiles must not be switched onto the same slot. A switch copies the
slot's stored credential into the profile, so both would then hold one
refresh token, and once either refreshes it the other's copy is dead (the
same hazard ``_perform_switch`` warns about for session mode).

``profiles.peers`` lists the profiles that share the backup root. Every listed
profile other than the active one is a peer. An account a peer is logged in
as is held out of rotation and refused as an explicit target. A profile that
is not listed is not checked.

The identity is read from the profile's global config (``oauthAccount``),
which Claude Code rewrites on every login and cswap rewrites on every switch.
It says which account the profile is on, not whether a Claude instance is
running there, so a peer counts as long as it is logged in.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from claude_swap.paths import (
    _pick_global_config,
    get_claude_config_home,
    get_default_claude_config_home,
)
from claude_swap.settings import load_profile_settings


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def configured_profiles(backup_root: Path) -> list[Path]:
    """The config homes ``profiles.peers`` lists, ``~`` expanded, in order."""
    raw = load_profile_settings(backup_root).peers
    if not raw:
        return []
    homes: list[Path] = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            homes.append(Path(os.path.expanduser(part)))
    return homes


def peer_homes(backup_root: Path) -> list[Path]:
    """Listed profiles other than the active one (``CLAUDE_CONFIG_DIR`` or ``~/.claude``)."""
    active = get_claude_config_home()
    peers: list[Path] = []
    for home in configured_profiles(backup_root):
        if _same_dir(home, active):
            continue
        if any(_same_dir(home, seen) for seen in peers):
            continue
        peers.append(home)
    return peers


def profile_global_config(home: Path) -> Path:
    """The global config file Claude Code uses for config home ``home``.

    The default profile keeps it beside the home directory
    (``~/.claude.json``); any other profile keeps it inside its config home.
    Both honor the legacy ``.config.json`` the way ``paths`` does.
    """
    if _same_dir(home, get_default_claude_config_home()):
        base = Path.home()
    else:
        base = home
    return _pick_global_config(home / ".config.json", base / ".claude.json")


def profile_identity(home: Path) -> tuple[str, str] | None:
    """``(email, organization_uuid)`` the profile is logged in as, or None.

    None when the file is missing or unreadable or names no account. A missing
    organization reads as ``""``.
    """
    try:
        config = json.loads(profile_global_config(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(config, dict):
        return None
    account = config.get("oauthAccount")
    if not isinstance(account, dict):
        return None
    email = account.get("emailAddress") or ""
    if not email:
        return None
    return email, account.get("organizationUuid") or ""


def _same_account(email: str, org: str, other: tuple[str, str]) -> bool:
    # An unknown organization on either side matches on email alone: refusing
    # a switch that was safe costs a retry, allowing one that was not costs a
    # login.
    if email.lower() != other[0].lower():
        return False
    return not org or not other[1] or org == other[1]


def peer_holding(backup_root: Path, email: str, org: str) -> Path | None:
    """The first peer profile logged in as this account, or None."""
    for home in peer_homes(backup_root):
        identity = profile_identity(home)
        if identity is not None and _same_account(email, org, identity):
            return home
    return None
