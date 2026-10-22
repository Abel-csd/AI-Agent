"""Persistent model registrations; credentials never appear in public records."""

import json
import os
from pathlib import Path
from threading import RLock
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


MODELS_FILE = Path(__file__).resolve().parents[2] / "data" / "models.json"
BUILTIN_MODELS = {
    "gpt5.6terra": "GPT-5.6 Terra",
    "cua": "CUA (computer-use-preview)",
    "gpt54": "GPT-5.4",
    "gpt5.6luna": "GPT-5.6 Luna",
    "gpt5.6sol": "GPT-5.6 Sol",
    "gpt6astra": "GPT-6 Astra",
}
_lock = RLock()


class ModelCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    provider: Literal["azure", "openai"] = "azure"
    protocol: Literal["gpt", "cua"] = "gpt"
    endpoint: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    api_version: str = Field(default="", max_length=100)
    api_key: SecretStr
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"] = "medium"
    cost_input_per_m: float = Field(default=0, ge=0, allow_inf_nan=False)
    cost_cached_input_per_m: float = Field(default=0, ge=0, allow_inf_nan=False)
    cost_cache_write_per_m: float = Field(default=0, ge=0, allow_inf_nan=False)
    cost_output_per_m: float = Field(default=0, ge=0, allow_inf_nan=False)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("Endpoint must be an HTTP or HTTPS URL")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("Endpoint cannot contain credentials, query parameters or fragments")
        return value.rstrip("/")

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("Key is required")
        return SecretStr(value.get_secret_value().strip())

    @model_validator(mode="after")
    def validate_version(self):
        if self.provider == "azure" and not self.api_version:
            raise ValueError("API Version is required for Azure OpenAI")
        return self


def _load() -> dict:
    if not MODELS_FILE.exists():
        return {"models": [], "deleted_builtin_ids": []}
    return json.loads(MODELS_FILE.read_text(encoding="utf-8"))


def _save(data: dict) -> None:
    MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = MODELS_FILE.with_suffix(".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as file:
            os.chmod(temporary, 0o600)
            json.dump(data, file, ensure_ascii=False, indent=2)
        temporary.replace(MODELS_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def _public(record: dict) -> dict:
    return {key: value for key, value in record.items() if key != "api_key"}


def list_models() -> list[dict]:
    with _lock:
        data = _load()
        return [
            {"id": model_id, "name": name, "builtin": True}
            for model_id, name in BUILTIN_MODELS.items()
            if model_id not in data["deleted_builtin_ids"]
        ] + [_public(record) for record in data["models"]]


def add_model(payload: ModelCreate) -> dict:
    with _lock:
        if any(record["name"].casefold() == payload.name.casefold() for record in list_models()):
            raise ValueError("A model with this name already exists")
        data = _load()
        record = payload.model_dump(exclude={"api_key"})
        record.update(id=f"custom-{uuid4().hex}", builtin=False,
                      api_key=payload.api_key.get_secret_value())
        data["models"].append(record)
        _save(data)
        return _public(record)


def update_model(model_id: str, changes: dict) -> dict | None:
    with _lock:
        data = _load()
        record = next((item for item in data["models"] if item["id"] == model_id), None)
        if record is None:
            return None
        if not isinstance(changes, dict) or set(changes) - set(ModelCreate.model_fields):
            raise ValueError("Invalid model parameters")
        values = {key: value for key, value in record.items() if key in ModelCreate.model_fields}
        values.update(changes)
        if not changes.get("api_key"):
            values["api_key"] = record["api_key"]
        payload = ModelCreate.model_validate(values)
        if any(item["id"] != model_id and item["name"].casefold() == payload.name.casefold()
               for item in list_models()):
            raise ValueError("A model with this name already exists")
        record.update(payload.model_dump(exclude={"api_key"}))
        record["api_key"] = payload.api_key.get_secret_value()
        _save(data)
        return _public(record)


def delete_model(model_id: str) -> bool:
    with _lock:
        data = _load()
        if model_id in BUILTIN_MODELS and model_id not in data["deleted_builtin_ids"]:
            data["deleted_builtin_ids"].append(model_id)
        else:
            remaining = [record for record in data["models"] if record["id"] != model_id]
            if len(remaining) == len(data["models"]):
                return False
            data["models"] = remaining
        _save(data)
        return True


def resolve_model(model_id: str) -> dict | None:
    with _lock:
        data = _load()
        if model_id in data["deleted_builtin_ids"]:
            raise ValueError("This model has been deleted")
        for record in data["models"]:
            if record["id"] == model_id:
                return record.copy()
        return None