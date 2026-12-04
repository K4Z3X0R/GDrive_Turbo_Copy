from fakes import FakeDriveClient, folder_link
from gdrive_turbo_copy.copier import Copier
from gdrive_turbo_copy.models import TOOL_TAG, CopyConfig, VerifyMode


def _tree():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")
    c.add_file("b.txt", src_root, size=4, md5="mb", mime="text/plain")
    sub = c.add_folder("sub", src_root)
    c.add_file("c.txt", sub, size=5, md5="mc", mime="text/plain")
    return c, src_root, dst_parent


def _cfg(src_id, dst_id, **kw):
    return CopyConfig(source_link=folder_link(src_id), dest_link=folder_link(dst_id), workers=1, verify_mode=VerifyMode.CHECKSUM, **kw)


def test_basic_recursive_copy():
    c, src_root, dst_parent = _tree()
    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.completed
    assert result.copied_count == 3
    assert result.skipped_count == 0
    assert not result.failed_items
    # Destination root folder created with source_folder_id appProperties.
    roots = [n for n in c.nodes.values() if (n.get("appProperties") or {}).get("source_folder_id") == src_root]
    assert len(roots) == 1
    # Every copied file carries the tool tag + source id.
    copied_files = [n for n in c.nodes.values() if (n.get("appProperties") or {}).get("copied_by_tool") == TOOL_TAG and n["mimeType"] == "text/plain"]
    assert len(copied_files) == 3


def test_resume_is_idempotent():
    c, src_root, dst_parent = _tree()
    first = Copier(c, _cfg(src_root, dst_parent)).run()
    assert first.copied_count == 3
    # Second run over the same destination copies nothing.
    second = Copier(c, _cfg(src_root, dst_parent)).run()
    assert second.copied_count == 0
    assert second.skipped_count == 3
    assert second.completed


def test_dry_run_creates_nothing():
    c, src_root, dst_parent = _tree()
    before = len(c.nodes)
    result = Copier(c, _cfg(src_root, dst_parent, dry_run=True)).run()
    assert result.dry_run
    assert result.would_copy_count == 3
    assert result.copied_count == 0
    assert len(c.nodes) == before  # nothing created


def test_exclude_substrings_skip_files():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("keep.txt", src_root, size=3, md5="m1", mime="text/plain")
    c.add_file("skip.tmp", src_root, size=3, md5="m2", mime="text/plain")
    result = Copier(c, _cfg(src_root, dst_parent, exclude_substrings=[".tmp"])).run()
    assert result.copied_count == 1


def test_destination_inside_source_is_rejected():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    inside = c.add_folder("inside", src_root)
    result = Copier(c, _cfg(src_root, inside)).run()
    assert result.copied_count == 0
    assert result.stop_reason and "inside the source" in result.stop_reason.lower()


def test_metadata_preserved_in_copy_body():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file(
        "doc.txt", src_root, size=3, md5="m", mime="text/plain",
        modified="2020-01-02T03:04:05.000Z", created="2019-01-01T00:00:00.000Z",
        description="hello world",
    )
    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.copied_count == 1
    body = c.last_copy_body
    assert body["modifiedTime"] == "2020-01-02T03:04:05.000Z"
    assert body["createdTime"] == "2019-01-01T00:00:00.000Z"
    assert body["description"] == "hello world"


def test_metadata_not_sent_when_disabled():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("doc.txt", src_root, size=3, md5="m", mime="text/plain", modified="2020-01-02T03:04:05.000Z")
    Copier(c, _cfg(src_root, dst_parent, preserve_metadata=False)).run()
    assert "modifiedTime" not in c.last_copy_body


def test_oversized_single_file_is_skipped_and_reported():
    from gdrive_turbo_copy.models import GIB, MAX_SINGLE_FILE_COPY_GB

    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    big = int((MAX_SINGLE_FILE_COPY_GB + 1) * GIB)
    c.add_file("huge.bin", src_root, size=big, md5="m")
    result = Copier(c, _cfg(src_root, dst_parent, max_copy_size_gb=0)).run()
    assert result.copied_count == 0
    assert any(fi.reason == "fileTooLargeToCopy" for fi in result.failed_items)


def test_copy_flags_passed_through():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("a.txt", src_root, size=3, md5="m", mime="text/plain")
    Copier(c, _cfg(src_root, dst_parent, ignore_default_visibility=True, keep_revision_forever=True)).run()
    assert c.last_copy_kwargs == {"ignore_default_visibility": True, "keep_revision_forever": True}


def test_preflight_blocks_unwritable_destination():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("a.txt", src_root, size=3, md5="m", mime="text/plain")
    c.nodes[dst_parent]["capabilities"] = {"canAddChildren": False}
    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.copied_count == 0
    assert result.stop_reason and "permission to add" in result.stop_reason.lower()


def test_google_native_file_verified_without_md5():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    # A Google Doc: no size, no md5.
    c.add_file("Design Doc", src_root, size=None, md5=None, mime="application/vnd.google-apps.document")
    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.copied_count == 1
    assert result.completed
    assert not result.failed_items


def test_preflight_rejects_non_folder_dest_and_source():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    not_a_folder = c.add_file("plain.txt", dst_parent, size=3, md5="m", mime="text/plain")

    res_bad_dest = Copier(c, _cfg(src_root, not_a_folder)).run()
    assert res_bad_dest.copied_count == 0
    assert res_bad_dest.stop_reason and "not a folder" in res_bad_dest.stop_reason.lower()

    res_bad_src = Copier(c, _cfg(not_a_folder, dst_parent)).run()
    assert res_bad_src.copied_count == 0
    assert res_bad_src.stop_reason and "not a folder" in res_bad_src.stop_reason.lower()


def test_resume_preserves_and_deduplicates_failed_items():
    from gdrive_turbo_copy.models import GIB
    from gdrive_turbo_copy.resume_store import deserialize

    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    # Alphabetical order: 0_big.bin, 1_bad1.txt, 2_bad2.txt
    c.add_file("0_big.bin", src_root, size=GIB, md5="m0")
    bad1 = c.add_file("1_bad1.txt", src_root, size=3, md5="m1", mime="text/plain")
    bad2 = c.add_file("2_bad2.txt", src_root, size=3, md5="m2", mime="text/plain")

    # Run 1: bad1 & bad2 fail; 0_big copies cleanly.
    c.copy_fail_ids = {bad1, bad2}
    r1 = Copier(c, _cfg(src_root, dst_parent, max_copy_size_gb=0)).run()
    assert r1.copied_count == 1
    assert len(r1.failed_items) == 2

    # Run 2: add another large file that stops on size guard BEFORE reaching bad1/bad2.
    c.add_file("00_stop.bin", src_root, size=2 * GIB, md5="m00")
    r2 = Copier(c, _cfg(src_root, dst_parent, max_copy_size_gb=1.0)).run()
    assert not r2.completed
    logs = [
        n for n in c.nodes.values()
        if not n.get("trashed") and str(n.get("name", "")).startswith(".gdrive_copy_resume")
    ]
    assert len(logs) == 1
    saved_after_r2 = deserialize(logs[0]["_content"])
    # Prior failures must NOT be silently wiped when saving a stopped resume run.
    assert {fi.source_id for fi in saved_after_r2.failed_items} == {bad1, bad2}

    # Run 3: allow big file, fix bad2, keep bad1 failing -> only ONE entry for bad1, zero for bad2.
    c.copy_fail_ids = {bad1}
    r3 = Copier(c, _cfg(src_root, dst_parent, max_copy_size_gb=0)).run()
    assert len(r3.failed_items) == 1
    assert r3.previous_failed_items == []
    saved_after_r3 = deserialize(logs[0]["_content"])
    assert [fi.source_id for fi in saved_after_r3.failed_items] == [bad1]


def test_concurrent_flushes_are_thread_safe_and_create_single_log():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    for i in range(30):
        c.add_file(f"f{i:03d}.txt", src_root, size=10, md5=f"m{i}", mime="text/plain")

    cfg = CopyConfig(
        source_link=folder_link(src_root),
        dest_link=folder_link(dst_parent),
        workers=8,
        verify_mode=VerifyMode.CHECKSUM,
        max_copy_size_gb=0,
    )
    copier = Copier(c, cfg)
    copier._flush_every = 2  # trigger aggressive concurrent flushes
    result = copier.run()

    assert result.fully_ok
    assert result.copied_count == 30
    assert not result.log_save_failed
    # Exactly one resume log should ever have been created (then trashed on cleanup).
    all_logs = [
        n for n in c.nodes.values()
        if str(n.get("name", "")).startswith(".gdrive_copy_resume")
    ]
    assert len(all_logs) == 1


def test_dest_index_error_marks_had_listing_errors():
    from fakes import make_error

    class _IndexFailClient(FakeDriveClient):
        def __init__(self) -> None:
            super().__init__()
            self._dest_list_seen = 0

        def list_children(self, folder_id, **kwargs):
            # First list on dest root is resume.load(); fail the second one (_build_index).
            node = self.nodes.get(folder_id, {})
            if (node.get("appProperties") or {}).get("source_folder_id"):
                self._dest_list_seen += 1
                if self._dest_list_seen >= 2:
                    raise make_error(500, "backendError", "boom")
            return super().list_children(folder_id, **kwargs)

    c = _IndexFailClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    # Pre-create destination root (resume scenario) so _build_index must list it.
    c.add_folder("SourceRoot", dst_parent, app_properties={"source_folder_id": src_root})
    c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")

    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.had_listing_errors
    assert not result.fully_ok


def test_keyboard_interrupt_sets_stop_and_saves_log():
    import pytest

    class _InterruptClient(FakeDriveClient):
        def copy_file(self, file_id, body, **kwargs):
            if self.copy_calls == 1:
                raise KeyboardInterrupt()
            return super().copy_file(file_id, body, **kwargs)

    c = _InterruptClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")
    c.add_file("b.txt", src_root, size=4, md5="mb", mime="text/plain")

    copier = Copier(c, _cfg(src_root, dst_parent))
    with pytest.raises(KeyboardInterrupt):
        copier.run()

    assert copier._stop.is_set()
    logs = [
        n for n in c.nodes.values()
        if not n.get("trashed") and str(n.get("name", "")).startswith(".gdrive_copy_resume")
    ]
    assert len(logs) == 1


def test_copy_verified_from_response_without_extra_metadata_fetch():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    src_file = c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")
    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.copied_count == 1 and result.completed and not result.failed_items
    copied = next(
        n for n in c.nodes.values()
        if (n.get("appProperties") or {}).get("source_file_id") == src_file
    )
    assert copied["id"] not in c.get_metadata_calls


def test_copy_falls_back_to_metadata_fetch_when_md5_missing_in_response():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    src_file = c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")

    real_copy = c.copy_file

    def copy_without_md5(file_id, body, **kw):
        created = real_copy(file_id, body, **kw)
        created.pop("md5Checksum", None)
        return created

    c.copy_file = copy_without_md5
    result = Copier(c, _cfg(src_root, dst_parent)).run()
    assert result.copied_count == 1 and result.completed and not result.failed_items
    copied = next(
        n for n in c.nodes.values()
        if (n.get("appProperties") or {}).get("source_file_id") == src_file
    )
    assert copied["id"] in c.get_metadata_calls


def test_flush_threshold_widens_as_log_grows():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    copier = Copier(c, _cfg(src_root, dst_parent))
    for count, expected in [(0, 50), (1999, 50), (2000, 200), (10_000, 1000), (50_000, 2000)]:
        copier._state.copied_ids = {f"id{i}" for i in range(count)}
        assert copier._flush_threshold() == expected


def test_fresh_folders_skip_redundant_search_and_index_calls():
    class _TrackingClient(FakeDriveClient):
        def __init__(self) -> None:
            super().__init__()
            self.search_queries: list[str] = []

        def search(self, query, **kwargs):
            self.search_queries.append(query)
            return super().search(query, **kwargs)

    c = _TrackingClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    sub1 = c.add_folder("sub1", src_root)
    sub2 = c.add_folder("sub2", sub1)
    c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")
    c.add_file("b.txt", sub1, size=4, md5="mb", mime="text/plain")
    c.add_file("c.txt", sub2, size=5, md5="mc", mime="text/plain")

    r1 = Copier(c, _cfg(src_root, dst_parent)).run()
    assert r1.fully_ok and r1.copied_count == 3
    # Only the initial search in pre-existing dst_parent should occur;
    # searches inside newly created dest folders are skipped.
    assert len(c.search_queries) == 1
    assert f"'{dst_parent}' in parents" in c.search_queries[0]
    # None of the newly created destination folders should have been listed by _build_index.
    dest_folders = {
        fid
        for fid, n in c.nodes.items()
        if (n.get("appProperties") or {}).get("source_folder_id") in (src_root, sub1, sub2)
    }
    # Dest root is listed once by resume.load() and once by cleanup(); subfolders are never listed!
    sub_dests = {
        fid
        for fid, n in c.nodes.items()
        if (n.get("appProperties") or {}).get("source_folder_id") in (sub1, sub2)
    }
    assert len(dest_folders) == 3
    assert not (sub_dests & set(c.list_children_calls))

    # On resume (second run), existing destination folders ARE indexed normally so nothing re-copies.
    c.list_children_calls.clear()
    r2 = Copier(c, _cfg(src_root, dst_parent)).run()
    assert r2.fully_ok and r2.copied_count == 0 and r2.skipped_count == 3
    assert sub_dests.issubset(set(c.list_children_calls))


def test_capabilities_can_copy_false_skips_api_call_and_reports_failed():
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    locked = c.add_file("restricted.pdf", src_root, size=100, md5="ml", mime="application/pdf")
    c.nodes[locked]["capabilities"] = {"canCopy": False}
    c.add_file("ok.txt", src_root, size=5, md5="mo", mime="text/plain")

    result = Copier(c, _cfg(src_root, dst_parent)).run()

    assert result.copied_count == 1
    assert c.copy_calls == 1  # doomed copy call was never sent!
    assert len(result.failed_items) == 1
    assert result.failed_items[0].reason == "cannotCopyFile"


def test_copier_registers_url_resource_keys_and_uses_orderby_only_when_paginating():
    class _SpyClient(FakeDriveClient):
        def __init__(self) -> None:
            super().__init__()
            self.registered_keys: list[tuple[str | None, str | None]] = []
            self.order_bys: list[str | None] = []

        def register_resource_key(self, file_id, resource_key) -> None:
            self.registered_keys.append((file_id, resource_key))

        def list_children(self, folder_id, *, exclude_substrings=(), order_by=None, page_token=None):
            self.order_bys.append(order_by)
            return super().list_children(
                folder_id, exclude_substrings=exclude_substrings, order_by=order_by, page_token=page_token
            )

    c = _SpyClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("a.txt", src_root, size=3, md5="ma", mime="text/plain")

    cfg = CopyConfig(
        source_link=f"{folder_link(src_root)}?resourcekey=0-SRCKEY",
        dest_link=f"{folder_link(dst_parent)}?resourcekey=0-DSTKEY",
        workers=1,
        verify_mode=VerifyMode.CHECKSUM,
    )
    Copier(c, cfg).run()
    assert (src_root, "0-SRCKEY") in c.registered_keys
    assert (dst_parent, "0-DSTKEY") in c.registered_keys
    assert all(ob is None for ob in c.order_bys)  # non-paginated omits orderBy

    c.order_bys.clear()
    cfg_paged = CopyConfig(
        source_link=folder_link(src_root),
        dest_link=folder_link(dst_parent),
        workers=1,
        verify_mode=VerifyMode.CHECKSUM,
        from_page=1,
        to_page=1,
    )
    Copier(c, cfg_paged).run()
    assert "name" in c.order_bys  # paginated root requests deterministic name ordering
