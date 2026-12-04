import pytest

from gdrive_turbo_copy.models import (
    APPPROP_MAX_ENTRIES,
    TOOL_TAG,
    validate_app_properties,
)


def test_valid_app_properties_ok():
    validate_app_properties(
        {"source_file_id": "1" * 33, "source_md5": "a" * 32, "copied_by_tool": TOOL_TAG}
    )  # must not raise


def test_oversized_entry_rejected():
    with pytest.raises(ValueError):
        validate_app_properties({"k": "x" * 200})  # key+value > 124 bytes


def test_too_many_entries_rejected():
    props = {f"k{i}": "v" for i in range(APPPROP_MAX_ENTRIES + 1)}
    with pytest.raises(ValueError):
        validate_app_properties(props)


def test_copy_config_validation_edge_cases():
    from gdrive_turbo_copy.models import CopyConfig, VerifyMode, now_iso

    link = "https://drive.google.com/drive/folders/1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456"
    assert now_iso().endswith("Z")

    cfg_nan = CopyConfig(source_link=link, dest_link=link, max_copy_size_gb=float("nan"))
    assert any("max_copy_size_gb" in e for e in cfg_nan.validate())

    cfg_inf = CopyConfig(source_link=link, dest_link=link, max_tps=float("inf"))
    assert any("max_tps" in e for e in cfg_inf.validate())

    cfg_bool = CopyConfig(source_link=link, dest_link=link, workers=True)
    assert any("workers" in e for e in cfg_bool.validate())

    cfg_name_only = CopyConfig(source_link=link, dest_link=link, verify_mode=VerifyMode.NAME_ONLY)
    assert any("name_only" in e for e in cfg_name_only.validate())

    cfg_name_only_ok = CopyConfig(
        source_link=link, dest_link=link, verify_mode=VerifyMode.NAME_ONLY, allow_name_only=True
    )
    assert cfg_name_only_ok.validate() == []
