"""Проверки автоматического чтения и полной записи конфигурации VE8T."""

import asyncio
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from dark_pro_widgets.widgets.composite.settings_group import SettingsGroup
from dark_pro_widgets.widgets.controls.buttons import PrimaryButton
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication
from pymodbus.pdu import ExceptionResponse
from pymodbus.register_read_message import ReadHoldingRegistersResponse
from pymodbus.register_write_message import WriteMultipleRegistersResponse

from app.plugins.connection.connection_bar import ConnectionBar
from app.src.components.modbus.command_interface import ModbusCMCommand, ModbusCMCommand_ve8t
from app.widgets.settings.cfg_params import CfgParams


def config_words(trigger, hh, pwm, voltage, mpp_id, interval, pwm_max):
    raw = struct.pack("<34H6f2H3f", 0x0FF1, trigger, *hh, *pwm, *voltage, mpp_id, interval, *pwm_max)
    return list(struct.unpack(">54H", raw))


class Connection(QObject):
    coroutine_finished = pyqtSignal()
    settingsChanged = pyqtSignal(object)
    disconnected = pyqtSignal()
    bind_device = ConnectionBar.bind_device

    command = None

    def get_commands_interface(self):
        return self.command, None


class CfgParamsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    async def asyncSetUp(self):
        self.initial = config_words(40, range(100, 132), (1.25, 2.5, 3.75), (31.5, 41.5, 51.5), 14, 720, (4, 5, 6))
        self.transport = SimpleNamespace(
            read_holding_registers=AsyncMock(return_value=ReadHoldingRegistersResponse(self.initial)),
            write_registers=AsyncMock(return_value=WriteMultipleRegistersResponse(5, 54)),
        )
        self.command = ModbusCMCommand_ve8t(self.transport, log_enabled=False)
        self.connection = Connection()
        self.widget = CfgParams(self.connection)
        self.edits = self.widget._editors

    async def asyncTearDown(self):
        self.connection.disconnected.emit()
        self.widget.close()
        await asyncio.sleep(0)

    async def connect_device(self, command):
        self.connection.command = command
        self.connection.coroutine_finished.emit()
        await self.settle()

    async def settle(self):
        await asyncio.gather(*self.widget._tasks.tasks.values())

    def assert_placeholders(self):
        self.assertEqual(len(self.edits), 44)
        self.assertTrue(all(not edit.text() and edit.placeholderText() == "—" for edit in self.edits.values()))
        self.assertFalse(self.widget.button_apply.isEnabled())

    async def test_connection_reads_all_fields_once_and_disconnect_clears_them(self):
        self.assert_placeholders()
        self.assertEqual(self.widget.findChildren(SettingsGroup), [self.widget.scroll_form.widget()])
        self.assertEqual(self.widget.findChildren(PrimaryButton), [self.widget.button_apply])
        await self.connect_device(ModbusCMCommand(self.transport, log_enabled=False))
        self.transport.read_holding_registers.assert_not_awaited()
        self.assert_placeholders()

        await self.connect_device(self.command)
        self.connection.settingsChanged.emit(None)
        await self.settle()
        self.transport.read_holding_registers.assert_awaited_once_with(12, 54, slave=1)
        self.assertEqual([int(self.edits[f"mpp_HH{i}"].text()) for i in range(32)], list(range(100, 132)))
        self.assertEqual(self.edits["hvip_pwm_val0"].text(), "1.25")
        self.assertEqual(self.edits["interval_measure_s"].text(), "720")
        self.assertTrue(self.widget.button_apply.isEnabled())

        self.connection.disconnected.emit()
        self.assert_placeholders()

    async def test_short_or_failed_read_keeps_placeholders_and_reconnect_reads_again(self):
        self.transport.read_holding_registers.return_value = ReadHoldingRegistersResponse(self.initial[:-1])
        await self.connect_device(self.command)
        self.assert_placeholders()

        self.connection.disconnected.emit()
        self.transport.read_holding_registers.return_value = ReadHoldingRegistersResponse(self.initial)
        await self.connect_device(self.command)
        self.assertTrue(self.widget.button_apply.isEnabled())

        self.connection.disconnected.emit()
        self.transport.read_holding_registers.return_value = ExceptionResponse(3, 2)
        await self.connect_device(self.command)
        self.assertEqual(self.transport.read_holding_registers.await_count, 3)
        self.assert_placeholders()

    async def test_apply_writes_one_complete_frame_and_refreshes_from_device(self):
        await self.connect_device(self.command)
        hh = list(range(200, 232))
        pwm, voltage, pwm_max = (1.5, 2.75, 4.25), (32.5, 42.5, 52.5), (4.5, 5.5, 6.5)
        edits = {"mpp_level_trig": 48, "interval_measure_s": 1024, "mpp_id": 15}
        edits.update({f"mpp_HH{i}": value for i, value in enumerate(hh)})
        for prefix, values in (("hvip_pwm_val", pwm), ("hvip_voltage", voltage), ("hvip_pwm_max", pwm_max)):
            edits.update({f"{prefix}{i}": value for i, value in enumerate(values)})
        for key, value in edits.items():
            self.edits[key].setText(str(value).replace(".", ","))

        expected = config_words(48, hh, pwm, voltage, 15, 1024, pwm_max)
        self.transport.read_holding_registers.return_value = ReadHoldingRegistersResponse(expected)
        self.widget.button_apply.click()
        await self.settle()

        self.transport.write_registers.assert_awaited_once_with(5, expected, slave=1)
        self.assertEqual(self.transport.read_holding_registers.await_count, 2)
        self.assertTrue(self.widget.button_apply.isEnabled())
        self.assertEqual({key: float(edit.text()) for key, edit in self.edits.items()}, edits)

    async def test_invalid_edit_blocks_write_and_rejected_write_keeps_edits(self):
        await self.connect_device(self.command)
        self.edits["mpp_HH31"].setText("65536")
        self.widget.button_apply.click()
        self.transport.write_registers.assert_not_awaited()

        self.edits["mpp_HH31"].setText("128")
        self.transport.write_registers.return_value = ExceptionResponse(16, 2)
        self.widget.button_apply.click()
        await self.settle()
        self.assertEqual(self.transport.write_registers.await_count, 1)
        self.assertEqual(self.transport.read_holding_registers.await_count, 1)
        self.assertEqual(self.edits["mpp_HH31"].text(), "128")
        self.assertTrue(self.widget.button_apply.isEnabled())

    async def test_late_read_from_disconnected_device_does_not_fill_fields(self):
        started = asyncio.Event()

        async def read_late(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return ReadHoldingRegistersResponse(self.initial)

        self.transport.read_holding_registers.side_effect = read_late
        self.connection.command = self.command
        self.connection.coroutine_finished.emit()
        await asyncio.wait_for(started.wait(), timeout=1)
        pending = tuple(self.widget._tasks.tasks.values())
        self.connection.disconnected.emit()
        await asyncio.gather(*pending)
        self.assert_placeholders()
