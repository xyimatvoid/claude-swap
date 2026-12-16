"""Peer profiles: an account live in another listed profile is not a switch target."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from claude_swap.exceptions import SwitchError
from claude_swap.models import Platform
from claude_swap.paths import get_backup_root
from claude_swap.peers import peer_holding, peer_homes, profile_identity
from claude_swap.settings import (
    ProfileSettings,
    load_profile_settings,
    set_setting,
    settings_path,
)
from claude_swap.switcher import ClaudeAccountSwitcher


def _setup(temp_home: Path) -> ClaudeAccountSwitcher:
    s = ClaudeAccountSwitcher()
    s.platform = Platform.LINUX
    s._setup_directories()
    s._init_sequence_file()
    return s


def _seed(s: ClaudeAccountSwitcher, num: int, email: str, org: str = "") -> None:
    """Add a fully switchable slot (creds + config backups present)."""
    s._write_account_credentials(
        str(num),
        email,
        json.dumps({"claudeAiOauth": {
            "accessToken": f"sk-{num}", "refreshToken": f"rt-{num}"}}),
    )
    s._write_account_config(
        str(num),
        email,
        json.dumps({"oauthAccount": {
            "emailAddress": email, "accountUuid": f"uuid-{num}",
            "organizationUuid": org}}),
    )
    data = s._get_sequence_data() or {
        "activeAccountNumber": None, "lastUpdated": "",
        "sequence": [], "accounts": {},
    }
    data["accounts"][str(num)] = {
        "email": email, "uuid": f"uuid-{num}",
        "organizationUuid": org, "organizationName": "",
        "added": "2024-01-01T00:00:00Z",
    }
    if num not in data["sequence"]:
        data["sequence"].append(num)
        data["sequence"].sort()
    if data["activeAccountNumber"] is None:
        data["activeAccountNumber"] = num
    s._write_json(s.sequence_file, data)


def _make_live(temp_home: Path, email: str, num: int) -> None:
    """Point the default profile's live login at a seeded account."""
    (temp_home / ".claude" / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {
            "accessToken": f"sk-live-{num}", "refreshToken": f"rt-live-{num}"}})
    )
    (temp_home / ".claude.json").write_text(json.dumps({
        "oauthAccount": {"emailAddress": email, "accountUuid": f"uuid-{num}"}
    }))


def _peer(temp_home: Path, email: str | None, org: str = "") -> Path:
    """A second profile at ~/.claude-2, logged in as ``email`` (None: no login)."""
    home = temp_home / ".claude-2"
    home.mkdir(exist_ok=True)
    config = {}
    if email is not None:
        config["oauthAccount"] = {"emailAddress": email, "organizationUuid": org}
    (home / ".claude.json").write_text(json.dumps(config))
    return home


def _list_peers(*homes: str) -> None:
    set_setting(get_backup_root(), "profiles.peers", ",".join(homes))


# -- settings ---------------------------------------------------------------


def test_peers_default_is_unset(temp_home):
    assert load_profile_settings(get_backup_root()) == ProfileSettings()


def test_peers_round_trip_through_config_set(temp_home):
    _list_peers("~/.claude", "~/.claude-2")
    assert load_profile_settings(get_backup_root()).peers == "~/.claude,~/.claude-2"


def test_non_string_peers_is_ignored(temp_home):
    path = settings_path(get_backup_root())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schemaVersion": 1, "profiles": {"peers": 3}}))
    assert load_profile_settings(get_backup_root()).peers is None


# -- peers module -----------------------------------------------------------


def test_peer_homes_leave_out_the_active_profile(temp_home):
    _peer(temp_home, "b@example.com")
    _list_peers("~/.claude", "~/.claude-2")

    assert peer_homes(get_backup_root()) == [temp_home / ".claude-2"]
    with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(temp_home / ".claude-2")}):
        assert peer_homes(get_backup_root()) == [temp_home / ".claude"]


def test_profile_identity_reads_each_profiles_own_global_config(temp_home):
    _make_live(temp_home, "a@example.com", 1)
    _peer(temp_home, "b@example.com", "org-b")

    assert profile_identity(temp_home / ".claude") == ("a@example.com", "")
    assert profile_identity(temp_home / ".claude-2") == ("b@example.com", "org-b")
    assert profile_identity(temp_home / "missing") is None


def test_peer_holding_matches_org_when_both_sides_know_it(temp_home):
    _peer(temp_home, "b@example.com", "org-1")
    _list_peers("~/.claude", "~/.claude-2")
    root = get_backup_root()

    assert peer_holding(root, "b@example.com", "org-1") == temp_home / ".claude-2"
    assert peer_holding(root, "B@example.com", "") == temp_home / ".claude-2"
    assert peer_holding(root, "b@example.com", "org-2") is None
    assert peer_holding(root, "c@example.com", "org-1") is None


def test_logged_out_peer_holds_nothing(temp_home):
    _peer(temp_home, None)
    _list_peers("~/.claude", "~/.claude-2")
    assert peer_holding(get_backup_root(), "b@example.com", "") is None


# -- switching --------------------------------------------------------------


def test_switchable_accounts_leave_out_a_peer_held_slot(temp_home):
    s = _setup(temp_home)
    for num, email in ((1, "a@example.com"), (2, "b@example.com"), (3, "c@example.com")):
        _seed(s, num, email)
    _peer(temp_home, "b@example.com")
    _list_peers("~/.claude", "~/.claude-2")

    assert s.switchable_account_numbers() == ["1", "3"]


def test_unlisted_profile_is_not_checked(temp_home):
    s = _setup(temp_home)
    for num, email in ((1, "a@example.com"), (2, "b@example.com")):
        _seed(s, num, email)
    _peer(temp_home, "b@example.com")

    assert s.switchable_account_numbers() == ["1", "2"]


def test_rotation_skips_a_peer_held_slot(temp_home, capsys):
    s = _setup(temp_home)
    for num, email in ((1, "a@example.com"), (2, "b@example.com"), (3, "c@example.com")):
        _seed(s, num, email)
    _make_live(temp_home, "a@example.com", 1)
    peer = _peer(temp_home, "b@example.com")
    _list_peers("~/.claude", "~/.claude-2")
    capsys.readouterr()

    with patch.object(s, "list_accounts"):
        s.switch()

    assert f"Skipping Account-2 (live in {peer})" in capsys.readouterr().out
    assert s._get_sequence_data()["activeAccountNumber"] == 3
    assert json.loads((temp_home / ".claude.json").read_text())[
        "oauthAccount"]["emailAddress"] == "c@example.com"


def test_switch_to_a_peer_held_slot_is_refused(temp_home):
    s = _setup(temp_home)
    for num, email in ((1, "a@example.com"), (2, "b@example.com")):
        _seed(s, num, email)
    _make_live(temp_home, "a@example.com", 1)
    _peer(temp_home, "b@example.com")
    _list_peers("~/.claude", "~/.claude-2")
    before = (temp_home / ".claude" / ".credentials.json").read_text()

    with pytest.raises(SwitchError, match="another profile"):
        s.switch_to("2")

    assert (temp_home / ".claude" / ".credentials.json").read_text() == before
    assert json.loads((temp_home / ".claude.json").read_text())[
        "oauthAccount"]["emailAddress"] == "a@example.com"


def test_switch_to_works_once_the_peer_moves_away(temp_home):
    s = _setup(temp_home)
    for num, email in ((1, "a@example.com"), (2, "b@example.com"), (3, "c@example.com")):
        _seed(s, num, email)
    _make_live(temp_home, "a@example.com", 1)
    _peer(temp_home, "c@example.com")
    _list_peers("~/.claude", "~/.claude-2")

    with patch.object(s, "list_accounts"):
        s.switch_to("2")

    assert json.loads((temp_home / ".claude.json").read_text())[
        "oauthAccount"]["emailAddress"] == "b@example.com"
