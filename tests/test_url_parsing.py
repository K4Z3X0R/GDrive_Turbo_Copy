import pytest

from gdrive_turbo_copy.urls import extract_folder_id

VALID = "1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456"


@pytest.mark.parametrize(
    "url, expected",
    [
        (f"https://drive.google.com/drive/folders/{VALID}", VALID),
        (f"https://drive.google.com/drive/folders/{VALID}?usp=sharing", VALID),
        (f"https://drive.google.com/open?id={VALID}", VALID),
        (f"https://drive.google.com/file/d/{VALID}/view", VALID),
        (f"https://drive.google.com/uc?id={VALID}&export=download", VALID),
        (VALID, VALID),
        (f"  {VALID}  ", VALID),
    ],
)
def test_extract_valid(url, expected):
    assert extract_folder_id(url) == expected


@pytest.mark.parametrize("url", ["", None, "   ", "not a link", "https://example.com/"])
def test_extract_invalid(url):
    assert extract_folder_id(url) is None


def test_folders_pattern_wins_over_bare():
    url = f"https://drive.google.com/drive/folders/{VALID}"
    assert extract_folder_id(url) == VALID


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/this-is-a-very-long-blog-slug-not-a-drive-id",
        f"https://example.com/page?guid={VALID}",
        f"https://example.com/page?session_id={VALID}",
    ],
)
def test_rejects_unrelated_urls_and_suffix_id_params(url):
    assert extract_folder_id(url) is None


def test_extract_resource_key():
    from gdrive_turbo_copy.urls import extract_resource_key

    assert extract_resource_key(
        f"https://drive.google.com/drive/folders/{VALID}?resourcekey=0-AbCd_123&usp=sharing"
    ) == "0-AbCd_123"
    assert extract_resource_key(
        f"https://drive.google.com/open?id={VALID}&resourceKey=0-XyZ99"
    ) == "0-XyZ99"
    assert extract_resource_key(f"https://drive.google.com/drive/folders/{VALID}") is None
    assert extract_resource_key(None) is None
