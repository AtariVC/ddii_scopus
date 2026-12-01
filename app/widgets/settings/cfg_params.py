"""CfgParams — чтение и запись полной конфигурации ЦМ VE8T."""

from math import isfinite

from dark_pro_widgets.widgets.composite.settings_group import SettingsGroup
from dark_pro_widgets.widgets.controls.buttons import PrimaryButton
from dark_pro_widgets.widgets.controls.line_edit import LineEdit
from loguru import logger
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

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
_HVIP_CHANNELS = range(3)
_VALUE_WIDTH = 124
_HH_VALUE_WIDTH = 88
_HH_PER_ROW = 4


class CfgParams(QWidget):
    """Форма конфигурации ЦМ VE8T с автоматическим чтением при подключении."""

    def __init__(self, client: ConnectionBar | None = None, parent=None) -> None:
        super().__init__(parent)
        self.cm: ModbusCMCommand_ve8t | None = None
        self._head: float | None = None
        self._busy = False
        self._tasks = AsyncTaskManager()
        self._editors: dict[str, LineEdit] = {}
        self._cfg_builder()
        self.button_read.clicked.connect(self._request_read)
        self.button_apply.clicked.connect(self._request_write)
        self._on_disconnected()
        if client is not None:
            self._binding = client.bind_device(self, "cm", self._tasks, self._on_device_ready, self._on_disconnected)

    def _cfg_builder(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        actions = QHBoxLayout()
        self.label_status = QLabel()
        self.label_status.setWordWrap(True)
        self.button_read = PrimaryButton("Считать", variant="neutral", compact=True)
        self.button_apply = PrimaryButton("Применить", variant="neutral", compact=True)
        actions.addWidget(self.label_status, 1)
        actions.addWidget(self.button_read)
        actions.addWidget(self.button_apply)
        layout.addLayout(actions)

        content = QWidget()
        content.setObjectName("CfgParamsBody")
        groups = QVBoxLayout(content)
        groups.setContentsMargins(0, 0, 0, 0)
        groups.setSpacing(12)
        for group in self._cfg_groups():
            groups.addWidget(group)
        groups.addStretch(1)

        self.scroll_form = QScrollArea()
        self.scroll_form.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_form.setWidgetResizable(True)
        self.scroll_form.setStyleSheet("QScrollArea, #CfgParamsBody { background: transparent; }")
        self.scroll_form.viewport().setStyleSheet("background: transparent;")
        self.scroll_form.setWidget(content)
        layout.addWidget(self.scroll_form, 1)

    def _cfg_groups(self) -> tuple[SettingsGroup, ...]:
        measurement = SettingsGroup("Измерение и МПП")
        for name, label in _MEASUREMENT_FIELDS:
            measurement.add_row(label, self._make_field(name, label))

        hh = SettingsGroup("Пороги HH, lsb")
        hh_fields = [field.name for field in CFG_VE8T.fields if field.name.startswith("mpp_HH")]
        for start in range(0, len(hh_fields), _HH_PER_ROW):
            names = hh_fields[start:start + _HH_PER_ROW]
            fields = [self._make_field(name, f"HH {index}", width=_HH_VALUE_WIDTH)
                      for index, name in enumerate(names, start)]
            hh.add_row(f"HH {start}–{start + len(names) - 1}", *fields)

        hvip = SettingsGroup("Параметры HVIP")
        headers = [QLabel(f"Канал {channel}") for channel in _HVIP_CHANNELS]
        for header in headers:
            header.setFixedWidth(_VALUE_WIDTH)
            header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hvip.add_row("", *headers)
        for prefix, label in _HVIP_FIELDS:
            fields = [self._make_field(f"{prefix}{channel}", f"{label} (канал {channel})")
                      for channel in _HVIP_CHANNELS]
            hvip.add_row(label, *fields)
        return measurement, hh, hvip

    def _make_field(self, name: str, label: str, *, width: int = _VALUE_WIDTH) -> LineEdit:
        edit = LineEdit(placeholder="—")
        edit.setObjectName(name)
        edit.setAccessibleName(label)
        edit.setToolTip(label)
        edit.setFixedWidth(width)
        self._editors[name] = edit
        return edit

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
