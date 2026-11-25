"""Доставка событий в Qt, фильтры и управление трассировкой Modbus."""

import io
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from threading import Thread

from loguru import logger
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtWidgets import QApplication, QLabel
from pymodbus.logging import Log

from app.src.components.log.config import log_init, modbus_capture_levels, set_modbus_capture_levels
from app.src.components.log.qt_sink import ConsoleLogSink
from app.widgets.controls.event_log import EventLogView, EventLogWidget


class ModbusLogOutputTests(unittest.TestCase):
    def test_enabled_directions_reach_stderr_and_serial_file(self):
        script = dedent("""\
            from pymodbus.logging import Log
            from app.src.components.log.config import log_init, set_modbus_capture_levels

            def exchange():
                Log.debug("send: {}", bytes.fromhex("01 2F"), ":hex")
                Log.debug("recv: {} old_data: {} addr={}",
                          bytes.fromhex("03 0A"), ":hex", bytes.fromhex("77"), ":hex", None)

            logger = log_init()
            logger.debug("application diagnostic")
            logger.trace("below console threshold")
            for levels in (set(), {"RX"}, {"TX"}, {"RX", "TX"}, set()):
                set_modbus_capture_levels(levels)
                exchange()
            logger.complete()
        """)
        repo = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as workdir:
            process = subprocess.run(
                [sys.executable, "-c", script], cwd=workdir, env={**os.environ, "PYTHONPATH": str(repo)},
                capture_output=True, text=True, check=True, timeout=15,
            )
            serial_file, = (Path(workdir) / "log" / "serial").glob("*.log")
            serial_entries = [line.split(" | ", 1)[1] for line in serial_file.read_text(encoding="utf-8").splitlines()]
            debug_file, = (Path(workdir) / "log" / "debug").glob("*.log")
            debug_text = debug_file.read_text(encoding="utf-8")

        terminal = re.sub(r"\x1b\[[0-9;]*m", "", process.stderr)
        self.assertEqual(serial_entries, ["RX | 03 0A", "TX | 01 2F", "TX | 01 2F", "RX | 03 0A"])
        self.assertIn("application diagnostic", terminal)
        self.assertNotIn("below console threshold", terminal)
        for level, payload in (("RX", "03 0A"), ("TX", "01 2F")):
            self.assertRegex(terminal, rf"\b{level}\b.*\b{payload}\b")
            self.assertEqual(terminal.count(payload), 2)
            self.assertNotIn(payload, debug_text)


class ConsoleLogSinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        log_init()

    def setUp(self):
        self.console = io.StringIO()
        self.allowed = {"INFO", "WARNING"}
        self.console_id = logger.add(
            self.console, level=0,
            filter=lambda r: r["extra"].get("event_log_test") and r["level"].name in self.allowed,
        )
        self.log = logger.bind(event_log_test=True)
        self.sink = ConsoleLogSink(logger, max_entries=3, streams=(self.console,))
        self.entries = []
        self.sink.entriesReady.connect(self.entries.extend)
        self.addCleanup(logger.remove, self.console_id)
        self.addCleanup(self.sink.close)

    def test_console_filter_and_original_output_are_preserved(self):
        self.log.info("visible")
        self.log.debug("filtered")
        self.sink.flush()
        self.assertEqual([entry[2] for entry in self.entries], ["visible"])
        self.assertIn("visible", self.console.getvalue())
        self.assertNotIn("filtered", self.console.getvalue())

    def test_new_level_is_discovered_from_configuration(self):
        name = "EVENT_LOG_TEST_NEW"
        try:
            logger.level(name)
        except ValueError:
            logger.level(name, no=27)
        self.allowed.add(name)
        # Дополнительные поля фильтра узнаются по настоящей записи.
        self.log.log(name, "new level")
        self.sink.flush()
        self.assertIn(name, self.sink.levels())
        self.assertEqual(self.entries[-1][1:], (name, "new level"))

    def test_worker_thread_only_queues_records(self):
        worker = Thread(target=lambda: self.log.info("from worker"))
        worker.start()
        worker.join()
        self.assertEqual(self.entries, [])
        self.sink.flush()
        self.assertEqual(self.entries[-1][2], "from worker")

    def test_pending_queue_is_bounded(self):
        for index in range(5):
            self.log.info(str(index))
        self.sink.flush()
        self.assertEqual([entry[2] for entry in self.entries], ["2", "3", "4"])

    def test_close_removes_only_additional_sink(self):
        self.sink.close()
        self.sink.close()
        self.log.info("still in console")
        self.sink.flush()
        self.assertEqual(self.entries, [])
        self.assertIn("still in console", self.console.getvalue())

    def test_qt_destruction_removes_handler(self):
        sink = ConsoleLogSink(logger, streams=(self.console,))
        handler_id = sink._handler_id
        sink.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertNotIn(handler_id, logger._core.handlers)


class EventLogWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        log_init()

    def setUp(self):
        set_modbus_capture_levels(set())
        self.widget = EventLogWidget()
        self.addCleanup(set_modbus_capture_levels, set())
        self.addCleanup(self.widget.close)

    def button(self, level):
        return next(button for button in self.widget._filters.buttons()
                    if button.property("log_level") == level)

    def selected_levels(self):
        return {button.property("log_level") for button in self.widget._filters.buttons()
                if button.isChecked()}

    def test_normal_levels_and_capture_buttons_are_available(self):
        levels = {button.property("log_level") for button in self.widget._filters.buttons()}
        self.assertTrue({"ALL", "DEBUG", "INFO", "WARNING", "ERROR", "RX", "TX"} <= levels)
        self.assertNotIn("EMULATOR", levels)
        self.assertNotIn("tail · live", [label.text() for label in self.widget.findChildren(QLabel)])
        layout = self.widget.layout_filters
        self.assertIs(layout.itemAt(layout.count() - 1).widget(), self.widget.trace_filter_group)
        labels = [layout.itemAt(i).widget().text() for i in range(layout.count() - 1)]
        standard = ["Все", "DEBUG", "INFO", "OK", "WARN", "ERR"]
        self.assertEqual([label for label in labels if label in standard], standard)
        self.assertTrue({"CRIT", "RX", "TX"}.isdisjoint(labels))
        trace_layout = self.widget.layout_trace_filters
        self.assertEqual([trace_layout.itemAt(i).widget().text() for i in range(trace_layout.count())], ["RX", "TX"])

    def test_individual_levels_can_be_disabled_and_restored(self):
        view = self.widget.log_view
        view.add("12:00:00", "INFO", "one")
        view.add("12:00:01", "WARNING", "two")
        self.button("INFO").click()
        self.assertTrue(view._rows[0][1].isHidden())
        self.assertFalse(view._rows[1][1].isHidden())
        self.assertEqual(view._rows[1][1].findChildren(QLabel)[1].text(), "WARN")
        self.assertFalse(self.button("ALL").isChecked())
        self.button("INFO").click()
        self.assertTrue(self.button("ALL").isChecked())
        self.assertFalse(view._rows[0][1].isHidden())

    def test_all_starts_selected_and_toggles_only_normal_levels(self):
        default_selection = {button.property("log_level") for button in self.widget._filters.buttons()}
        default_selection -= {"RX", "TX"}
        self.assertEqual(self.selected_levels(), default_selection)
        self.widget.log_view.add("12:00:00", "INFO", "one")
        self.widget.log_view.add("12:00:01", "CRITICAL", "two")
        rows = [row for _, row in self.widget.log_view._rows]
        self.button("ALL").click()
        self.assertEqual(self.selected_levels(), set())
        self.assertTrue(all(row.isHidden() for row in rows))
        self.button("ALL").click()
        self.assertEqual(self.selected_levels(), default_selection)
        self.assertTrue(all(not row.isHidden() for row in rows))

    def test_multiple_filters_apply_to_history_and_new_entries(self):
        view = self.widget.log_view
        view.add("12:00:00", "ERROR", "old error")
        self.button("ALL").click()
        self.button("INFO").click()
        self.button("WARNING").click()
        self.assertEqual(self.selected_levels(), {"INFO", "WARNING"})
        view.load([("12:00:01", "INFO", "new info"),
                   ("12:00:02", "WARNING", "new warning"),
                   ("12:00:03", "ERROR", "new error")])
        self.assertEqual([row.isHidden() for _, row in view._rows], [True, False, False, True])
        self.button("ALL").click()
        self.assertTrue(all(not row.isHidden() for _, row in view._rows))

    def test_disabling_every_level_keeps_new_entries_hidden(self):
        for button in self.widget._filters.buttons():
            if button.property("log_level") != "ALL" and button.isChecked():
                button.click()
        self.assertEqual(self.selected_levels(), set())
        self.widget.log_view.add("12:00:00", "INFO", "hidden")
        self.assertTrue(self.widget.log_view._rows[-1][1].isHidden())

    def test_new_level_button_is_added_without_losing_selection(self):
        self.button("ALL").click()
        self.button("INFO").click()
        self.button("WARNING").click()
        level = "EVENT_LOG_DYNAMIC"
        try:
            logger.level(level)
        except ValueError:
            logger.level(level, no=26)
        console_id = logger.add(sys.stdout, level=level,
                                filter=lambda record: record["level"].name == level)
        self.addCleanup(logger.remove, console_id)
        self.widget.sink.flush()
        self.assertIn(level, [button.property("log_level") for button in self.widget._filters.buttons()])
        self.assertEqual(self.selected_levels(), {"INFO", "WARNING"})

    def test_new_levels_follow_all_selection(self):
        self.widget._set_levels(("INFO", "WARNING", "EVENT_LOG_NEW"))
        self.assertEqual(self.selected_levels(), {"ALL", "INFO", "WARNING", "EVENT_LOG_NEW"})
        self.button("ALL").click()
        self.widget._set_levels(("INFO", "WARNING", "EVENT_LOG_NEW", "EVENT_LOG_NEWER"))
        self.assertEqual(self.selected_levels(), set())

    def test_removing_levels_updates_all_indicator(self):
        self.widget._set_levels(("INFO", "WARNING", "ERROR"))
        self.button("ERROR").click()
        self.widget._set_levels(("INFO", "WARNING"))
        self.assertEqual(self.selected_levels(), {"ALL", "INFO", "WARNING"})

    def test_single_filter_api_remains_supported(self):
        view = self.widget.log_view
        view.set_filter("warning")
        view.load([("12:00:00", "INFO", "hidden"), ("12:00:01", "WARNING", "visible")])
        self.assertEqual([row.isHidden() for _, row in view._rows], [True, False])
        view.set_filter("ALL")
        self.assertTrue(all(not row.isHidden() for _, row in view._rows))

    def test_messages_remain_plain_text(self):
        self.widget.log_view.add("12:00:00", "INFO", "<b>literal</b>")
        message = self.widget.log_view._rows[-1][1].findChildren(QLabel)[-1]
        self.assertEqual(message.text(), "<b>literal</b>")
        self.assertEqual(message.textFormat(), Qt.TextFormat.PlainText)

    def test_capture_is_independent_per_direction_and_ignores_old_data(self):
        def exchange():
            Log.debug("send: {}", b"\x01\x2f", ":hex")
            Log.debug("recv: {} old_data: {} addr={}", b"\x03\x0a", ":hex", b"\x77", ":hex", None)
            self.widget.sink.flush()

        view = self.widget.log_view
        exchange()
        self.assertEqual(view._rows, [])

        self.button("RX").click()
        exchange()
        self.assertEqual(modbus_capture_levels(), {"RX"})
        self.assertEqual([level for level, _ in view._rows], ["RX"])
        _, badge, message = view._rows[-1][1].findChildren(QLabel)
        self.assertIn("color: #A78BFA", badge.styleSheet())
        self.assertIn("background-color: #251E36", badge.styleSheet())
        self.assertEqual(message.text(), "03 0A")

        self.button("ALL").click()
        self.assertTrue(self.button("RX").isChecked())
        self.button("TX").click()
        self.button("RX").click()
        exchange()
        self.assertEqual(modbus_capture_levels(), {"TX"})
        self.assertEqual([level for level, _ in view._rows], ["RX", "TX"])
        self.assertTrue(view._rows[0][1].isHidden())
        _, badge, message = view._rows[-1][1].findChildren(QLabel)
        self.assertIn("color: #E879A0", badge.styleSheet())
        self.assertIn("background-color: #301D2A", badge.styleSheet())
        self.assertEqual(message.text(), "01 2F")

        self.button("TX").click()
        exchange()
        self.assertEqual(modbus_capture_levels(), set())
        self.assertEqual(len(view._rows), 2)

    def test_pymodbus_diagnostics_are_available_with_capture_off(self):
        Log.debug("Frame check failed, short frame {} >= {} !!", 3, 8)
        Log.debug("Frame check failed, ignoring!!")
        Log.error("Cancel send, because not connected!")
        self.widget.sink.flush()
        rows = self.widget.log_view._rows
        self.assertEqual([level for level, _ in rows], ["WARNING", "ERROR"])
        self.assertIn("Frame check failed, ignoring!!", rows[0][1].findChildren(QLabel)[-1].text())

    def test_history_is_bounded_and_can_be_cleared(self):
        view = EventLogView(max_entries=2)
        self.addCleanup(view.close)
        for index in range(4):
            view.add("12:00:00", "INFO", str(index))
        self.assertEqual(len(view._rows), 2)
        self.assertEqual(view._rows[0][1].findChildren(QLabel)[-1].text(), "2")
        view.clear()
        self.assertEqual(view._rows, [])
        self.assertEqual(view._vbox.count(), 1)  # остался только stretch


if __name__ == "__main__":
    unittest.main()
