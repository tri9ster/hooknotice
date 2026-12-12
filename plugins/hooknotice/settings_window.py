#!/usr/bin/env python3
"""hooknotice の設定画面（PySide6）。

通知の ⚙ ボタンと、スラッシュコマンド /hooknotice-settings から開く。config.json だけを書き換え、
通知は1件ごとに設定を読み直すので、保存すると次の通知から反映される（Claude Code の再起動は不要）。
"""
from __future__ import annotations

import os
import subprocess
import sys

from hooknotice_config import (
    DEFAULT_DELAY_SECONDS,
    DEFAULT_EXPAND_SCALE,
    DEFAULT_FONT_SCALE,
    DEFAULT_READING_CPM,
    DEFAULT_WIDTH,
    DELAY_RANGE,
    EXPAND_SCALE_RANGE,
    FONT_SCALE_RANGE,
    LANGUAGES,
    LINE_LIMIT_RANGE,
    READING_CPM_RANGE,
    READING_DELAY_MAX,
    SCENES,
    WIDTH_RANGE,
    auto_line_limit,
    load_config,
    save_config,
)
from messages import title as message_title, tr
from platform_support import (
    SOUND_FILE_SUFFIXES,
    list_system_sounds,
    play_sound,
    popen_flags,
    state_dir,
    system_sound_dir,
    system_sound_path,
    use_utf8_stdio,
)

from PySide6.QtCore import QLockFile, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

NOTIFY_WINDOW_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notify_window.py")
LOCK_PATH = state_dir() / "settings.lock"


class SettingsWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(tr("settings.window_title"))
        config = load_config()

        outer = QVBoxLayout(self)
        # よく変える「通知する場面」を最初のタブにし、一覧にタブの高さをすべて使う
        tabs = QTabWidget()
        tabs.addTab(self._make_scene_tab(config), tr("settings.group_scenes"))
        tabs.addTab(self._make_display_tab(config), tr("settings.group_display"))
        tabs.addTab(self._make_sound_tab(config), tr("settings.group_sound"))
        tabs.currentChanged.connect(lambda _index: QTimer.singleShot(0, self._fit_display_group))
        outer.addWidget(tabs, 1)

        self._status = QLabel("")
        self._status.setStyleSheet("color: gray;")
        buttons = QHBoxLayout()
        test_button = QPushButton(tr("settings.test"))
        test_button.setToolTip(tr("settings.test_tooltip"))
        test_button.clicked.connect(self._show_test)
        save_button = QPushButton(tr("settings.save"))
        save_button.setDefault(True)
        save_button.clicked.connect(self._save)
        close_button = QPushButton(tr("settings.close"))
        close_button.clicked.connect(self.close)
        buttons.addWidget(test_button)
        buttons.addWidget(self._status, 1)
        buttons.addWidget(close_button)
        buttons.addWidget(save_button)
        outer.addLayout(buttons)

        self._saved = self._values()
        # 場面の一覧をなるべくスクロールせずに見渡せる高さにする（画面が低いときは収まる高さまで）
        available = self.screen().availableGeometry().height()
        self.resize(600, min(840, available - 60))

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        QTimer.singleShot(0, self._fit_display_group)  # タブの中の幅は、レイアウトし直したあとで決まる

    def _fit_display_group(self) -> None:
        """「表示」の高さの下限を、今の幅で折り返した高さに合わせる。

        ウィンドウの高さの下限は折り返す前の幅で計算されるので、何もしないと折り返した補足の行が見切れる。
        """
        group = getattr(self, "_display_group", None)
        if group is None or not group.isVisible():  # 表示していないタブの幅は、まだ決まっていない
            return
        height = group.heightForWidth(group.width())
        if height > 0:
            group.setMinimumHeight(height)

    def _make_display_tab(self, config) -> QWidget:
        group = QWidget()
        self._display_group = group
        form = QFormLayout(group)
        # macOS の既定では入力欄の列が広がらず、折り返す補足が狭い幅に押し込まれる
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        # 言語の名前は、どの言語で表示していても読めるようにそれぞれの言語で書く
        self._language = QComboBox()
        for code, name in zip(LANGUAGES, (tr("settings.language_auto"), "日本語", "English")):
            self._language.addItem(name, code)
        self._language.setCurrentIndex(max(0, self._language.findData(config.language)))
        language_column = QVBoxLayout()
        language_column.addWidget(self._language, 0, Qt.AlignLeft)
        language_column.addWidget(_hint_label(tr("settings.language_hint")))
        form.addRow(tr("settings.language"), language_column)

        self._screen = QComboBox()
        self._screen.addItem(tr("settings.screen_primary"), "")
        for screen in QApplication.screens():
            if not screen.name():  # 名前で覚えるので、名前の無いディスプレイは選べない
                continue
            size = screen.geometry().size()
            self._screen.addItem(
                tr("settings.screen_item", name=screen.name(), width=size.width(), height=size.height()), screen.name()
            )
        if self._screen.findData(config.screen) < 0:  # 今はつながっていない。保存しても設定が消えないように残す
            self._screen.addItem(tr("settings.screen_missing", name=config.screen), config.screen)
        self._screen.setCurrentIndex(self._screen.findData(config.screen))
        screen_column = QVBoxLayout()
        screen_column.addWidget(self._screen, 0, Qt.AlignLeft)
        screen_column.addWidget(_hint_label(tr("settings.screen_hint")))
        form.addRow(tr("settings.screen"), screen_column)

        self._width = QSpinBox()
        self._width.setRange(*WIDTH_RANGE)
        self._width.setSingleStep(20)
        self._width.setSuffix(" px")
        self._width.setValue(config.width)
        self._width.valueChanged.connect(self._update_line_limit)
        width_column = QVBoxLayout()  # 列が広がっても入力欄は伸ばさない
        width_column.addWidget(self._width, 0, Qt.AlignLeft)
        width_column.addWidget(_hint_label(tr("settings.width_hint")))
        form.addRow(tr("settings.width", default=DEFAULT_WIDTH), width_column)

        self._font_scale = QSpinBox()
        self._font_scale.setRange(*FONT_SCALE_RANGE)
        self._font_scale.setSingleStep(10)
        self._font_scale.setSuffix(" %")
        self._font_scale.setValue(config.font_scale)
        self._font_scale.valueChanged.connect(self._update_line_limit)
        font_column = QVBoxLayout()
        font_column.addWidget(self._font_scale, 0, Qt.AlignLeft)
        font_column.addWidget(_hint_label(tr("settings.font_scale_hint")))
        form.addRow(tr("settings.font_scale", default=f"{DEFAULT_FONT_SCALE}%"), font_column)

        self._expand_scale = QSpinBox()
        self._expand_scale.setRange(*EXPAND_SCALE_RANGE)
        self._expand_scale.setSingleStep(10)
        self._expand_scale.setSuffix(" %")
        self._expand_scale.setValue(config.expand_scale)
        expand_column = QVBoxLayout()
        expand_column.addWidget(self._expand_scale, 0, Qt.AlignLeft)
        expand_column.addWidget(_hint_label(tr("settings.expand_scale_hint")))
        form.addRow(tr("settings.expand_scale", default=f"{DEFAULT_EXPAND_SCALE}%"), expand_column)

        self._auto_limit = QCheckBox(tr("settings.auto_limit"))
        self._line_limit = QSpinBox()
        self._line_limit.setRange(*LINE_LIMIT_RANGE)
        self._line_limit.setSuffix(tr("settings.chars_suffix"))
        raw = _raw_line_limit()
        self._auto_limit.setChecked(raw is None)
        self._line_limit.setValue(raw if raw is not None else config.command_line_limit)
        self._auto_limit.toggled.connect(self._update_line_limit)
        row = QHBoxLayout()
        row.addWidget(self._auto_limit)
        row.addWidget(self._line_limit)
        row.addStretch(1)
        form.addRow(tr("settings.line_limit"), row)
        self._update_line_limit()

        self._delay_fixed = QRadioButton(tr("settings.delay_fixed"))
        self._delay_reading = QRadioButton(tr("settings.delay_reading"))
        mode_group = QButtonGroup(self)
        mode_group.addButton(self._delay_fixed)
        mode_group.addButton(self._delay_reading)
        (self._delay_reading if config.delay_mode == "reading" else self._delay_fixed).setChecked(True)
        self._delay_reading.toggled.connect(self._update_delay_widgets)
        mode_row = QHBoxLayout()
        mode_row.addWidget(self._delay_fixed)
        mode_row.addWidget(self._delay_reading)
        mode_row.addStretch(1)
        form.addRow(tr("settings.delay_mode"), mode_row)

        self._delay = QSpinBox()
        self._delay.setRange(*DELAY_RANGE)
        self._delay.setSuffix(tr("settings.seconds_suffix"))
        self._delay.setValue(config.delay_seconds)
        # 補足は入力欄の横ではなく下に置く（横だと幅が足りず、折り返した行が見切れる）
        delay_column = QVBoxLayout()
        delay_column.addWidget(self._delay, 0, Qt.AlignLeft)
        self._delay_hint = _hint_label()
        delay_column.addWidget(self._delay_hint)
        form.addRow(tr("settings.delay", default=DEFAULT_DELAY_SECONDS), delay_column)

        self._reading_cpm = QSpinBox()
        self._reading_cpm.setRange(*READING_CPM_RANGE)
        self._reading_cpm.setSingleStep(50)
        self._reading_cpm.setSuffix(tr("settings.cpm_suffix"))
        self._reading_cpm.setValue(config.reading_cpm)
        self._reading_cpm.valueChanged.connect(self._update_delay_widgets)
        cpm_column = QVBoxLayout()
        cpm_column.addWidget(self._reading_cpm, 0, Qt.AlignLeft)
        self._cpm_hint = _hint_label()
        cpm_column.addWidget(self._cpm_hint)
        form.addRow(tr("settings.cpm", default=DEFAULT_READING_CPM), cpm_column)
        self._update_delay_widgets()

        self._suppress_focused = QCheckBox(tr("settings.suppress_focused"))
        self._suppress_focused.setChecked(config.suppress_when_focused)
        suppress_column = QVBoxLayout()
        suppress_column.addWidget(self._suppress_focused)
        suppress_column.addWidget(_hint_label(tr("settings.suppress_focused_hint")))
        form.addRow(tr("settings.suppress_focused_label"), suppress_column)

        self._shrink_animation = QCheckBox(tr("settings.shrink_animation"))
        self._shrink_animation.setChecked(config.click_shrink_animation)
        shrink_column = QVBoxLayout()
        shrink_column.addWidget(self._shrink_animation)
        shrink_column.addWidget(_hint_label(tr("settings.shrink_animation_hint")))
        form.addRow(tr("settings.shrink_animation_label"), shrink_column)
        return _top_aligned(group)

    def _update_delay_widgets(self, *_args) -> None:
        reading = self._delay_reading.isChecked()
        self._reading_cpm.setEnabled(reading)
        if reading:
            self._delay_hint.setText(tr("settings.delay_hint_reading"))
        else:
            self._delay_hint.setText(tr("settings.delay_hint_fixed"))
        example = -(-300 * 60 // self._reading_cpm.value())  # 切り上げ
        self._cpm_hint.setText(tr("settings.cpm_hint", example=example, max=READING_DELAY_MAX))
        self._fit_display_group()  # 補足の行数が変わることがある

    def _make_sound_tab(self, config) -> QWidget:
        group = QWidget()
        column = QVBoxLayout(group)
        self._sound_enabled = QCheckBox(tr("settings.sound_enabled"))
        self._sound_enabled.setChecked(config.sound_enabled)
        self._sound_enabled.toggled.connect(self._update_sound_widgets)
        column.addWidget(self._sound_enabled)

        self._sound_system_radio = QRadioButton(tr("settings.sound_system", dir=system_sound_dir()))
        self._sound_file_radio = QRadioButton(tr("settings.sound_file"))
        source_group = QButtonGroup(self)
        source_group.addButton(self._sound_system_radio)
        source_group.addButton(self._sound_file_radio)
        (self._sound_file_radio if config.sound_source == "file" else self._sound_system_radio).setChecked(True)
        source_group.buttonToggled.connect(self._update_sound_widgets)

        self._sound_system = QComboBox()
        names = list_system_sounds()
        if config.sound_system not in names:
            names.append(config.sound_system)  # 見つからない名前も選択状態を保つ
        self._sound_system.addItems(names)
        self._sound_system.setCurrentText(config.sound_system)
        row = QHBoxLayout()
        row.addWidget(self._sound_system_radio)
        row.addWidget(self._sound_system, 1)
        column.addLayout(row)

        self._sound_file = QLineEdit(config.sound_file)
        self._sound_file.setPlaceholderText(tr("settings.sound_file_placeholder"))
        self._sound_browse = QPushButton(tr("settings.browse"))
        self._sound_browse.clicked.connect(self._choose_sound_file)
        row = QHBoxLayout()
        row.addWidget(self._sound_file_radio)
        row.addWidget(self._sound_file, 1)
        row.addWidget(self._sound_browse)
        column.addLayout(row)

        preview = QPushButton(tr("settings.preview"))
        preview.clicked.connect(self._preview_sound)
        self._sound_preview = preview
        row = QHBoxLayout()
        row.addWidget(preview)
        hint = QLabel(tr("settings.sound_formats", formats=" ".join(SOUND_FILE_SUFFIXES)))
        hint.setStyleSheet("color: gray;")
        row.addWidget(hint, 1)
        column.addLayout(row)
        self._update_sound_widgets()
        return _top_aligned(group)

    def _update_sound_widgets(self, *_args) -> None:
        enabled = self._sound_enabled.isChecked()
        use_file = self._sound_file_radio.isChecked()
        for widget in (self._sound_system_radio, self._sound_file_radio, self._sound_preview):
            widget.setEnabled(enabled)
        self._sound_system.setEnabled(enabled and not use_file)
        self._sound_file.setEnabled(enabled and use_file)
        self._sound_browse.setEnabled(enabled and use_file)

    def _choose_sound_file(self) -> None:
        pattern = " ".join("*" + suffix for suffix in SOUND_FILE_SUFFIXES)
        path, _ = QFileDialog.getOpenFileName(
            self, tr("settings.choose_sound"), os.path.dirname(self._sound_file.text()) or os.path.expanduser("~"),
            tr("settings.sound_filter", pattern=pattern),
        )
        if path:
            self._sound_file.setText(path)

    def _selected_sound_path(self) -> str:
        if self._sound_file_radio.isChecked():
            return self._sound_file.text().strip()
        return system_sound_path(self._sound_system.currentText())

    def _preview_sound(self) -> None:
        path = self._selected_sound_path()
        if not os.path.isfile(path):
            QMessageBox.warning(
                self, tr("settings.preview_failed"),
                tr("settings.file_not_found", path=path or tr("settings.not_selected")),
            )
            return
        play_sound(path)

    def _make_scene_tab(self, config) -> QWidget:
        inner = QWidget()
        column = QVBoxLayout(inner)
        self._scene_boxes: dict[str, QCheckBox] = {}
        current_group = None
        for scene in SCENES:
            if scene.group != current_group:
                current_group = scene.group
                heading = QLabel(tr(f"group.{current_group}"))
                heading.setStyleSheet("font-weight: bold; margin-top: 6px;")
                column.addWidget(heading)
            box = QCheckBox(tr(f"scene.{scene.key}.label"))
            box.setChecked(config.enabled(scene.key))
            box.setToolTip(scene.key)
            description = QLabel(tr(f"scene.{scene.key}.desc"))
            description.setWordWrap(True)
            description.setStyleSheet("color: gray; margin-left: 22px;")
            column.addWidget(box)
            column.addWidget(description)
            self._scene_boxes[scene.key] = box
        column.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(inner)
        return scroll

    def _update_line_limit(self, *_args) -> None:
        auto = self._auto_limit.isChecked()
        self._line_limit.setEnabled(not auto)
        if auto:
            self._line_limit.setValue(auto_line_limit(self._width.value(), self._font_scale.value()))

    def _values(self) -> dict:
        return {
            "language": self._language.currentData(),
            "screen": self._screen.currentData(),
            "width": self._width.value(),
            "font_scale": self._font_scale.value(),
            "expand_scale": self._expand_scale.value(),
            "command_line_limit": None if self._auto_limit.isChecked() else self._line_limit.value(),
            "delay_seconds": self._delay.value(),
            "delay_mode": "reading" if self._delay_reading.isChecked() else "fixed",
            "reading_cpm": self._reading_cpm.value(),
            "suppress_when_focused": self._suppress_focused.isChecked(),
            "click_shrink_animation": self._shrink_animation.isChecked(),
            "notify": {key: box.isChecked() for key, box in self._scene_boxes.items()},
            "sound": {
                "enabled": self._sound_enabled.isChecked(),
                "source": "file" if self._sound_file_radio.isChecked() else "system",
                "system": self._sound_system.currentText(),
                "file": self._sound_file.text().strip(),
            },
        }

    def _save(self) -> bool:
        values = self._values()
        sound = values["sound"]
        if sound["enabled"] and sound["source"] == "file" and not os.path.isfile(sound["file"]):
            QMessageBox.warning(self, tr("settings.save_failed"), tr("settings.sound_file_missing"))
            return False
        try:
            save_config(values)
        except OSError as error:
            QMessageBox.warning(self, tr("settings.save_failed"), str(error))
            return False
        self._saved = values
        self._status.setText(tr("settings.saved"))
        return True

    def _show_test(self) -> None:
        if not self._save():
            return
        subprocess.Popen(
            [
                sys.executable, NOTIFY_WINDOW_SCRIPT,
                "--title", message_title("title.test"),
                "--body", tr("body.test", width=self._width.value()),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **popen_flags(detach=True),
        )

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._values() != self._saved:
            answer = QMessageBox.question(
                self,
                tr("settings.unsaved_title"),
                tr("settings.unsaved"),
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if answer == QMessageBox.Cancel or (answer == QMessageBox.Save and not self._save()):
                event.ignore()
                return
        event.accept()


def _top_aligned(content: QWidget) -> QWidget:
    """タブの1ページ。中身を上に寄せ、余った高さは下の空きにする。"""
    page = QWidget()
    column = QVBoxLayout(page)
    column.setContentsMargins(0, 0, 0, 0)
    column.addWidget(content)
    column.addStretch(1)
    return page


def _hint_label(text: str = "") -> QLabel:
    """入力欄の下に置く、灰色で折り返す補足の文言。"""
    label = QLabel(text)
    label.setStyleSheet("color: gray;")
    label.setWordWrap(True)
    return label


def _raw_line_limit() -> int | None:
    """config.json に書かれた command_line_limit（自動なら None）。Config は自動計算後の値しか持たないため読み直す。"""
    import json

    from hooknotice_config import CONFIG_PATH

    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            value = json.load(f).get("command_line_limit")
    except (OSError, ValueError, AttributeError):
        return None
    low, high = LINE_LIMIT_RANGE
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def main() -> int:
    use_utf8_stdio()
    if "--detach" in sys.argv[1:]:
        # /hooknotice-settings から呼ばれたとき。自分を切り離して起動し直し、呼び出し元をすぐ戻す
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **popen_flags(detach=True),
        )
        return 0
    app = QApplication(sys.argv[:1])
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(LOCK_PATH))
    lock.setStaleLockTime(0)  # 異常終了したプロセスのロックは pid の生存確認で取り戻す
    if not lock.tryLock(0):
        return 0  # すでに開いている
    window = SettingsWindow()
    window.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    window.show()
    window.raise_()
    window.activateWindow()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
