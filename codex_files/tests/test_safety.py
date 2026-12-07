"""Offline regression tests. Never import main, read .env or open lessons.json."""
import ast
import asyncio
import uuid
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiogram import Dispatcher, F
from aiogram.fsm.storage.memory import SimpleEventIsolation


SOURCE = Path(__file__).resolve().parents[2] / "main.py"


def load_saving_function():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))
    function = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == "finish_add_lesson")
    clock = Mock()
    clock.fromisoformat = datetime.fromisoformat
    clock.now.return_value = datetime(2030, 1, 10, 12, 0)
    namespace = {
        "datetime": clock, "Message": object, "FSMContext": object,
        "AddLesson": SimpleNamespace(date="new_date"),
        "storage": SimpleNamespace(add_lesson=Mock(return_value=1)),
        "asyncio": asyncio, "uuid": uuid,
    }
    # Execute only this function definition; no module startup or configuration.
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace


class SavingSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load_saving_function()
        self.data = {"student": "Test", "subject": "Math", "date": "2030-01-10",
                     "time": "13:00", "duration": 60, "operation_id": "test-operation"}
        self.state = SimpleNamespace(get_data=AsyncMock(side_effect=lambda: dict(self.data)),
                                     set_state=AsyncMock(), clear=AsyncMock(side_effect=self.data.clear))
        self.message = SimpleNamespace(from_user=SimpleNamespace(id=101), answer=AsyncMock())

    async def save(self):
        await self.ns["finish_add_lesson"](self.message, self.state)

    async def test_future_lesson_saved_and_state_cleared(self):
        await self.save()
        self.ns["storage"].add_lesson.assert_called_once()
        args = self.ns["storage"].add_lesson.call_args.args
        self.assertEqual((args[0], args[1]['student'], args[2]), (101, "Test", "test-operation"))
        self.state.clear.assert_awaited_once()

    async def test_elapsed_start_rejected_before_storage_access(self):
        self.data["time"] = "11:59"
        await self.save()
        self.ns["storage"].add_lesson.assert_not_called()
        self.state.set_state.assert_awaited_once_with("new_date")

    async def test_start_exactly_now_rejected(self):
        self.data["time"] = "12:00"
        await self.save()
        self.ns["storage"].add_lesson.assert_not_called()

    async def test_delivery_failure_cannot_repeat_saved_lesson(self):
        self.message.answer.side_effect = ConnectionError("simulated Telegram failure")
        with self.assertRaises(ConnectionError):
            await self.save()
        self.assertEqual(self.data, {})
        await self.save()
        self.ns["storage"].add_lesson.assert_called_once()

    async def test_storage_failure_keeps_dialogue_for_retry(self):
        self.ns["storage"].add_lesson.side_effect = OSError("simulated disk failure")
        with self.assertRaises(OSError):
            await self.save()
        self.state.clear.assert_not_awaited()
        self.message.answer.assert_not_awaited()


class DispatcherSafetyTests(unittest.TestCase):
    def test_actual_dispatcher_configuration(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))
        nodes = []
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "dp" for t in node.targets):
                nodes.append(node)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                if ast.unparse(node.value.func) == "dp.message.filter":
                    nodes.append(node)
        namespace = {"Dispatcher": Dispatcher, "F": F, "SimpleEventIsolation": SimpleEventIsolation}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), namespace)
        dp = namespace["dp"]
        self.assertIsInstance(dp.fsm.events_isolation, SimpleEventIsolation)
        filters = dp.message._handler.filters
        self.assertTrue(filters)
        rule = filters[0].magic
        for chat_type in ("private", "group", "supergroup", "channel"):
            message = SimpleNamespace(chat=SimpleNamespace(type=chat_type))
            self.assertEqual(bool(rule.resolve(message)), chat_type == "private")


if __name__ == "__main__":
    unittest.main()
