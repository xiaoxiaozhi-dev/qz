"""Per-installation rig checklist preferences and their editor."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

from PySide6 import QtCore, QtWidgets as W

import paths
from ui.plugin_widget import set_role


# Load just the data contract. Importing the maya_actions package would register
# every Maya action in the desktop process.
_spec = spec_from_file_location("_qz_rig_checklist_settings",
                                Path(paths.dcc_dir("maya_actions")) / "_rig_checklist_settings.py")
_module = module_from_spec(_spec)
_spec.loader.exec_module(_module)
Settings = _module.Settings


def _path():
    return Path(paths.user_data_dir()) / "rig_checklist.json"


def load(log):
    try:
        path = _path()
        if path.exists():
            return Settings.parse(json.loads(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError) as exc:
        log.warn(f"[绑定场景检查] 无法读取检查设置，暂用默认值。{exc}")
    return Settings()


def _save(options):
    data = json.dumps(options.payload(), ensure_ascii=False, indent=2).encode("utf-8")
    file = QtCore.QSaveFile(str(_path()))
    if not file.open(QtCore.QIODevice.WriteOnly) or file.write(data) != len(data) or not file.commit():
        raise OSError(file.errorString())


class SettingsDialog(W.QDialog):
    def __init__(self, options, parent):
        super().__init__(parent)
        self.setWindowTitle("绑定场景检查设置")
        self.setMinimumWidth(330)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        form = W.QFormLayout()
        form.setVerticalSpacing(9)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        self.max_weights = W.QLineEdit()
        self.max_material_bones = W.QLineEdit()
        self.control_suffixes = W.QLineEdit()
        self.root_names = W.QLineEdit()
        form.addRow("顶点影响数上限", self.max_weights)
        form.addRow("材质骨骼数上限", self.max_material_bones)
        form.addRow("控制器后缀", self.control_suffixes)
        form.addRow("根骨骼名称", self.root_names)
        self.note = W.QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = W.QHBoxLayout()
        layout.addLayout(buttons)
        self.reset_btn = W.QPushButton("恢复默认")
        self.reset_btn.clicked.connect(lambda: self._fill(Settings()))
        buttons.addWidget(self.reset_btn)
        buttons.addStretch()
        self.cancel_btn = W.QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_btn)
        self.ok_btn = W.QPushButton("确定")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self.accept)
        buttons.addWidget(self.ok_btn)
        self._fill(options)

    def _fill(self, options):
        self.max_weights.setText(str(options.max_weights))
        self.max_material_bones.setText(str(options.max_material_bones))
        self.control_suffixes.setText(", ".join(options.control_suffixes))
        self.root_names.setText(", ".join(options.root_names))
        self.note.setText("多个后缀或名称用逗号分隔，忽略大小写和命名空间。")
        set_role(self.note, "hint")

    def accept(self):
        try:
            limits = [self.max_weights.text().strip(), self.max_material_bones.text().strip()]
            if not all(text.isdecimal() for text in limits):
                raise ValueError("两项数量上限都应填写正整数")
            options = Settings.parse(dict(max_weights=int(limits[0]), max_material_bones=int(limits[1]),
                                          control_suffixes=self.control_suffixes.text(),
                                          root_names=self.root_names.text()))
            _save(options)
        except (ValueError, OSError) as exc:
            self.note.setText(f"未保存。{exc}")
            set_role(self.note, "error")
            return
        self.options = options
        super().accept()
