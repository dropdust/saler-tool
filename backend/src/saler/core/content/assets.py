"""邮件图片素材存储服务（010-email-inline-images）。

- 元数据入库（content_asset），文件写入 ``<data_dir>/assets/email/<id><ext>``；
- 原始文件名只保留安全 basename，绝不参与磁盘路径拼装（防路径穿越）；
- content-type、扩展名与真实魔数三重校验；单张上限 1 MiB。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from loguru import logger
from sqlalchemy.orm import Session

from saler.core.errors import NotFound, ValidationFailed
from saler.db.models import ContentAsset
from saler.services.datadir import resolve_data_dir

MAX_ASSET_BYTES = 1024 * 1024  # 1 MiB

ALLOWED_IMAGE_TYPES: dict[str, tuple[str, ...]] = {
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/gif": (".gif",),
    "image/webp": (".webp",),
}
EXT_BY_MIME: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
SAFE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})


class AssetMissing(NotFound):
    """素材记录不存在或磁盘文件丢失（发送/预览时降级为文字说明）。"""


def asset_dir(data_dir: Path | str | None = None) -> Path:
    base = Path(data_dir) if data_dir is not None else resolve_data_dir()
    return base / "assets" / "email"


def ensure_asset_dir(data_dir: Path | str | None = None) -> Path:
    path = asset_dir(data_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def sanitize_filename(filename: str | None) -> str:
    """只保留安全 basename；剔除路径分隔符、控制字符与过长后缀。"""
    raw = (filename or "").replace("\\", "/")
    name = raw.rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in "\r\n\t").strip()
    if len(name) > 255:
        stem, dot, ext = name.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            name = f"{stem[: 255 - len(ext) - 1]}.{ext}"
        else:
            name = name[:255]
    if name in ("", ".", ".."):
        name = "image"
    return name


def detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _normalize_mime(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def create_asset(
    db: Session,
    *,
    filename: str | None,
    content_type: str | None,
    data: bytes,
    data_dir: Path | str | None = None,
) -> ContentAsset:
    clean_name = sanitize_filename(filename)
    extension = Path(clean_name).suffix.lower()
    mime = _normalize_mime(content_type)
    if mime not in ALLOWED_IMAGE_TYPES:
        raise ValidationFailed("仅支持 PNG、JPEG、GIF、WebP 图片格式")
    if extension not in ALLOWED_IMAGE_TYPES[mime]:
        raise ValidationFailed(
            f"图片扩展名与类型不匹配：{extension or '无扩展名'}（声明类型 {mime}）"
        )
    if not data:
        raise ValidationFailed("图片文件为空")
    if len(data) > MAX_ASSET_BYTES:
        raise ValidationFailed(
            f"图片大小超过 1 MB 上限（当前 {len(data) / 1024 / 1024:.2f} MB）"
        )
    detected = detect_image_mime(data)
    if detected is None:
        raise ValidationFailed("文件内容不是有效的图片（魔数校验失败）")
    if detected != mime:
        raise ValidationFailed(
            f"图片实际格式与声明类型不一致（声明 {mime}，实际 {detected}）"
        )

    row = ContentAsset(
        filename=clean_name,
        mime=mime,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    db.add(row)
    db.flush()
    target = ensure_asset_dir(data_dir) / f"{row.id}{EXT_BY_MIME[mime]}"
    try:
        target.write_bytes(data)
    except OSError as exc:
        db.rollback()
        raise ValidationFailed(f"保存图片失败：{exc}") from exc
    db.commit()
    db.refresh(row)
    return row


def get_asset(db: Session, asset_id: int) -> ContentAsset:
    row = db.get(ContentAsset, asset_id)
    if row is None:
        raise NotFound("图片素材")
    return row


def list_assets(db: Session) -> list[ContentAsset]:
    return db.query(ContentAsset).order_by(ContentAsset.id.asc()).all()


def asset_path(asset: ContentAsset, data_dir: Path | str | None = None) -> Path:
    extension = EXT_BY_MIME.get(asset.mime) or Path(sanitize_filename(asset.filename)).suffix.lower()
    if extension not in SAFE_EXTENSIONS:
        extension = ".bin"
    return asset_dir(data_dir) / f"{asset.id}{extension}"


def load_asset(
    db: Session, asset_id: int, data_dir: Path | str | None = None
) -> tuple[ContentAsset, bytes]:
    row = db.get(ContentAsset, asset_id)
    if row is None:
        raise AssetMissing(f"图片素材 #{asset_id} 不存在或已删除")
    path = asset_path(row, data_dir)
    if not path.is_file():
        raise AssetMissing(f"图片素材 #{asset_id} 的文件丢失（{row.filename}）")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise AssetMissing(f"图片素材 #{asset_id} 的文件无法读取（{row.filename}）") from exc
    return row, data


def asset_exists(db: Session, asset_id: int, data_dir: Path | str | None = None) -> bool:
    row = db.get(ContentAsset, asset_id)
    if row is None:
        return False
    return asset_path(row, data_dir).is_file()


def delete_asset(db: Session, asset_id: int, data_dir: Path | str | None = None) -> None:
    row = get_asset(db, asset_id)
    path = asset_path(row, data_dir)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("删除图片素材文件失败：{}", path)
    db.delete(row)
    db.commit()
