"""Описания кадров прибора в одном месте + реестр по ключу.

Каждый кадр (:class:`~app.src.components.frames.codec.Frame`) — декларативная
раскладка регистров одного логического блока прибора. ``offset`` поля совпадает с
номером регистра в прошивке внутри блока (address = BASE + ch*NUMBER + offset).

Кадры выбираются по ключу через :data:`FRAMES`. Для Modbus-чтения ключ известен на
месте вызова (ты сам читаешь конкретное окно), поэтому «сниффинг» не нужен. Если
появится самоописывающий кадр — рядом можно завести дискриминатор (поле-тип →
ключ) и роутить по нему; сейчас такого нет.

Публичное:
* ``HVIP`` — кадр одного канала HVIP (17 регистров, MODE…PID_ERROR).
* ``FRAMES: dict[str, Frame]`` — реестр всех кадров по ``frame.key``.
"""
from __future__ import annotations

from app.src.components.frames.codec import F32, I16, MASK, U16, Field, FieldType, Frame

# HVIP: один канал, регистры MB_HVIP_REG_* (offset == reg внутри канала).
# Масштаб *X100 → 0.01, *X10000 → 0.0001; STATE — битовая маска (scale=1).
HVIP = Frame(
    key="hvip",
    fields=(
        Field("mode",             0,  U16,           access="rw"),
        Field("state",            1,  MASK,          access="r"),   # маска HVIP_STATE_*
        Field("pwm_raw",          2,  U16,           access="rw"),
        Field("pwm",              3,  U16, 0.01, "%", access="rw"),
        Field("pwm_max",          4,  U16, 0.01, "%", access="rw"),
        Field("v_fb",             5,  U16, 0.01, "В", access="r"),
        Field("voltage",          6,  U16, 0.01, "В", access="r"),   # V_HV
        Field("voltage_desired",  7,  U16, 0.01, "В", access="rw"),  # уставка V_HV_DESIRED
        Field("current",          8,  U16, 0.01, "мА", access="r"),
        Field("max_current",      9,  U16, 0.01, "мА", access="rw"),
        Field("flag_overvolt",   10,  U16,           access="r"),
        Field("pid_k",           11,  U16, 0.0001,   access="rw"),
        Field("pid_p",           12,  U16, 0.0001,   access="rw"),
        Field("pid_i",           13,  U16, 0.0001,   access="rw"),
        Field("pid_d",           14,  U16, 0.0001,   access="rw"),
        Field("pid_reaction_max",15,  U16, 0.0001,   access="rw"),
        Field("pid_error",       16,  I16, 0.01,     access="r"),   # знаковый
    ),
)

# три канала по 14 байт
# hv_mode занимает первый байт последнего регистра канала, второй байт — выравнивание.
_U8_LOW = FieldType(1, lambda words: words[0] & 0xFF, lambda value: [int(value) & 0xFF])

# Массивы VE8T идут в порядке CH, PIPS, SiPM. Здесь указаны номера каналов приложения.
HVIP_VE8T_CHANNEL_ORDER = (0, 2, 1)

HVIP_VE8T = Frame(
    key="hvip_ve8t",
    fields=(
        *(
            field
            for ch, offset in zip(HVIP_VE8T_CHANNEL_ORDER, (10, 17, 24))
            for field in (
                Field(f"voltage_{ch}", offset, F32, unit="В", swap_32=True),
                Field(f"pwm_{ch}", offset + 2, F32, unit="%", swap_32=True),
                Field(f"current_{ch}", offset + 4, F32, unit="мА", swap_32=True),
                Field(f"mode_{ch}", offset + 6, _U8_LOW),
            )
        ),
    ),
    byte_order="little",
)


def decode_hvip_ve8t(raw: bytes) -> dict[int, dict[str, float]]:
    """Разобрать полный кадр VE8T в поля телеметрии по номеру канала."""
    if len(raw) != 2 * HVIP_VE8T.span:
        return {}
    decoded = HVIP_VE8T.decode(raw)
    return {
        ch: {name: decoded[f"{name}_{ch}"] for name in ("voltage", "current", "pwm", "mode")}
        for ch in HVIP_VE8T_CHANNEL_ORDER
    }


CFG_VE8T = Frame(
    key="cfg_ve8t",
    fields=(
        Field("head",               0, U16, access="rw"),
        Field("mpp_level_trig",     1, U16, access="rw"),
        *(Field(f"mpp_HH{i}",       2+i, U16, access="rw")
          for i in range(0, 32)),
        *(Field(f"hvip_pwm_val{i}", 34+i*2, F32, access="rw", swap_32=True)
          for i in range(0, 3)),
        *(Field(f"hvip_voltage{i}", 40+i*2, F32, access="rw", swap_32=True)
          for i in range(0, 3)),
        Field("mpp_id",             46, U16, access="rw"),
        Field("interval_measure_s", 47, U16, access="rw"),
        *(Field(f"hvip_pwm_max{i}", 48+i*2, F32, access="rw", swap_32=True)
                  for i in range(0, 3)),
    ),
    byte_order = "little"
)

# Сюда добавляются остальные кадры прибора (системные, конфиг и т.п.):
# SYSTEM = Frame(key="system", fields=(...))

# Реестр: ключ кадра -> кадр. Выбор парсера = FRAMES[key].
FRAMES: dict[str, Frame] = {frame.key: frame for frame in (HVIP, CFG_VE8T,)}
