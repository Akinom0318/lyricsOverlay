"""Two ink schemes. Everything visible derives from one of these.

"white" is for dark wallpapers: white text, white handle, white outline, with a dark
shadow behind the text and a dark menu so the small UI stays readable. "black" is the
exact inverse.
"""
from PySide6.QtGui import QColor

THEMES = {
    "white": {
        "text": "rgba(255,255,255,238)",
        "text_dim": "rgba(255,255,255,110)",
        "handle": QColor(255, 255, 255, 235),
        # Opposite ink, so the square never vanishes into a same-coloured
        # wallpaper after an ink flip.
        "handle_edge": QColor(0, 0, 0, 220),
        "outline": QColor(255, 255, 255, 210),
        "shadow": QColor(0, 0, 0, 230),
        "menu_bg": "#1e1e1e",
        "menu_fg": "#ededed",
        "menu_border": "#454545",
        "menu_highlight": "#1db954",
        "menu_dim": "#8d8d8d",
        "groove": "#4a4a4a",
        "knob": "#ededed",
    },
    "black": {
        "text": "rgba(0,0,0,242)",
        "text_dim": "rgba(0,0,0,120)",
        "handle": QColor(0, 0, 0, 235),
        "handle_edge": QColor(255, 255, 255, 220),
        "outline": QColor(0, 0, 0, 210),
        "shadow": QColor(255, 255, 255, 235),
        "menu_bg": "#f5f5f5",
        "menu_fg": "#141414",
        "menu_border": "#b8b8b8",
        "menu_highlight": "#1db954",
        "menu_dim": "#6b6b6b",
        "groove": "#c2c2c2",
        "knob": "#141414",
    },
}


def get(ink):
    return THEMES.get(ink, THEMES["white"])


def other(ink):
    return "black" if ink == "white" else "white"


def menu_stylesheet(palette):
    return f"""
        QMenu {{
            background: {palette['menu_bg']};
            color: {palette['menu_fg']};
            border: 1px solid {palette['menu_border']};
            padding: 4px;
        }}
        QMenu::item {{ padding: 5px 18px; }}
        QMenu::item:selected {{ background: {palette['menu_highlight']}; color: #fff; }}
        QMenu::separator {{ height: 1px; background: {palette['menu_border']}; margin: 4px 2px; }}
        QLabel {{ color: {palette['menu_dim']}; background: transparent; }}
        QSlider::groove:horizontal {{
            height: 4px; background: {palette['groove']}; border-radius: 2px;
        }}
        QSlider::handle:horizontal {{
            width: 12px; margin: -5px 0; border-radius: 6px;
            background: {palette['knob']};
        }}
        QPushButton {{
            background: transparent;
            color: {palette['menu_fg']};
            border: 1px solid {palette['menu_border']};
            border-radius: 4px;
            padding: 3px 0px;
        }}
        QPushButton:hover {{ background: {palette['menu_highlight']}; color: #fff; }}
        QPushButton:pressed {{ background: {palette['menu_highlight']}; color: #fff; }}
    """
