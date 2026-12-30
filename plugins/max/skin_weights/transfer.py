"""Coordinate direct sends using the existing injected DCC connections."""
import tempfile
import shutil

from ui.maya_blender_skin_transfer import _named_target, _with_actions
from ui.fbx_transfer import _call

DESTINATIONS = {"send_maya": ("maya", "Maya"), "send_blender": ("blender", "Blender")}


def send_weights(max_client, target_client, operation):
    _, label = DESTINATIONS[operation]
    is_maya = operation == "send_maya"
    stage = "检查连接"
    try:
        for client, name in ((max_client, "Max"), (target_client, label)):
            if not getattr(client, "connected", False):
                raise RuntimeError(f"{name} 未连接，请先在中台连接 {name}")
        directory = tempfile.mkdtemp(prefix="qz-skin-transfer-")
        preserve = False
        try:
            stage = "采集 Max 权重"
            export_options = {"destination": "maya"} if is_maya else {}
            source = _with_actions(max_client, "skin_weights_export_direct_max", timeout=605,
                                   execution_timeout=600, connect_timeout=2, directory=directory,
                                   **export_options)
            if is_maya and (type(source.get("skinning_method")) is not int or source["skinning_method"] not in (0, 2)):
                raise ValueError("Max 未返回有效的 DQ 开关状态，请重载 Max 动作库")
            stage = f"定位 {label} 同名网格"
            target_options = {"follow_source_skinning": True} if is_maya else {}
            target = _named_target(target_client, source,
                                   timeout=30 if is_maya else 605, connect_timeout=2, **target_options)
            stage = f"{label} 接收"
            try:
                data = _call(target_client, "skin_weights_receive_transfer", timeout=605,
                             connect_timeout=2, directory=directory, source=source, target=target)
            except RuntimeError as exc:
                if "timeout" in str(exc).lower() or "超时" in str(exc):
                    preserve = True
                    raise RuntimeError(f"{exc}。请先确认 {label} 权重结果，再决定是否重发。交换数据保留在 {directory}") from exc
                raise
            if is_maya and (not isinstance(data, dict)
                            or data.get("target_shape") != target.get("shape") or not data.get("target_shape")
                            or data.get("vertices") != source["vertices"]
                            or data.get("skinning_method") != source["skinning_method"]
                            or type(data.get("created_skin")) is not bool
                            or type(data.get("method_changed")) is not bool
                            or type(data.get("added_bones")) is not int or data["added_bones"] < 0
                            or any(type(data.get(key)) is not int or not 0 <= data[key] <= source["vertices"]
                                   for key in ("changed_weight_vertices", "changed_dq_vertices"))):
                preserve = True
                raise RuntimeError(f"Maya 未返回有效的写入校验结果，请先检查目标。交换数据保留在 {directory}")
        finally:
            if not preserve:
                shutil.rmtree(directory, ignore_errors=True)
        return {"ok": True, "data": dict(data, operation=operation)}
    except Exception as exc:
        return {"ok": False, "operation": operation, "error": f"{stage}：{exc}"}


def format_send(response):
    data = response["data"] if response.get("ok") else response
    _, label = DESTINATIONS[data["operation"]]
    if not response.get("ok"):
        return [("error", f"发送权重到 {label} 失败：{response['error']}")]
    name = data.get("name") or data.get("mesh") or "原网格"
    if data["operation"] == "send_maya":
        weights, dq = data["changed_weight_vertices"], data["changed_dq_vertices"]
        method = "融合权重" if data["skinning_method"] == 2 else "线性蒙皮"
        changed = weights or dq or data["method_changed"] or data["created_skin"] or data["added_bones"]
        if not changed:
            return [("info", f'Maya 网格 {data["target_shape"]} 已与 Max 一致，校验 {data["vertices"]} 个顶点，'
                             f'当前为{method}。')]
        detail = f"，DQ 权重变化 {dq} 点" if data["skinning_method"] == 2 else ""
        mode_text = f"已切换为{method}" if data["method_changed"] else method
        if data["created_skin"]:
            mode_text = f"已新建{method}绑定"
        elif data["added_bones"]:
            mode_text += f'，新增 {data["added_bones"]} 个影响骨骼'
        return [("info", f'已更新 Maya 网格 {data["target_shape"]}：校验 {data["vertices"]} 个顶点，'
                         f'普通权重变化 {weights} 点{detail}，{mode_text}。')]
    return [("info", f"已更新 {label} 网格 {name} 的普通权重：{data['vertices']} 个顶点。")]
