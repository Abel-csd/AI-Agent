import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from backend.agent import model_store


class CustomModelTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path_patch = patch.object(model_store, "MODELS_FILE", Path(self.directory.name) / "models.json")
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.payload = dict(name="My model", endpoint="https://example.com", model="deployment",
                            api_version="2025-04-01-preview", api_key="test-secret")

    def test_add_resolve_list_and_delete(self):
        record = model_store.add_model(model_store.ModelCreate(**self.payload))
        self.assertNotIn("api_key", record)
        self.assertNotIn("test-secret", str(model_store.list_models()))
        self.assertEqual(model_store.resolve_model(record["id"])["api_key"], "test-secret")
        self.assertTrue(model_store.delete_model(record["id"]))
        self.assertIsNone(model_store.resolve_model(record["id"]))
        self.assertFalse(model_store.delete_model(record["id"]))

    def test_builtin_deletion_is_persistent_and_blocks_resolution(self):
        self.assertTrue(model_store.delete_model("cua"))
        self.assertNotIn("cua", [record["id"] for record in model_store.list_models()])
        with self.assertRaises(ValueError):
            model_store.resolve_model("cua")

    def test_duplicate_and_invalid_parameters(self):
        model_store.add_model(model_store.ModelCreate(**self.payload))
        with self.assertRaises(ValueError):
            model_store.add_model(model_store.ModelCreate(**self.payload))
        for overrides in ({"api_key": " "}, {"api_version": ""}, {"endpoint": "file:///tmp"},
                          {"cost_input_per_m": -1}, {"cost_output_per_m": float("inf")}):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                model_store.ModelCreate(**(self.payload | overrides))

    def test_custom_strategy_uses_registered_client_and_protocol(self):
        from backend.agent.model_strategy import create_model_strategy

        for protocol in ("gpt", "cua"):
            record = model_store.add_model(model_store.ModelCreate(**(
                self.payload | {"name": protocol, "protocol": protocol, "cost_output_per_m": 12}
            )))
            with patch("backend.agent.client.AsyncAzureOpenAI") as client:
                strategy = create_model_strategy(record["id"])
                client.assert_called_once_with(azure_endpoint="https://example.com",
                                               api_key="test-secret", api_version="2025-04-01-preview")
                self.assertIs(strategy.client, client.return_value)
                self.assertEqual(strategy.model, "deployment")
                self.assertEqual(strategy.cost_output_per_m, 12)
                expected_tool = "computer" if protocol == "gpt" else "computer_use_preview"
                self.assertEqual(strategy.tool_definitions[0]["type"], expected_tool)
                model_store.delete_model(record["id"])
                with self.assertRaises(ValueError):
                    create_model_strategy(record["id"])

    def test_openai_client_and_active_strategy_survive_deletion(self):
        from backend.agent.model_strategy import create_model_strategy

        record = model_store.add_model(model_store.ModelCreate(**(
            self.payload | {"provider": "openai", "api_version": ""}
        )))
        with patch("backend.agent.client.AsyncOpenAI") as client:
            strategy = create_model_strategy(record["id"])
            client.assert_called_once_with(base_url="https://example.com", api_key="test-secret")
            model_store.delete_model(record["id"])
            self.assertEqual(strategy.model, "deployment")
            self.assertIs(strategy.client, client.return_value)

    def test_edit_preserves_id_and_key_and_updates_strategy(self):
        from backend.agent.model_strategy import create_model_strategy

        record = model_store.add_model(model_store.ModelCreate(**self.payload))
        updated = model_store.update_model(record["id"], {
            "name": "Renamed", "model": "new-deployment", "endpoint": "https://new.example.com",
            "api_key": "", "reasoning_effort": "high", "cost_input_per_m": 7,
        })
        self.assertEqual(updated["id"], record["id"])
        self.assertNotIn("api_key", updated)
        self.assertEqual(model_store.resolve_model(record["id"])["api_key"], "test-secret")
        with patch("backend.agent.client.AsyncAzureOpenAI") as client:
            strategy = create_model_strategy(record["id"])
            self.assertEqual(strategy.model, "new-deployment")
            self.assertEqual(strategy.cost_input_per_m, 7)
            self.assertEqual(strategy.reasoning_param["effort"], "high")
            self.assertEqual(client.call_args.kwargs["azure_endpoint"], "https://new.example.com")
        model_store.update_model(record["id"], {"api_key": "replacement-secret"})
        self.assertEqual(model_store.resolve_model(record["id"])["api_key"], "replacement-secret")
        self.assertNotIn("replacement-secret", str(model_store.list_models()))
        with self.assertRaises(ValidationError):
            model_store.update_model(record["id"], {"cost_input_per_m": -1})
        self.assertEqual(model_store.resolve_model(record["id"])["cost_input_per_m"], 7)
        with self.assertRaises(ValueError):
            model_store.update_model(record["id"], {"name": "GPT-5.4"})
        self.assertIsNone(model_store.update_model("cua", {"name": "Changed"}))

    def test_api_redaction_and_errors(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.api.routes import router

        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            response = client.post("/api/models", json=self.payload)
            self.assertEqual(response.status_code, 201)
            self.assertNotIn("test-secret", response.text)
            model_id = response.json()["model"]["id"]
            response = client.get("/api/models")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertNotIn("api_key", response.text)
            self.assertEqual(client.post("/api/models", json=self.payload).status_code, 409)
            response = client.post("/api/models", json=self.payload | {"endpoint": "invalid"})
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("test-secret", response.text)
            response = client.patch(f"/api/models/{model_id}", json={"name": "Updated", "api_key": ""})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["model"]["name"], "Updated")
            self.assertNotIn("test-secret", response.text)
            response = client.patch(f"/api/models/{model_id}", json={"api_key": "new-secret", "endpoint": "bad"})
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("new-secret", response.text)
            self.assertEqual(client.patch(f"/api/models/{model_id}", json={"name": "GPT-5.4"}).status_code, 409)
            self.assertEqual(client.patch("/api/models/cua", json={"name": "Changed"}).status_code, 404)
            self.assertEqual(client.delete(f"/api/models/{model_id}").status_code, 200)
            self.assertEqual(client.delete(f"/api/models/{model_id}").status_code, 404)