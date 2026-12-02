import asyncio
from math import isfinite
from struct import pack, unpack
from typing import Optional

from pymodbus.client import AsyncModbusSerialClient
from pymodbus.pdu import ModbusResponse
from loguru import logger

from app.src.components.frames import CFG_VE8T, HVIP, HVIP_VE8T
from app.src.components.frames.device_frames import HVIP_VE8T_CHANNEL_ORDER, decode_hvip_ve8t
from app.src.components.modbus.command_codec import mb_encode
from app.src.components.modbus.modbus_reg import (
    CM_FRAME_INTERVAL_MAX_S, CM_FRAME_INTERVAL_MIN_S, ModbusReg,
)


class _NoopLogger:
    def error(self, *args, **kwargs):
        return None
    def debug(self, *args, **kwargs):
        return None

class ModbusCMCommand(ModbusReg):
    device_name = "ЦМ"

    def __init__(self, client, *, log_enabled: bool = True, **kwargs):
        super().__init__()
        self.client: AsyncModbusSerialClient = client
        # Swap to no-op logger if disabled
        self.logger = logger if log_enabled else _NoopLogger()
    
    @mb_encode
    async def set_gpio_impact_autotest(self) -> ModbusResponse:
        return await self.client.write_registers(
            self.ctrl_reg.GPIO_IMPACT_AUTOTEST,
            3,
            slave=self.CM_ID,
        )

    @mb_encode
    async def read_registers(self, address: int, count: int) -> ModbusResponse:
        return await self.client.read_holding_registers(
            address,
            count,
            slave=self.CM_ID,
        )

    @mb_encode
    async def write_registers(self, address: int, values: list[int]) -> ModbusResponse:
        """Записать значения в регистры ЦМ подряд, начиная с адреса.

        Args:
            address (int): адрес первого регистра.
            values (list[int]): значения регистров (по 16 бит).
        """
        return await self.client.write_registers(
            address,
            values,
            slave=self.CM_ID,
        )

    @mb_encode
    async def read_hvip(self, ch: int) -> ModbusResponse:
        """Прочитать блок регистров одного канала HVIP целиком (MODE … PID_ERROR).

        Args:
            ch (int): номер канала HVIP [0..HVIP_CH_NUM-1].

        Returns:
            Сырые байты блока (2 байта на регистр) или ``b"-1"`` при ошибке.
        """
        return await self.client.read_holding_registers(
            self.hvip_reg.BASE + ch * self.hvip_reg.NUMBER,
            self.hvip_reg.NUMBER,
            slave=self.CM_ID,
        )

    async def write_hvip(self, ch: int, values: dict[str, float]) -> bytes:
        """Записать rw-поля канала HVIP по именам полей кадра.
        Args:
            ch (int): номер канала HVIP [0..HVIP_CH_NUM-1].
            values (dict[str, float]): значения полей в инженерных единицах
                (напр. ``{"voltage_desired": 300.0, "mode": 1}``).

        Returns:
            Ответ последней записи или ``b"-1"``, если хотя бы одна не прошла;
            ``b""`` — если писать было нечего.
        """
        result = b""
        for offset, words in HVIP.encode(values):
            result = await self.write_registers(self.hvip_reg.BASE + offset, [ch, *words])
            if result == b"-1":
                return b"-1"
        return result

    @mb_encode
    async def set_frame_interval(self, seconds: int) -> ModbusResponse:
        """Задать время формирования кадра ЦМ.

        Args:
            seconds (int): интервал измерения, ограничивается диапазоном 1–60 с.
        """
        seconds = max(CM_FRAME_INTERVAL_MIN_S, min(int(seconds), CM_FRAME_INTERVAL_MAX_S))
        return await self.client.write_registers(
            self.ctrl_reg.SET_INTERVAL_MEAS,
            [seconds],
            slave=self.CM_ID,
        )

    @mb_encode
    async def read_system_frame(self) -> ModbusResponse:
        """Прочитать системный кадр целиком (64 байта).

        Returns:
            Сырые байты кадра или ``b"-1"`` при ошибке.
        """
        await self.cm_frame_prep()
        await asyncio.sleep(0.2)
        return await self.client.read_holding_registers(
            self.frame_reg.SYS_BASE,
            self.frame_reg.SYS_NUMBER,
            slave=self.CM_ID,
        )

    @mb_encode
    async def cm_frame_prep(self) -> ModbusResponse:
        """Подготовить системный кадр

        Returns:
            ModbusResponse
        """
        return await self.client.write_registers(
            self.ctrl_reg.CTRL_CM_SYS_PRP,
            self.ctrl_reg.CTRL_CM_SYS_PRP,
            slave=self.CM_ID,
        )


    @mb_encode
    async def read_ddii_frame(self) -> ModbusResponse:
        """Прочитать кадр ДДИИ целиком (64 байта).

        Returns:
            Сырые байты кадра или ``b"-1"`` при ошибке.
        """
        return await self.client.read_holding_registers(
            self.frame_reg.DDII_BASE,
            self.frame_reg.DDII_NUMBER,
            slave=self.CM_ID,
        )

    async def set_vlotage_ch_hvip(self, ch: int, v: float) -> bytes:
        '''Устанавливает значение напряжения для канала HVIP

        Адрес считает кадр HVIP (``BASE + ch*NUMBER + offset``): регистр
        V_HV_DESIRED_X100 именно этого канала.

        Args:
            ch(int): Канал HVIP [0..HVIP_CH_NUM-1]
            v(float): Напряжение с точностью до второго знака
        '''
        return await self.write_hvip(ch, {"voltage_desired": v})

    async def enable_ch_hvip(self, ch: int, state: int) -> bytes:
        """Включить/выключить канал HVIP (регистр MODE этого канала).

        Args:
            ch (int): номер канала HVIP [0..HVIP_CH_NUM-1].
            state (int): 1 — включить, 0 — выключить.
        """
        return await self.write_hvip(ch, {"mode": int(bool(state))})

class ModbusCMCommand_ve8t(ModbusCMCommand):
    device_name = "ЦМ_ve8t"
    HVIP_WRITABLE_FIELDS = frozenset({"mode", "voltage_desired", "pwm", "pwm_max"})

    def __init__(self, client, *, log_enabled: bool = True, **kwargs):
        self.client: AsyncModbusSerialClient = client
        super().__init__(client)
        self._hvip_setpoint_lock = asyncio.Lock()
        self._hvip_config_range_supported: bool | None = None
        # Swap to no-op logger if disabled
        self.logger = logger if log_enabled else _NoopLogger()

    async def read_config(self) -> dict[str, float]:
        """Прочитать и проверить полный кадр конфигурации ЦМ VE8T."""
        raw = await self.read_registers(self.dbg_reg_ve8t_r.CMD_DBG_GET_CFG, CFG_VE8T.span)
        if len(raw) != 2 * CFG_VE8T.span:
            raise ValueError("ЦМ VE8T не вернул полный кадр конфигурации")
        values = CFG_VE8T.decode(raw)
        if not all(isfinite(value) for value in values.values()):
            raise ValueError("Некорректный кадр конфигурации ЦМ VE8T")
        return values

    @mb_encode
    async def read_hvip(self, ch: int) -> ModbusResponse:
        """Прочитать телеметрию VE8T со всеми каналами HVIP.

        Параметр ``ch`` сохраняет общий интерфейс и не влияет на запрос.
        """
        return await self.client.read_holding_registers(
            self.dbg_reg_ve8t_r.CMD_DBG_GET_TELEMETRIA,
            HVIP_VE8T.span,
            slave=self.CM_ID,
        )

    async def read_hvip_setpoints(self) -> dict[int, dict[str, float]]:
        """Собрать действующие уставки и ШИМ для записи полного блока."""
        voltages = await self.read_hvip_desired_voltage()
        channels = decode_hvip_ve8t(await self.read_hvip(0))
        if not channels or any(not isfinite(fields["pwm"]) for fields in channels.values()):
            return {}
        values = {ch: {"pwm": fields["pwm"]} for ch, fields in channels.items()}
        for ch, voltage in voltages.items():
            values[ch]["voltage_desired"] = voltage
        return values

    async def read_hvip_desired_voltage(self) -> dict[int, float]:
        """Прочитать уставки VE8T с поддержкой обеих версий карты регистров."""
        if self._hvip_config_range_supported is not False:
            field = CFG_VE8T.field("hvip_voltage0")
            assert field is not None
            address = self.dbg_reg_ve8t_w.CFG_REG_BASE + field.offset
            raw = await self.read_registers(address, 6)
            if len(raw) == 12:
                self._hvip_config_range_supported = True
                return {
                    ch: value
                    for ch, value in zip(HVIP_VE8T_CHANNEL_ORDER, unpack("<3f", raw))
                    if self._valid_hvip_voltage(value)
                }
            if self._hvip_config_range_supported is None:
                self._hvip_config_range_supported = False
        # Команда 17 копирует массив float из памяти МК без перестановки байтов.
        raw = await self.read_registers(self.dbg_reg_ve8t_r.CM_DBG_GET_DESIRED_HVIP, 6)
        voltages = {}
        if len(raw) == 12:
            voltages = {
                ch: value
                for ch, value in zip(HVIP_VE8T_CHANNEL_ORDER, unpack("<3f", raw))
                if self._valid_hvip_voltage(value)
            }
        if len(voltages) == len(HVIP_VE8T_CHANNEL_ORDER):
            return voltages
        raw_config = await self.read_registers(self.dbg_reg_ve8t_r.CMD_DBG_GET_CFG, CFG_VE8T.span)
        if len(raw_config) != 2 * CFG_VE8T.span:
            return voltages
        config = CFG_VE8T.decode(raw_config)
        for index, ch in enumerate(HVIP_VE8T_CHANNEL_ORDER):
            value = config[f"hvip_voltage{index}"]
            if ch not in voltages and self._valid_hvip_voltage(value):
                voltages[ch] = value
        return voltages

    async def read_hvip_pwm_limits(self) -> dict[int, float]:
        """Прочитать пределы ШИМ VE8T из конфигурации каналов."""
        names = [f"hvip_pwm_max{index}" for index in range(len(HVIP_VE8T_CHANNEL_ORDER))]
        first = CFG_VE8T.field(names[0])
        assert first is not None
        count = CFG_VE8T.span - first.offset
        config = {}
        if self._hvip_config_range_supported is True:
            address = self.dbg_reg_ve8t_w.CFG_REG_BASE + first.offset
            raw = await self.read_registers(address, count)
            if len(raw) == 2 * count:
                config = CFG_VE8T.decode(raw, start=first.offset)
        if not config:
            raw = await self.read_registers(self.dbg_reg_ve8t_r.CMD_DBG_GET_CFG, CFG_VE8T.span)
            if len(raw) != 2 * CFG_VE8T.span:
                return {}
            config = CFG_VE8T.decode(raw)
        return {
            ch: config[name]
            for ch, name in zip(HVIP_VE8T_CHANNEL_ORDER, names)
            if isfinite(config[name]) and config[name] >= 0
        }

    @staticmethod
    def _valid_hvip_voltage(value: float) -> bool:
        return isfinite(value) and (value == 0 or value >= 2 ** -126)

    async def _write_hvip_config_fields(self, ch: int, values: dict[str, float]) -> bytes:
        """Записать поля канала в структуру конфигурации по отдельным адресам."""
        index = HVIP_VE8T_CHANNEL_ORDER.index(ch)
        names = {"voltage_desired": "hvip_voltage", "pwm": "hvip_pwm_val", "pwm_max": "hvip_pwm_max"}
        writes = []
        for name, value in values.items():
            field = CFG_VE8T.field(f"{names[name]}{index}")
            assert field is not None
            try:
                words = list(unpack(">2H", pack("<f", value)))
            except OverflowError:
                return b"-1"
            writes.append((self.dbg_reg_ve8t_w.CFG_REG_BASE + field.offset, words))
        result = b""
        for address, words in writes:
            result = await self.write_registers(address, words)
            if result == b"-1":
                break
        return result

    async def write_hvip(self, ch: int, values: dict[str, float]) -> bytes:
        """Записать режим и уставки канала через команды VE8T."""
        selectors = (self.CHERENKOV_CH_VOLTAGE, self.SIPM_CH_VOLTAGE, self.PIPS_CH_VOLTAGE)
        if ch not in HVIP_VE8T_CHANNEL_ORDER or values.keys() - self.HVIP_WRITABLE_FIELDS:
            return b"-1"
        mode = values.get("mode")
        if mode is not None and mode not in (0, 1):
            return b"-1"
        setpoints = {field: value for field, value in values.items() if field != "mode"}
        if any(not isfinite(value) or value < 0 for value in setpoints.values()):
            return b"-1"

        result = b""
        if setpoints:
            async with self._hvip_setpoint_lock:
                result = await self._write_hvip_setpoints(ch, setpoints)
                if result == b"-1":
                    return result
        if mode is not None:
            result = await self.write_registers(
                self.dbg_reg_ve8t_w.CMD_HVIP_ON_OFF, [selectors[ch], int(mode)],
            )
        return result

    async def _write_hvip_setpoints(self, ch: int, setpoints: dict[str, float]) -> bytes:
        if self._hvip_config_range_supported is None:
            await self.read_hvip_desired_voltage()
        if self._hvip_config_range_supported:
            return await self._write_hvip_config_fields(ch, setpoints)
        if "pwm_max" in setpoints:
            self.logger.error("VE8T: для записи предела ШИМ нужен прямой доступ к регистрам конфигурации")
            return b"-1"
        return await self._write_hvip_legacy_setpoints(ch, setpoints)

    async def _write_hvip_legacy_setpoints(self, ch: int, setpoints: dict[str, float]) -> bytes:
        current = await self.read_hvip_setpoints()
        if not current:
            self.logger.error("VE8T: не удалось прочитать текущий ШИМ для команды 6")
            return b"-1"
        current[ch].update(setpoints)
        missing = [channel for channel, fields in current.items() if "voltage_desired" not in fields]
        if missing:
            self.logger.error(f"VE8T: команда 6 не отправлена, нет уставок напряжения каналов {missing}")
            return b"-1"
        try:
            payload = pack("<6f", *(
                current[channel][field]
                for field in ("voltage_desired", "pwm")
                for channel in HVIP_VE8T_CHANNEL_ORDER
            ))
        except OverflowError:
            return b"-1"
        return await self.write_registers(self.dbg_reg_ve8t_w.CM_DBG_SET_VOLTAGE, list(unpack(">12H", payload)))

    async def write_config(self, values: dict[str, float]) -> None:
        """Передать всю структуру конфигурации одной командой обновления."""
        blocks = CFG_VE8T.encode(values)
        if len(blocks) != 1 or blocks[0][0] != 0 or len(blocks[0][1]) != CFG_VE8T.span:
            raise ValueError("Для записи ЦМ VE8T нужен полный кадр конфигурации")
        async with self._hvip_setpoint_lock:
            reply = await self.write_registers(self.dbg_reg_ve8t_w.CM_DBG_UPDATE_CFG, blocks[0][1])
            if reply == b"-1":
                raise ValueError("ЦМ VE8T не подтвердил запись конфигурации")

    @mb_encode
    async def read_registers(self, address: int, count: int) -> ModbusResponse:
        return await self.client.read_holding_registers(
            address,
            count,
            slave=self.CM_ID,
        )

    @mb_encode
    async def write_registers(self, address: int, values: list[int]) -> ModbusResponse:
        """Записать значения в регистры ЦМ подряд, начиная с адреса.

        Args:
            address (int): адрес первого регистра.
            values (list[int]): значения регистров (по 16 бит).
        """
        return await self.client.write_registers(
            address,
            values,
            slave=self.CM_ID,
        )

class ModbusMPPCommand(ModbusReg):
    device_name = "МПП"

    """Регистр 0x00 ..... 0x00 0x01
                            |    |—команда МПП
                            |—канал МПП (0, 1) 

    Args:
        ModbusReg (_type_): внутренние постоянные окружения
    """
    def __init__(self, client, *args, log_enabled: bool = True):
        super().__init__()
        self.client: AsyncModbusSerialClient = client
        self.logger = logger if log_enabled else _NoopLogger()
        self.MPP_ID = args[0] if args else ModbusReg.MPP_ID

    async def read_oscill(self, ch: int = 0):
        all_data = bytearray()
        for offset in range(0, 512, 64):
            reg_addr = (self.mpp_reg.OSCILL_CH1 if ch == 1 else self.mpp_reg.OSCILL_CH0) + offset
            result = await self.read_oscill_chunk(reg_addr)
            if result == b"-1":
                return result
            all_data.extend(result)
        return bytes(all_data)

    @mb_encode
    async def read_oscill_chunk(self, reg_addr: int) -> ModbusResponse:
        return await self.client.read_holding_registers(
            reg_addr,
            64,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_hist_32(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_HIST_16,
            12,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_hist_16(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_HIST_32,
            6,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_mpp_reg_struct(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_STRUCT,
            24,
            slave=self.MPP_ID,
        )
        
    @mb_encode
    async def write_mpp_ctrl_reg(self, values: list[int] | int) -> ModbusResponse:
        return await self.client.write_registers(
            self.mpp_reg.MPP_CTRL,
            values,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def read_mpp_ctrl_reg(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_CTRL,
            1,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_ddin(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.DDIN_PEACK,
            1,
            slave=self.MPP_ID,
        )
        
    @mb_encode
    async def get_tmp_count(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.TMPCOUNT,
            1,
            slave=self.MPP_ID,
        )
        
    @mb_encode
    async def get_acq1(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.ACQ1_PEACK,
            1,
            slave=self.MPP_ID,
        )
        
    @mb_encode
    async def get_acq2(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.ACQ2_PEACK,
            1,
            slave=self.MPP_ID,
        )

    async def calibrate_ACQ(self) -> ModbusResponse:
        return await self.write_mpp_ctrl_reg(self.mpp_reg.CALIBR_ALL_CH)
    
    async def issue_waveform(self) -> ModbusResponse:
        """Выдать waveform
        Returns:
            bytes
        """
        return await self.write_mpp_ctrl_reg(self.mpp_reg.MPP_CTRL_ISSUE_WAVEFORM)

    async def start_measure(self, ch: Optional[int] = None, on: Optional[int] = 1) -> ModbusResponse:
        if ch:
            state_measure = (self.mpp_reg.MPP_START_MEASURE if on else self.mpp_reg.MPP_STOP_MEASURE).copy()
            state_measure[0] = ch & 0xFF << 8 | state_measure[0] & 0xFFFF
        else:
            state_measure = self.mpp_reg.MPP_START_MEASURE if on else self.mpp_reg.MPP_STOP_MEASURE

        result = await self.write_mpp_ctrl_reg(state_measure)
        if result == b"-1":
            return result

        result = await self.read_mpp_ctrl_reg()
        if result == b"-1":
            return result

        if on:
            result = await self.issue_waveform() if ch else await self.write_mpp_ctrl_reg(0x0009)
            if result == b"-1":
                return result
            result = await self.read_mpp_ctrl_reg()

        return result

    @mb_encode
    async def get_hist32(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_HIST_32,
            12,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_hist16(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_HIST_16,
            6,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_hcp_hist(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_HIST_HCP,
            5,
            slave=self.MPP_ID,
        )

    async def clear_hcp_hist(self):
        return await self.write_mpp_ctrl_reg(self.mpp_reg.MPP_TRIG_CNT_CLEAR)
    
    async def clear_hist(self):
        return await self.write_mpp_reg_hist_32([0] * 18)

    @mb_encode
    async def write_mpp_reg_hist_32(self, values: list[int]) -> ModbusResponse:
        return await self.client.write_registers(
            self.mpp_reg.MPP_HIST_32,
            values,
            slave=self.MPP_ID,
        )
        
    async def waveform_release(self):
        return await self.write_mpp_ctrl_reg(0x09)

    async def start_measure_forced(self, ch: Optional[int] = None) -> ModbusResponse:
        cmd = ((ch << 8) & 0xFFFF | self.mpp_reg.MPP_START_MEASURE_FORCED) if ch else self.mpp_reg.MPP_START_MEASURE_FORCED
        return await self.write_mpp_ctrl_reg(cmd)

    async def stop_measure(self, ch: int|None = None) -> ModbusResponse:
        cmd = self.mpp_reg.MPP_STOP_MEASURE.copy()
        if ch:
            cmd[0] = ch << 8 & 0xFFFF | cmd[0]
        return await self.write_mpp_ctrl_reg(cmd)

    async def set_hh(self, hh: list[int]) -> bytes:
        if len(hh) not in (8, 32):
            self.logger.error("Len hh должен быть 8 или 32")
            return b'-1'
        result = await self.write_mpp_reg_hh(hh)
        if result == b"-1":
            return b"-1"
        await asyncio.sleep(0.1)
        return await self.write_mpp_ctrl_reg(0x08) # type: ignore

    async def set_trig_sel(self, trig_sel: int) -> ModbusResponse:
        cmd = [self.mpp_reg.MPP_TRIG_SEL, trig_sel]
        return await self.write_mpp_ctrl_reg(cmd)

    @mb_encode
    async def write_mpp_reg_hh(self, hh: list[int]) -> ModbusResponse:
        return await self.client.write_registers(
            self.mpp_reg.MPP_HH,
            hh,
            slave=self.MPP_ID,
        )

    async def set_level(self, lvl: int, ch: Optional[int] = None) -> ModbusResponse:
        cmd: list[int] = [self.mpp_reg.MPP_LEVEL_TRIG, lvl]
        if ch:
            cmd[0] = ch & 0xFFFF << 8 | cmd[0] & 0xFFFF
        return await self.write_mpp_ctrl_reg(cmd)

    @mb_encode
    async def get_hh(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_HH,
            32,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_mpp_trig_sel(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_REG_TRIG_SEL,
            1,
            slave=self.MPP_ID,
        )

    @mb_encode
    async def get_level(self) -> ModbusResponse:
        return await self.client.read_holding_registers(
            self.mpp_reg.MPP_LEVEL,
            1,
            slave=self.MPP_ID,
        )

