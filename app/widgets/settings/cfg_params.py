"""CfgParams — чтение и запись полной конфигурации ЦМ VE8T."""

from math import isfinite
from pathlib import Path

from dark_pro_widgets import theme
from dark_pro_widgets.widgets.controls.line_edit import LineEdit
from loguru import logger
from PyQt6.QtWidgets import QGridLayout, QLabel, QPushButton, QScrollArea, QWidget
from qtpy.uic import loadUi

from app.plugins.connection.connection_bar import ConnectionBar
from app.src.components.frames import CFG_VE8T, F32
from app.src.components.modbus.command_interface import ModbusCMCommand, ModbusCMCommand_ve8t
from app.src.util.async_task_manager import AsyncTaskManager


_MEASUREMENT_FIELDS = (
    ("mpp_level_trig", "Уровень запуска, lsb"),
    ("interval_measure_s", "Интервал, с"),
    ("mpp_id", "Адрес МПП"),
)
_HVIP_FIELDS = (
    ("hvip_pwm_val", "ШИМ, %"),
    ("hvip_voltage", "Уставка напряжения, В"),
    ("hvip_pwm_max", "Предел ШИМ, %"),
)


class CfgParams(QWidget):
    """Форма конфигурации ЦМ VE8T с автоматическим чтением при подключении."""

    button_read: QPushButton
    button_apply: QPushButton
    label_status: QLabel
    scroll_form: QScrollArea
    layout_measurement: QGridLayout
    layout_hh: QGridLayout
    layout_hvip: QGridLayout

    def __init__(self, client: ConnectionBar | None = None, parent=None) -> None:
        super().__init__(parent)
        loadUi(Path(__file__).with_suffix(".ui"), self)
        self.cm: ModbusCMCommand_ve8t | None = None
        self._head: float | None = None
        self._busy = False
        self._tasks = AsyncTaskManager()
        self._editors: dict[str, LineEdit] = {}
        self._build_fields()
        self._apply_theme()
        self.button_read.clicked.connect(self._request_read)
        self.button_apply.clicked.connect(self._request_write)
        self._on_disconnected()
        if client is not None:
            self._binding = client.bind_device(self, "cm", self._tasks, self._on_device_ready, self._on_disconnected)

    def _build_fields(self) -> None:
        for column, (name, label) in enumerate(_MEASUREMENT_FIELDS):
            self.layout_measurement.addWidget(QLabel(label), 0, column)
            self.layout_measurement.addWidget(self._make_field(name, label), 1, column)

        hh_fields = (field for field in CFG_VE8T.fields if field.name.startswith("mpp_HH"))
        for index, field in enumerate(hh_fields):
            row, column = divmod(index, 8)
            label = f"HH {index}"
            self.layout_hh.addWidget(QLabel(label), 2 * row, column)
            self.layout_hh.addWidget(self._make_field(field.name, label), 2 * row + 1, column)

        for channel in range(3):
            self.layout_hvip.addWidget(QLabel(f"Канал {channel}"), 0, channel + 1)
        for row, (prefix, label) in enumerate(_HVIP_FIELDS, start=1):
            self.layout_hvip.addWidget(QLabel(label), row, 0)
            for channel in range(3):
                edit = self._make_field(f"{prefix}{channel}", f"{label} (канал {channel})")
                self.layout_hvip.addWidget(edit, row, channel + 1)

    def _make_field(self, name: str, label: str) -> LineEdit:
        edit = LineEdit(placeholder="—")
        edit.setObjectName(name)
        edit.setAccessibleName(label)
        self._editors[name] = edit
        return edit

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            "QGroupBox { margin-top: 12px; } "
            "QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }"
        )
        self.scroll_form.setStyleSheet("QScrollArea#scroll_form, #form_contents { background: transparent; }")
        self.scroll_form.viewport().setStyleSheet("background: transparent;")
        for button in (self.button_read, self.button_apply):
            button.setStyleSheet(f"QPushButton:disabled {{ color: {theme.TEXT_DIM}; background: {theme.PANEL_BG}; }}")

    def _on_device_ready(self, command: ModbusCMCommand) -> None:
        if isinstance(command, ModbusCMCommand_ve8t):
            self.cm = command
            self._request_read()
        else:
            self._set_status("Конфигурация доступна для ЦМ VE8T")

    def _on_disconnected(self) -> None:
        self.cm = None
        self._set_config(None)
        self._set_status("Ожидание подключения к ЦМ VE8T")

    def _set_status(self, text: str, *, busy: bool = False) -> None:
        self._busy = busy
        self.label_status.setText(text)
        connected = self.cm is not None and not busy
        editable = connected and self._head is not None
        self.button_read.setEnabled(connected)
        self.button_apply.setEnabled(editable)
        for edit in self._editors.values():
            edit.setReadOnly(not editable)

    def _set_config(self, values: dict[str, float] | None) -> None:
        self._head = values["head"] if values is not None else None
        for name, edit in self._editors.items():
            value = None if values is None else values[name]
            if value is None:
                edit.clear()
            else:
                edit.setText(format(value, ".9g"))  # Достаточно для обратного преобразования в float32.

    def _request_read(self) -> None:
        if self.cm is None or self._busy:
            return
        self._set_config(None)
        self._set_status("Чтение конфигурации…", busy=True)
        self._tasks.create_task(self._read_config(self.cm), "cfg_read")

    async def _read_config(self, command: ModbusCMCommand_ve8t, expected: dict[str, float] | None = None) -> None:
        try:
            values = await command.read_config()
        except Exception as error:
            if command is self.cm:
                self._set_config(None)
                self._set_status("Не удалось прочитать конфигурацию" if expected is None
                                 else "Запись подтверждена, повторное чтение не удалось")
                logger.warning("Конфигурация ЦМ VE8T: {}", error)
            return

        if command is self.cm:
            self._set_config(values)
            if expected is None:
                self._set_status("Конфигурация прочитана")
            elif CFG_VE8T.encode(values) == CFG_VE8T.encode(expected):
                self._set_status("Конфигурация записана и проверена")
            else:
                self._set_status("После записи прибор вернул другие значения")

    def _request_write(self) -> None:
        if self.cm is None or self._head is None or self._busy:
            return
        values = {"head": self._head}
        for field in CFG_VE8T.fields:
            if field.name == "head":
                continue
            edit = self._editors[field.name]
            text = edit.text().strip()
            try:
                if field.ftype is F32:
                    value = float(text.replace(",", "."))
                    valid = isfinite(value)
                    F32.encode(value)  # Проверяем, что значение помещается в регистры.
                else:
                    value = int(text)
                    valid = 0 <= value <= 0xFFFF
            except (ValueError, OverflowError):
                valid = False
            if not valid:
                self._set_status(f"Проверьте поле «{edit.accessibleName()}»")
                edit.setFocus()
                return
            values[field.name] = value

        self._set_status("Запись конфигурации…", busy=True)
        self._tasks.create_task(self._write_config(self.cm, values), "cfg_write")

    async def _write_config(self, command: ModbusCMCommand_ve8t, values: dict[str, float]) -> None:
        try:
            await command.write_config(values)
        except Exception as error:
            if command is self.cm:
                self._set_status("Не удалось записать конфигурацию")
                logger.warning("Конфигурация ЦМ VE8T: {}", error)
            return
        if command is self.cm:
            await self._read_config(command, expected=values)


if __name__ == "__main__":
    from dark_pro_widgets.core import preview

    preview(CfgParams, title="Конфигурация ЦМ VE8T", size=(980, 740))
