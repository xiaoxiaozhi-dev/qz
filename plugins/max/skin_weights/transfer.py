"""Coordinate direct sends using the existing injected DCC connections."""
import tempfile
import shutil

from ui.maya_blender_skin_transfer import _named_target, _with_actions
from ui.fbx_transfer import _call

DESTINATIONS = {"send_maya": ("maya", "Maya"), "send_blender": ("blender", "Blender")}


def send_weights(max_client, target_client, operation):
    _, label = DESTINATIONS[operation]
    stage = "检查连接"
    try:
        for client, name in ((max_client, "Max"), (target_client, label)):
            if not getattr(client, "connected", False):
                raise RuntimeError(f"{name} 未连接，请先在中台连接 {name}")
        directory = tempfile.mkdtemp(prefix="qz-skin-transfer-")
        preserve = False
        try:
            stage = "采集 Max 权重"
            source = _with_actions(max_client, "skin_weights_export_direct_max", timeout=605,
                                   execution_timeout=600, connect_timeout=2, directory=directory)
            stage = f"定位 {label} 同名网格"
            target = _named_target(target_client, source,
                                   timeout=605 if label == "Blender" else 30, connect_timeout=2)
            stage = f"{label} 接收"
            try:
                data = _call(target_client, "skin_weights_receive_transfer", timeout=605,
                             connect_timeout=2, directory=directory, source=source, target=target)
            except RuntimeError as exc:
                if "timeout" in str(exc).lower() or "超时" in str(exc):
                    preserve = True
                    raise RuntimeError(f"{exc}。请先确认 {label} 权重结果，再决定是否重发。交换数据保留在 {directory}") from exc
                raise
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
    return [("info", f"已更新 {label} 网格 {name} 的普通权重：{data['vertices']} 个顶点。")]
