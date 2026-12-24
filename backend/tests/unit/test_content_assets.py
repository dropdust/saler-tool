"""T364 单元/契约测试：图片素材存储、校验与内容 API（010-email-inline-images）。

覆盖：
- 素材落盘位置与安全文件名（禁止路径穿越）；
- 允许类型（PNG/JPEG/GIF/WebP）、扩展名/MIME/魔数/大小校验；
- 上传/列表/详情/raw 读取/删除与 404；
- preview 返回 html（raw URL）与缺失素材 warnings，并保留旧字段。
"""

from __future__ import annotations

import hashlib

import pytest

from saler.core.content import assets as asset_service
from saler.core.errors import NotFound, ValidationFailed

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff\xe0"
GIF_MAGIC = b"GIF89a"
WEBP_MAGIC = b"RIFF\x00\x00\x00\x00WEBP"


def png_bytes(payload: bytes = b"sample") -> bytes:
    return PNG_MAGIC + payload


def jpeg_bytes() -> bytes:
    return JPEG_MAGIC + b"jpeg-data"


def gif_bytes() -> bytes:
    return GIF_MAGIC + b"gif-data"


def webp_bytes() -> bytes:
    return WEBP_MAGIC + b"webp-data"


@pytest.fixture(autouse=True)
def _isolated_data_dir(data_dir, monkeypatch):
    """所有素材读写都落在临时数据目录，绝不触碰真实数据。"""
    monkeypatch.setenv("SALER_DATA_DIR", str(data_dir))
    return data_dir


def _create(db, data_dir, **overrides):
    kwargs = {
        "filename": "样品.png",
        "content_type": "image/png",
        "data": png_bytes(),
        "data_dir": data_dir,
    }
    kwargs.update(overrides)
    return asset_service.create_asset(db, **kwargs)


class TestAssetStorage:
    def test_create_stores_file_under_assets_email_with_safe_name(self, db, data_dir):
        data = png_bytes(b"hello")
        row = _create(db, data_dir, data=data)
        assert row.mime == "image/png"
        assert row.size_bytes == len(data)
        assert row.sha256 == hashlib.sha256(data).hexdigest()
        assert row.filename == "样品.png"
        path = data_dir / "assets" / "email" / f"{row.id}.png"
        assert path.is_file()
        assert path.read_bytes() == data
        assert asset_service.asset_exists(db, row.id, data_dir=data_dir) is True
        stored_row, stored_data = asset_service.load_asset(db, row.id, data_dir=data_dir)
        assert stored_row.id == row.id
        assert stored_data == data

    @pytest.mark.parametrize(
        ("filename", "content_type", "data", "expected_mime", "ext"),
        [
            ("a.jpg", "image/jpeg", jpeg_bytes(), "image/jpeg", ".jpg"),
            ("a.jpeg", "image/jpeg", jpeg_bytes(), "image/jpeg", ".jpg"),
            ("a.gif", "image/gif", gif_bytes(), "image/gif", ".gif"),
            ("a.webp", "image/webp", webp_bytes(), "image/webp", ".webp"),
        ],
    )
    def test_accepts_all_allowed_types(self, db, data_dir, filename, content_type, data, expected_mime, ext):
        row = _create(db, data_dir, filename=filename, content_type=content_type, data=data)
        assert row.mime == expected_mime
        path = data_dir / "assets" / "email" / f"{row.id}{ext}"
        assert path.read_bytes() == data

    def test_duplicate_name_or_content_creates_new_asset(self, db, data_dir):
        first = _create(db, data_dir)
        second = _create(db, data_dir)
        assert first.id != second.id
        assert first.sha256 == second.sha256
        assert (data_dir / "assets" / "email" / f"{first.id}.png").is_file()
        assert (data_dir / "assets" / "email" / f"{second.id}.png").is_file()

    @pytest.mark.parametrize("raw_name", ["../../evil.png", "..\\..\\evil.png", "/tmp/evil.png"])
    def test_path_traversal_filename_is_sanitized(self, db, data_dir, raw_name):
        row = _create(db, data_dir, filename=raw_name)
        assert "/" not in row.filename and "\\" not in row.filename
        assert row.filename == "evil.png"
        assert (data_dir / "assets" / "email" / f"{row.id}.png").is_file()
        # 不会在素材目录之外写出文件
        assert not (data_dir.parent / "evil.png").exists()
        assert not (data_dir / "evil.png").exists()

    def test_delete_removes_row_and_file(self, db, data_dir):
        row = _create(db, data_dir)
        path = data_dir / "assets" / "email" / f"{row.id}.png"
        asset_service.delete_asset(db, row.id, data_dir=data_dir)
        assert not path.exists()
        with pytest.raises(NotFound):
            asset_service.get_asset(db, row.id)

    def test_missing_file_is_reported_as_missing(self, db, data_dir):
        row = _create(db, data_dir)
        path = data_dir / "assets" / "email" / f"{row.id}.png"
        path.unlink()
        assert asset_service.asset_exists(db, row.id, data_dir=data_dir) is False
        with pytest.raises(asset_service.AssetMissing):
            asset_service.load_asset(db, row.id, data_dir=data_dir)

    def test_missing_row_is_reported_as_missing(self, db, data_dir):
        assert asset_service.asset_exists(db, 99999, data_dir=data_dir) is False
        with pytest.raises(asset_service.AssetMissing):
            asset_service.load_asset(db, 99999, data_dir=data_dir)


class TestAssetValidation:
    def test_rejects_svg_and_other_types(self, db, data_dir):
        with pytest.raises(ValidationFailed) as excinfo:
            _create(db, data_dir, filename="x.svg", content_type="image/svg+xml", data=b"<svg/>")
        assert "支持" in str(excinfo.value) or "图片" in str(excinfo.value)

        with pytest.raises(ValidationFailed):
            _create(db, data_dir, filename="x.png", content_type="text/plain", data=png_bytes())

    def test_rejects_extension_mismatch(self, db, data_dir):
        with pytest.raises(ValidationFailed):
            _create(db, data_dir, filename="x.jpg", content_type="image/png", data=png_bytes())
        with pytest.raises(ValidationFailed):
            _create(db, data_dir, filename="noext", content_type="image/png", data=png_bytes())

    def test_rejects_forged_magic(self, db, data_dir):
        with pytest.raises(ValidationFailed):
            _create(db, data_dir, filename="x.png", data=b"not-a-real-image")
        with pytest.raises(ValidationFailed):
            _create(db, data_dir, filename="x.png", data=jpeg_bytes())  # 魔数与声明类型不一致

    def test_rejects_empty_and_oversized(self, db, data_dir):
        with pytest.raises(ValidationFailed):
            _create(db, data_dir, data=b"")
        too_big = PNG_MAGIC + b"x" * (1024 * 1024)
        with pytest.raises(ValidationFailed) as excinfo:
            _create(db, data_dir, data=too_big)
        message = str(excinfo.value)
        assert "1" in message and ("MB" in message or "M" in message)


class TestAssetApi:
    def _upload(self, client, *, filename="样品.png", data=None, content_type="image/png"):
        return client.post(
            "/api/v1/content/assets",
            files={"file": (filename, data if data is not None else png_bytes(), content_type)},
        )

    def test_upload_get_raw_list_delete(self, client):
        data = png_bytes(b"api-bytes")
        resp = self._upload(client, data=data)
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["id"] > 0
        assert body["filename"] == "样品.png"
        assert body["mime"] == "image/png"
        assert body["size_bytes"] == len(data)
        assert body["sha256"] == hashlib.sha256(data).hexdigest()
        assert body["url"] == f"/api/v1/content/assets/{body['id']}/raw"
        assert body["markdown"] == f"![样品.png](asset:{body['id']})"

        meta = client.get(f"/api/v1/content/assets/{body['id']}")
        assert meta.status_code == 200
        assert meta.json()["id"] == body["id"]

        raw = client.get(f"/api/v1/content/assets/{body['id']}/raw")
        assert raw.status_code == 200
        assert raw.content == data
        assert raw.headers["content-type"].startswith("image/png")
        assert "cache-control" in {k.lower() for k in raw.headers}

        listing = client.get("/api/v1/content/assets")
        assert listing.status_code == 200
        items = listing.json()
        assert any(item["id"] == body["id"] for item in items)
        item = next(i for i in items if i["id"] == body["id"])
        assert item["filename"] == "样品.png"
        assert item["url"].endswith(f"/assets/{body['id']}/raw")
        assert item.get("size_bytes") == len(data) or item.get("size") == len(data)

        deleted = client.delete(f"/api/v1/content/assets/{body['id']}")
        assert deleted.status_code == 200
        assert client.get(f"/api/v1/content/assets/{body['id']}").status_code == 404
        assert client.get(f"/api/v1/content/assets/{body['id']}/raw").status_code == 404

    def test_upload_rejects_bad_type_size_and_magic_with_chinese_message(self, client):
        svg = self._upload(client, filename="x.svg", data=b"<svg/>", content_type="image/svg+xml")
        assert 400 <= svg.status_code < 500
        assert "图片" in svg.json()["message"] or "支持" in svg.json()["message"]

        forged = self._upload(client, filename="x.png", data=b"not-image", content_type="image/png")
        assert 400 <= forged.status_code < 500
        assert forged.json()["message"]

        big = self._upload(
            client, filename="big.png", data=PNG_MAGIC + b"x" * (1024 * 1024), content_type="image/png"
        )
        assert 400 <= big.status_code < 500
        assert "1" in big.json()["message"]

        missing = client.get("/api/v1/content/assets/123456/raw")
        assert missing.status_code == 404

    def test_upload_traversal_filename_safe(self, client):
        resp = self._upload(client, filename="../../evil.png")
        assert resp.status_code == 201
        assert resp.json()["filename"] == "evil.png"
        raw = client.get(resp.json()["url"])
        assert raw.status_code == 200

    def test_preview_returns_html_and_missing_asset_warning(self, client):
        asset = self._upload(client).json()
        theme = client.post(
            "/api/v1/content/themes",
            json={"name": "图片主题", "content_type": "email", "master_lang": "zh"},
        ).json()
        variant = client.post(
            f"/api/v1/content/themes/{theme['id']}/variants",
            json={
                "lang": "zh",
                "subject": "Hi {{company_name}}",
                "body_md": (
                    "Hello {{company_name}}\n"
                    f"![样品图](asset:{asset['id']})\n"
                    "![缺失图](asset:999999)\n"
                    "![外链](https://example.com/x.png)"
                ),
            },
        ).json()

        preview = client.post(
            f"/api/v1/content/variants/{variant['id']}/preview",
            json={"vars": {"company_name": "Acme"}},
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["subject"] == "Hi Acme"
        assert "Hello Acme" in data["body"]
        assert "[图片: 样品图]" in data["body"]
        assert "[图片: 缺失图]" in data["body"]
        assert "html" in data and "warnings" in data
        html = data["html"]
        assert f'src="/api/v1/content/assets/{asset["id"]}/raw"' in html
        assert 'alt="样品图"' in html
        assert "缺失图" in html
        assert 'alt="缺失图"' not in html  # 缺失素材不生成 img，仅保留 alt 文字
        # 外链图片不内嵌
        assert 'src="https://example.com/x.png"' not in html
        assert any("999999" in warning for warning in data["warnings"])
