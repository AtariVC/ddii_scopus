"""Журнал событий на базе dark_pro_widgets.LogView.

API:
* ``EventLogWidget(parent=None)`` — журнал событий с фильтрами и управлением RX/TX.
* ``EventLogView(parent=None, max_entries=1000)`` — LogView с ограничением истории.
* ``EventLogView.set_filters(levels)`` — выбранные уровни; ``None`` включает все.
"""

from pathlib import Path

from PyQt6.QtCore import QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFocusEvent, QFont, QFontInfo, QMouseEvent, QPaintEvent, QPainter
from PyQt6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QLayout, QLayoutItem, QSizePolicy, QStyle, QStyleOptionButton,
    QStylePainter, QVBoxLayout, QWidget,
)
from qtpy.uic import loadUi

from dark_pro_widgets import LogView, PrimaryButton, theme

from app.src.components.log.config import (
    MODBUS_TRACE_LEVELS, log_init, modbus_capture_levels, set_modbus_capture_levels,
)
from app.src.components.log.qt_sink import ConsoleLogSink

_LEVEL_LABELS = {"WARNING": "WARN", "ERROR": "ERR", "CRITICAL": "CRIT", "SUCCESS": "OK"}
_LEVEL_PALETTE = {  # текст и индикатор, фон, рамка
    "ALL": ("#FFFFFF", "#2563C9", "#4A9EFF"),
    "DEBUG": ("#C6CAD3", "#282E37", "#576275"),
    "INFO": ("#8FC0FF", "#232E3F", "#4A79B8"),
    "OK": ("#3FB950", "#16281B", "#368046"),
    "WARN": ("#E3B341", "#2A2414", "#8B6B2B"),
    "ERR": ("#EC6A5E", "#2A1817", "#A44E45"),
    "CRIT": ("#F0616D", "#371B23", "#BE5666"),
    "RX": ("#A78BFA", "#251E36", "#7561A0"),
    "TX": ("#E879A0", "#301D2A", "#9A5470"),
}
_FILTER_ORDER = {"DEBUG": 0, "INFO": 1, "SUCCESS": 2, "WARNING": 3, "ERROR": 4, "RX": 5, "TX": 6}
_FILTER_TOOLTIPS = {
    "ALL": "Показать или скрыть все обычные уровни журнала",
    "RX": "Показывать входящие данные Modbus в журнале и консоли, сохранять в log/serial",
    "TX": "Показывать исходящие данные Modbus в журнале и консоли, сохранять в log/serial",
}
_FILTER_SPACING = 6
_FILTER_PADDING = 9
_INDICATOR_SIZE = 6
_INDICATOR_GAP = 6


def _log_font_family() -> str:
    font = QFont(theme.MONO_FAMILY.split(",")[0].strip())
    font.setStyleHint(QFont.StyleHint.Monospace)
    return QFontInfo(font).family()


class _LogFilterButton(PrimaryButton):
    """Кнопка с индикатором, который отражает её состояние checked."""

    def __init__(self, label: str, level: str, font_family: str, parent: QWidget) -> None:
        super().__init__(label, variant="neutral", compact=True, parent=parent)
        palette_key = level if level == "ALL" else label
        color, fill, border = _LEVEL_PALETTE.get(palette_key, _LEVEL_PALETTE["DEBUG"])
        self._indicator_color = QColor(color)
        self._keyboard_focus = False
        self.setMinimumHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(f"""
            QPushButton {{
                color: #A5ADBA;
                background-color: #1B1C20;
                border: 1px solid #3D424B;
                border-radius: 16px;
                padding: 0 {_FILTER_PADDING}px 0 {_FILTER_PADDING + _INDICATOR_SIZE + _INDICATOR_GAP}px;
                font-family: "{font_family}";
                font-size: 11px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton:checked {{ color: {color}; background-color: {fill}; border-color: {border}; }}
            QPushButton:hover {{ border-color: {color}; }}
            QPushButton:focus {{ border-color: #8FC0FF; }}
        """)

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        reason = event.reason()
        self._keyboard_focus = reason in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        ) or (
            reason == Qt.FocusReason.OtherFocusReason
            and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange)
        )
        super().focusInEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._keyboard_focus = False
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        option = QStyleOptionButton()
        self.initStyleOption(option)
        if not self._keyboard_focus:
            option.state &= ~QStyle.StateFlag.State_HasFocus

        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dot = QRectF(1 + _FILTER_PADDING, (self.height() - _INDICATOR_SIZE) / 2,
                     _INDICATOR_SIZE, _INDICATOR_SIZE)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._indicator_color)
        else:
            painter.setPen(QColor("#727B8A"))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            dot.adjust(0.5, 0.5, -0.5, -0.5)
        painter.drawEllipse(dot)


class _FilterLayout(QLayout):
    """Переносит фильтры и группу трассировки по строкам."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(_FILTER_SPACING)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[index] if 0 <= index < self.count() else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < self.count():
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), measure_only=True)

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.sizeHint())
        return size

    def sizeHint(self) -> QSize:  # noqa: N802
        gaps = max(0, self.count() - 1) * self.spacing()
        width = sum(item.sizeHint().width() for item in self._items)
        return QSize(width + gaps, self.minimumSize().height())

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, measure_only=False)

    def _arrange(self, rect: QRect, *, measure_only: bool) -> int:
        left = rect.x() + max(0, rect.width() - self.sizeHint().width())
        x, y = left, rect.y()
        row_height = 0
        for item in self._items:
            size = item.sizeHint()
            if x > left and x + size.width() > rect.x() + rect.width():
                x = left
                y += row_height + self.spacing()
                row_height = 0
            if not measure_only:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width() + self.spacing()
            row_height = max(row_height, size.height())
        return y - rect.y() + row_height


class EventLogView(LogView):
    """Оформление LogView с ограниченной историей и буквальным выводом сообщений."""

    def __init__(self, parent=None, max_entries: int = 1000) -> None:
        super().__init__(parent)
        self._max_entries = max(1, max_entries)
        self._selected_levels: frozenset[str] | None = None
        self._font_family = _log_font_family()

    def _build_row(self, time: str, level: str, message: str) -> QWidget:
        level_label = _LEVEL_LABELS.get(level, level)
        row = super()._build_row(time, level_label, message)
        badge = row.layout().itemAt(1).widget()
        color, fill, _ = _LEVEL_PALETTE.get(level_label, _LEVEL_PALETTE["DEBUG"])
        badge.setFixedWidth(42)
        badge.setStyleSheet(
            f'color: {color}; background-color: {fill}; border-radius: 3px; padding: 1px 0; '
            f'font-family: "{self._font_family}"; font-size: 11px; font-weight: 600;'
        )
        for label in row.findChildren(QLabel):
            label.setTextFormat(Qt.TextFormat.PlainText)
        return row

    def add(self, time: str, level: str, message: str) -> None:
        super().add(time, level, message)
        stored_level, row = self._rows[-1]
        row.setVisible(self._selected_levels is None or stored_level in self._selected_levels)
        while len(self._rows) > self._max_entries:
            _, row = self._rows.pop(0)
            self._vbox.removeWidget(row)
            row.deleteLater()

    def set_filters(self, levels: set[str] | None) -> None:
        """Показать выбранные уровни; None — все, пустое множество — ни одного."""
        self._selected_levels = None if levels is None else frozenset(level.upper() for level in levels)
        for level, row in self._rows:
            row.setVisible(self._selected_levels is None or level in self._selected_levels)

    def set_filter(self, level: str) -> None:
        """Сохранить совместимость с одиночным фильтром LogView."""
        self.set_filters(None if level.upper() == "ALL" else {level})

    def clear(self) -> None:
        """Очистить историю и освободить виджеты строк."""
        for _, row in self._rows:
            self._vbox.removeWidget(row)
            row.deleteLater()
        self._rows.clear()


class EventLogWidget(QWidget):
    """Поток событий с фильтрами уровней и переключателями трассировки Modbus."""

    filter_container: QWidget
    trace_filter_group: QWidget
    trace_separator: QWidget
    layout_trace_filters: QHBoxLayout
    layout_log: QVBoxLayout
    label_title: QLabel

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        loadUi(Path(__file__).with_suffix(".ui"), self)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"#EventLogWidget {{ background: {theme.PANEL_BG}; border: 1px solid {theme.BORDER}; "
            "border-radius: 8px; }"
        )
        self.label_title.setStyleSheet(
            f"color: {theme.TEXT}; font-family: {theme.FONT_FAMILY}; font-size: 14px; font-weight: 600;"
        )
        self.filter_container.setStyleSheet(
            "QWidget#filter_container, QWidget#trace_filter_group { background-color: transparent; }"
        )
        self.trace_separator.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.trace_separator.setStyleSheet(f"QWidget#trace_separator {{ background-color: {theme.BORDER}; }}")
        self.layout_filters = _FilterLayout(self.filter_container)
        self._font_family = _log_font_family()
        self.log_view = EventLogView()
        self.layout_log.addWidget(self.log_view)
        self._filters = QButtonGroup(self)
        self._filters.setExclusive(False)
        self._filters.buttonClicked.connect(self._on_filter_changed)
        self.sink = ConsoleLogSink(log_init(), self, extra_levels=MODBUS_TRACE_LEVELS)
        self.sink.entriesReady.connect(self.log_view.load)
        self.sink.levelsChanged.connect(self._set_levels)
        self._set_levels(self.sink.levels())

    def _set_levels(self, levels: tuple[str, ...]) -> None:
        buttons = self._filters.buttons()
        select_all = not buttons or any(button.property("log_level") == "ALL" and button.isChecked()
                                        for button in buttons)
        selected = {button.property("log_level") for button in buttons if button.isChecked()}
        capture = modbus_capture_levels()
        self.layout_filters.removeWidget(self.trace_filter_group)
        for button in buttons:
            layout = (self.layout_trace_filters if button.parentWidget() is self.trace_filter_group
                      else self.layout_filters)
            self._filters.removeButton(button)
            layout.removeWidget(button)
            button.deleteLater()
        ordered_levels = sorted(
            levels, key=lambda level: (level in MODBUS_TRACE_LEVELS, _FILTER_ORDER.get(level, len(_FILTER_ORDER)))
        )
        for level in ("ALL", *ordered_levels):
            label = "Все" if level == "ALL" else _LEVEL_LABELS.get(level, level)
            is_trace = level in MODBUS_TRACE_LEVELS
            parent = self.trace_filter_group if is_trace else self.filter_container
            button = _LogFilterButton(label, level, self._font_family, parent)
            button.setCheckable(True)
            button.setProperty("log_level", level)
            button.setToolTip(_FILTER_TOOLTIPS.get(level, ""))
            self._filters.addButton(button)
            if label == "CRIT":
                # Сохраняем управление записями CRIT через кнопку «Все».
                button.hide()
            elif is_trace:
                self.layout_trace_filters.addWidget(button)
            else:
                self.layout_filters.addWidget(button)
            button.setChecked(level in capture if is_trace else select_all or level in selected)
        has_trace_filters = self.layout_trace_filters.count() > 0
        if has_trace_filters:
            self.layout_filters.addWidget(self.trace_filter_group)
        self.trace_filter_group.setVisible(has_trace_filters)
        self._sync_filters()

    def _on_filter_changed(self, button) -> None:
        level = button.property("log_level")
        if level == "ALL":
            for level_button in self._filters.buttons():
                if level_button.property("log_level") not in MODBUS_TRACE_LEVELS:
                    level_button.setChecked(button.isChecked())
        elif level in MODBUS_TRACE_LEVELS:
            set_modbus_capture_levels({item.property("log_level") for item in self._filters.buttons()
                                       if item.isChecked()})
        self._sync_filters()

    def _sync_filters(self) -> None:
        buttons = self._filters.buttons()
        levels = {button.property("log_level") for button in buttons
                  if button.property("log_level") != "ALL"}
        selected = {button.property("log_level") for button in buttons
                    if button.property("log_level") != "ALL" and button.isChecked()}
        normal_levels = levels.difference(MODBUS_TRACE_LEVELS)
        select_all = bool(normal_levels) and selected.intersection(normal_levels) == normal_levels
        for button in buttons:
            if button.property("log_level") == "ALL":
                button.setChecked(select_all)
        self.log_view.set_filters(selected)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.sink.close()
        super().closeEvent(event)


if __name__ == "__main__":
    from dark_pro_widgets.core import preview

    preview(EventLogWidget, title="Журнал событий", size=(1100, 550))
