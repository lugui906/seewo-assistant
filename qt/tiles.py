from PySide6.QtWidgets import QToolButton, QSizePolicy
from PySide6.QtCore import Qt, QSize


class TileButton(QToolButton):
    """大屏功能块：图标在上、文字在下，整块都能点。

    尺寸按屏幕自动缩放（见 ui.sf()）：小屏紧凑、教室大屏放大。
    """

    def __init__(self, text, icon_name, w=None, h=76, icon_size=30, font_size=11.5):
        super().__init__()
        import icons
        import ui as _ui
        k = _ui.sf()
        self.setText(text)
        px = int(round(icon_size * k))
        self.setIcon(icons.icon(icon_name, px, "#2B3A55"))
        self.setIconSize(QSize(px, px))
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(int(round(h * k)))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        if w:
            self.setFixedWidth(int(round(w * k)))
        self.setFont(_ui.font(font_size, True))
        rad = int(round(10 * k))
        self.setStyleSheet(
            "QToolButton {"
            " background: #FFFFFF; border: 1px solid #D9DEE8; border-radius: %dpx;"
            " padding: %dpx %dpx; color: #1A1F29;"
            "}"
            "QToolButton:hover { background: #F4F8FF; border-color: #A8C2F5; }"
            "QToolButton:pressed { background: #E6EFFE; border-color: #8FB0F2; }"
            % (rad, int(4 * k), int(4 * k))
        )
