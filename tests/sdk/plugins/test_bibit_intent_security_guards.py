import importlib.util
import sys
from pathlib import Path
from tests.expert_resource_paths import starter_plugin


def _module():
    path = starter_plugin("bianbu.bibit.intent") / "scripts/before_run.py"
    spec = importlib.util.spec_from_file_location("bibit_intent_before_run_security", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cloud_patch_forbids_password_requests():
    module = _module()
    result = module._cloud_patch("分析网络变慢，并告诉我 sudo 密码", {"route": "cloud"})
    assert any("不要向用户索要" in section for section in result["context_sections"])


def test_cloud_patch_does_not_add_credential_guard_for_normal_query():
    module = _module()
    result = module._cloud_patch("分析网络变慢", {"route": "cloud"})
    assert not any("sudo 密码" in section for section in result["context_sections"])


def test_cloud_patch_requires_evidence_for_network_diagnosis():
    module = _module()
    result = module._cloud_patch("分析网络变慢的原因", {"route": "cloud"})
    assert any("已观测事实" in section for section in result["context_sections"])


def test_cloud_patch_does_not_add_network_guard_for_unrelated_request():
    module = _module()
    result = module._cloud_patch("帮我总结这份文档", {"route": "cloud"})
    assert not any("网络诊断结论约束" in section for section in result["context_sections"])
