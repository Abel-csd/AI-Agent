import asyncio
import unittest

from backend.agent.remote_desktop import RemoteWorker, RemoteWorkerRegistry


class RemoteWorkerBusyStateTests(unittest.TestCase):
    def test_list_workers_exposes_task_lease_without_owner_id(self):
        async def scenario():
            registry = RemoteWorkerRegistry()
            worker = RemoteWorker(
                worker_id="machine-a",
                name="Machine A",
                websocket=object(),
                display_width=1920,
                display_height=1080,
            )
            await registry.register(worker)

            available = (await registry.list_workers())[0]
            self.assertFalse(available["busy"])
            self.assertEqual(available["status"], "free")
            self.assertIsNone(available["control_mode"])

            self.assertTrue(await registry.acquire_control(
                "machine-a", "agent:controller-id:machine-a"
            ))
            occupied = (await registry.list_workers())[0]
            self.assertTrue(occupied["busy"])
            self.assertEqual(occupied["status"], "running")
            self.assertEqual(occupied["control_mode"], "task")
            self.assertNotIn("control_owner", occupied)

            await registry.release_control("machine-a", "agent:controller-id:machine-a")
            released = (await registry.list_workers())[0]
            self.assertFalse(released["busy"])
            self.assertEqual(released["status"], "free")

            self.assertTrue(await registry.acquire_control("machine-a", "controller-id"))
            manually_controlled = (await registry.list_workers())[0]
            self.assertTrue(manually_controlled["busy"])
            self.assertEqual(manually_controlled["status"], "busy")
            self.assertEqual(manually_controlled["control_mode"], "manual")

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()