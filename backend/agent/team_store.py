"""Lightweight JSON persistence for teams that share this agent instance."""

import json
import os
from datetime import datetime, timezone
from uuid import uuid4


DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data")
TEAMS_FILE = os.path.join(DATA_DIR, "teams.json")
DEFAULT_TEAM_ID = "shared"
DEFAULT_TEAM_NAME = "Shared test cases"


def _ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def _load_teams() -> list[dict]:
    _ensure_data_dir()
    if not os.path.exists(TEAMS_FILE):
        return []
    try:
        with open(TEAMS_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_teams(teams: list[dict]) -> None:
    _ensure_data_dir()
    with open(TEAMS_FILE, "w", encoding="utf-8") as file:
        json.dump(teams, file, ensure_ascii=False, indent=2)


def list_teams() -> list[dict]:
    """Return all teams, creating the shared legacy team on first use."""
    teams = _load_teams()
    if not any(team.get("team_id") == DEFAULT_TEAM_ID for team in teams):
        teams.insert(0, {
            "team_id": DEFAULT_TEAM_ID,
            "name": DEFAULT_TEAM_NAME,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "is_default": True,
        })
        _save_teams(teams)
    return teams


def create_team(name: str) -> dict:
    """Create a team with a unique, human-readable name."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Team name cannot be empty")

    teams = list_teams()
    if any(team.get("name", "").casefold() == cleaned_name.casefold() for team in teams):
        raise ValueError("A team with this name already exists")

    team = {
        "team_id": uuid4().hex,
        "name": cleaned_name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "is_default": False,
    }
    teams.append(team)
    _save_teams(teams)
    return team


def update_team(team_id: str, name: str) -> dict | None:
    """Rename a team while preserving its identifier and test-case ownership."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Team name cannot be empty")

    teams = list_teams()
    team = next((item for item in teams if item.get("team_id") == team_id), None)
    if team is None:
        return None
    if any(
        item.get("team_id") != team_id
        and item.get("name", "").casefold() == cleaned_name.casefold()
        for item in teams
    ):
        raise ValueError("A team with this name already exists")

    team["name"] = cleaned_name
    team["updated_at"] = datetime.now(timezone.utc).isoformat()
    _save_teams(teams)
    return team


def delete_team(team_id: str) -> bool:
    """Delete a non-default team. The shared default team is always retained."""
    if team_id == DEFAULT_TEAM_ID:
        raise ValueError("The shared default team cannot be deleted")

    teams = list_teams()
    filtered_teams = [team for team in teams if team.get("team_id") != team_id]
    if len(filtered_teams) == len(teams):
        return False
    _save_teams(filtered_teams)
    return True


def team_exists(team_id: str) -> bool:
    return any(team.get("team_id") == team_id for team in list_teams())
