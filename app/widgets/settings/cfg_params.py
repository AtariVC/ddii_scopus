"""CfgParams — настройка и запись конфигурации прибора.

API:настройка и запись конфигурации прибора; ``client`` (ConnectionBar) даёт командные
интерфейсы ЦМ и МПП, в demo — ``None``.

"""
from dark_pro_widgets.widgets.composite.settings_group import SettingsGroup
from dark_pro_widgets.widgets.controls.buttons import PrimaryButton
from dark_pro_widgets.widgets.controls.line_edit import LineEdit
from app.plugins.connection.connection_bar import ConnectionBar
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget, QGridLayout, QScrollArea
from PyQt6.QtCore import Qt
from app.src.components.modbus.command_interface import ModbusCMCommand, ModbusCMCommand_ve8t
from app.src.components.frames import DeviceState, to_dataframe, CFG_VE8T
from app.src.components.frames.stream_frames import parse_u32_words
import qasync
from loguru import logger

class CfgParams(QWidget):
    """CfgParams — настройка и запись конфигурации прибора.

    Args:
        ``client`` (ConnectionBar) даёт командные интерфейсы ЦМ и МПП
        ``parent`` 
    """
    def __init__(self, client: ConnectionBar | None = None, parent=None):
        super().__init__(parent) 
        self.client = client
        self.logger = logger
        self.cm: ModbusCMCommand | None = None
        # self.state: DeviceState = DeviceState()
        if client is not None:
            client.coroutine_finished.connect(self._update_cm)
            client.settingsChanged.connect(self._update_cm)
            client.disconnected.connect(self._clear_cm)
            self._update_cm()
        self._cfg_builder()

    def _update_cm(self) -> None:
        if self.client is not None:
            self.cm, _ = self.client.get_commands_interface()

    def _clear_cm(self) -> None:
        self.cm = None

    def _builder(self):
        vcontainer = QVBoxLayout(self)
        holder = QWidget()
        holder.setStyleSheet("background: transparent;")
        gbox = QGridLayout(holder)
        gbox.setContentsMargins(0, 0, 0, 0)
        gbox.setSpacing(12)
        ### --- добавляем свои виджеты (row, column) ---
        gbox.addWidget(self._cfg_group_build(), 0, 0)

        ### ------
        scroll = QScrollArea()
        scroll.setWidget(holder)
        scroll.setWidgetResizable(True) # ширина панелей = ширине области
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(240)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setStyleSheet("background: transparent;")  # type: ignore
        vcontainer.addWidget(scroll, 1)


    def _cfg_group_build(self) -> SettingsGroup:
        group = SettingsGroup("Измерительный интервал")
        self.trig = LineEdit("40")
        group.add_row("Уровень запуска, lsb", self.trig)
        self.interval = LineEdit("720")
        group.add_row("Интервал, с", self.interval)
        self.mpp_id = LineEdit("14")
        group.add_row("МПП ID", self.mpp_id)
        for i in range(0, 32):
            self.HH_dict = {f"HH_{i}": LineEdit("0")}
            group.add_row(f"HH_{i}", self.HH_dict[f"HH_{i}"])
        for i in range(0, 3):
            self.hvip_pwm_dict = {f"PWM ({i}), %": LineEdit("0")}
            group.add_row(f"PWM ({i})", self.HH_dict[f"PWM ({i})"])
        for i in range(0, 3):
            self.hvip_v_dict = {f"Напряжение выставленное ({i}), В{i}": LineEdit("0")}
            group.add_row(f"Напряжение выставленное ({i}), В{i}", self.HH_dict
                          [f"Напряжение выставленное ({i}), В{i}"])
        for i in range(0, 3):
            self.hvip_pwm_max_dict = {f"Предел по PWM ({i}), %{i}": LineEdit("0")}
            group.add_row(f"Напряжение выставленное ({i}), В{i}", self.hvip_pwm_max_dict
                          [f"Напряжение выставленное ({i}), В{i}"])
        self.interval = LineEdit("720")
        group.add_row("Интервал, с", self.interval)
                
        self.but_wr = PrimaryButton("Применить", variant="neutral")
        self.but_wr.clicked.connect(self._but_wr_handler)
        group.add_row("", self.but_wr)
        return group

    @qasync.asyncSlot(bool)
    async def _get_current_cfg(self) -> dict[str, float]:
        try:
            count = CFG_VE8T.span
            raw = await self.cm.read_registers(self.cm.dbg_reg_ve8t_r.CMD_DBG_GET_CFG, count)
            return CFG_VE8T.decode(raw)
        except Exception as e:
            self.logger.exception(f"Ошибка при чтении конфигурации ДДИИ: {e}")
    
    @qasync.asyncSlot(bool)
    async def _but_wr_handler(self):
        payload = []
        decoded = self._get_current_cfg()
        decoded["interval_measure_s"] = int(self.interval.text())
        for offset, words in CFG_VE8T.encode(decoded):
            payload.extend(words)
        await self.cm.write_registers(self.cm.dbg_reg_ve8t_w.CM_DBG_UPDATE_CFG, payload)
