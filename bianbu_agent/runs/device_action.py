from __future__ import annotations

import json


REBOOT_TOOL = "bianbu.bibit.intent/bibit-admin/reboot"


def accepted_reboot_message(name: str, content: object) -> str | None:
    if name != REBOOT_TOOL:
        return None
    value = content
    for _attempt in range(4):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return None
        elif isinstance(value, dict):
            if "ok" not in value:
                value = value.get("result")
                continue
            if value.get("ok") is not True:
                return None
            detail = value.get("detail")
            if isinstance(detail, str):
                try:
                    detail = json.loads(detail)
                except ValueError:
                    return None
            if not isinstance(detail, dict):
                return None
            if (detail.get("device_action") == "reboot"
                    and detail.get("status") == "accepted"
                    and detail.get("expected_disconnect") is True):
                return "重启指令已发送，设备将在约一分钟后重启，连接将断开。"
            return None
        else:
            return None
    return None
