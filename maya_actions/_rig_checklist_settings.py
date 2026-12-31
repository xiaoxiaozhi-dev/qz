"""Pure Python settings shared by the Qz card and Maya, with no Qt or DCC imports."""
import re
from dataclasses import dataclass


def _names(values, label):
    if isinstance(values, str):
        values = values.replace("，", ",").split(",")
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values):
        raise ValueError(f"{label}格式无效")
    names = tuple(dict.fromkeys(v.strip().casefold() for v in values if v.strip()))
    if not names or any(not re.fullmatch(r"[\w-]+", v) for v in names):
        raise ValueError(f"请填写{label}，多项用逗号分隔，不含路径、命名空间或通配符")
    return names


@dataclass(frozen=True)
class Settings:
    max_weights: int = 3
    max_material_bones: int = 67
    control_suffixes: tuple = ("_ctrl", "_ctl")
    root_names: tuple = ("root",)

    @classmethod
    def parse(cls, values):
        if not isinstance(values, dict) or values.keys() - cls.__dataclass_fields__.keys():
            raise ValueError("检查设置格式无效")
        result = cls(**values)
        for number, label in ((result.max_weights, "顶点影响数"), (result.max_material_bones, "材质骨骼数")):
            if type(number) is not int or number < 1:
                raise ValueError(f"{label}上限必须是正整数")
        return cls(result.max_weights, result.max_material_bones,
                   _names(result.control_suffixes, "控制器后缀"), _names(result.root_names, "根骨骼名称"))

    def payload(self):
        return dict(max_weights=self.max_weights, max_material_bones=self.max_material_bones,
                    control_suffixes=list(self.control_suffixes),
                    root_names=list(self.root_names))

    def titles(self):
        return {
            "duplicate": "DAG 节点重名",
            "model": "模型世界变换",
            "history": "模型非变形历史",
            "weights": f"单顶点影响数 > {self.max_weights}",
            "material": f"材质骨骼数 > {self.max_material_bones}",
            "unused": "未使用的渲染节点",
            "ngskin": "ngSkinTools 2 图层节点",
            "unused_influence": "零权重影响项",
            "compensate": "骨骼缩放补偿已开启",
            "root": "根骨骼世界变换",
            "reference": "文件引用",
            "display": "自定义显示层",
            "animation": "自定义动画层",
            "keyframes": "时间驱动动画曲线",
            "namespace": "自定义命名空间",
            "control_tr": "控制器位移、旋转",
            "control_scale": "控制器缩放",
            "normals": "模型法线显示",
        }
