"""离线刮削的任务入口: 仅读取同目录附属文件并复用既有元数据写入与资源存储."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from PIL import Image

from amane.config import HotSettings
from amane.db.models import MediaFileStatus
from amane.enums import LibraryAutomation, MetadataField, ScrapeMode
from amane.handlers import ScrapeHandler, ScrapePayload
from amane.media.resource_store import internal_url_hash
from amane.parsing import ContentType

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from amane.db.models import Resource
    from amane.db.repository import Repository
    from amane.media import ResourceStore

NFO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<movie>
  <plot>离线剧情</plot>
  <num>ABC-001</num>
  <title>ABC-001 离线标题</title>
  <actor>
    <name>演员 甲</name>
  </actor>
  <director>导演一</director>
  <rating>8.5</rating>
  <runtime>120</runtime>
  <release>2024-04-25</release>
  <series>系列名</series>
  <studio>DANDY</studio>
  <publisher>发行方</publisher>
  <tag>标签A</tag>
  <poster>https://img.example/poster.jpg</poster>
  <cover>https://img.example/cover.jpg</cover>
  <trailer>https://example.com/trailer.mp4</trailer>
</movie>
"""


class RecordingFactory:
    """在线路径只会走到取爬虫这一步; 返回空映射即失败, 不发网络请求."""

    def __init__(self) -> None:
        self.calls = 0

    async def get_crawlers(self, names: Iterable[str]) -> dict:
        self.calls += 1
        return {}


def _handler(repo: Repository, resource_store: ResourceStore, factory: RecordingFactory | None = None) -> ScrapeHandler:
    return ScrapeHandler(
        repo=repo,
        factory=factory if factory is not None else RecordingFactory(),
        resource_store=resource_store,
        pipeline_config=HotSettings(),
    )


def _write_image(path: Path, color: str | tuple[int, int, int] = "red") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 36), color).save(path)


def _write_movie(folder: Path, stem: str, *, nfo: str | None = NFO_XML) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    video = folder / f"{stem}.mp4"
    video.write_bytes(b"video")
    if nfo is not None:
        (folder / f"{stem}.nfo").write_text(nfo, encoding="utf-8")
    return video


async def _offline_library(repo: Repository, root: Path, *, mode: ScrapeMode = ScrapeMode.OFFLINE) -> int:
    library = await repo.create_library(
        name="offline",
        path=str(root),
        automation=LibraryAutomation.NONE,
        scrape_mode=mode,
        write_nfo=False,
    )
    assert library.id is not None
    return library.id


@pytest.mark.asyncio(loop_scope="function")
async def test_offline_scrape_populates_metadata_and_imports_images(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    library_id = await _offline_library(repo, root)
    folder = root / "ABC-001-离线资源"
    video = _write_movie(folder, "ABC-001-C")
    poster = folder / "ABC-001-C-poster.jpg"
    thumb = folder / "ABC-001-C-thumb.jpg"
    _write_image(poster, "red")
    _write_image(thumb, "green")
    extra = folder / "extrafanart"
    extra_sources: list[Path] = []
    for index in range(1, 13):
        path = extra / f"fanart{index}.jpg"
        _write_image(path, (index * 10, 0, 0))
        extra_sources.append(path)
    media = await repo.create_media_file(library_id=library_id, path=str(video))
    assert media.id is not None
    factory = RecordingFactory()

    result = await _handler(repo, resource_store, factory).handle(
        ScrapePayload(media_file_id=media.id, number="ABC-001", content_type=ContentType.CENSORED)
    )

    assert result.success is True
    assert result.result is not None
    metadata = await repo.get_metadata_by_number("ABC-001")
    assert metadata is not None
    assert result.result.metadata_id == metadata.id
    assert metadata.title == "离线标题"
    assert metadata.actors == ["演员甲"]
    assert metadata.studio == "DANDY"
    assert metadata.publisher == "发行方"
    assert metadata.release == "2024-04-25"
    assert metadata.runtime == 120
    assert metadata.tags == ["标签A"]
    assert metadata.series == "系列名"
    assert metadata.plot == "离线剧情"
    assert metadata.directors == ["导演一"]
    assert metadata.scores == {"offline": 8.5}
    assert metadata.trailer_urls == ["https://example.com/trailer.mp4"]
    assert metadata.poster_urls[0].startswith("/api/resources/")
    assert metadata.thumb_urls[0].startswith("/api/resources/")
    assert list(metadata.extrafanart_urls) == ["offline"]
    assert len(metadata.extrafanart_urls["offline"]) == 12
    assert (
        resource_store.full_path(await _resource_record(resource_store, metadata.poster_urls[0])).read_bytes()
        == poster.read_bytes()
    )
    assert (
        resource_store.full_path(await _resource_record(resource_store, metadata.thumb_urls[0])).read_bytes()
        == thumb.read_bytes()
    )
    for url, source in zip(metadata.extrafanart_urls["offline"], extra_sources, strict=True):
        assert resource_store.full_path(await _resource_record(resource_store, url)).read_bytes() == source.read_bytes()
    assert result.result.field_sources["title"] == "offline"
    assert result.result.field_sources["actors"] == "offline"
    assert result.result.field_sources["plot"] == "offline"
    assert metadata.raw["offline"]["title"] == "离线标题"
    updated_media = await repo.get_media_file(media.id)
    assert updated_media is not None
    assert updated_media.status is MediaFileStatus.SCRAPED
    assert updated_media.metadata_id == metadata.id
    assert factory.calls == 0


async def _resource_record(resource_store: ResourceStore, internal_url: str) -> Resource:
    url_hash = internal_url_hash(internal_url)
    assert url_hash is not None
    found = await resource_store.get_by_url_hash(url_hash)
    assert found is not None
    return found[0]


@pytest.mark.asyncio(loop_scope="function")
async def test_offline_scrape_mode_resolution(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    handler = _handler(repo, resource_store)
    offline_root = tmp_path / "offline-library"
    online_root = tmp_path / "online-library"
    offline_library_id = await _offline_library(repo, offline_root, mode=ScrapeMode.OFFLINE)
    online_library_id = await _offline_library(repo, online_root, mode=ScrapeMode.ONLINE)

    default_video = _write_movie(offline_root / "default", "ABC-001")
    default_media = await repo.create_media_file(library_id=offline_library_id, path=str(default_video))
    explicit_video = _write_movie(online_root / "explicit", "ABC-002")
    explicit_media = await repo.create_media_file(library_id=online_library_id, path=str(explicit_video))
    online_video = _write_movie(online_root / "online", "ABC-003")
    online_media = await repo.create_media_file(library_id=online_library_id, path=str(online_video))

    default_result = await handler.handle(
        ScrapePayload(media_file_id=default_media.id, number="ABC-001", content_type=ContentType.CENSORED)
    )
    explicit_result = await handler.handle(
        ScrapePayload(
            media_file_id=explicit_media.id,
            number="ABC-002",
            content_type=ContentType.CENSORED,
            mode=ScrapeMode.OFFLINE,
        )
    )
    online_result = await handler.handle(
        ScrapePayload(media_file_id=online_media.id, number="ABC-003", content_type=ContentType.CENSORED)
    )

    assert default_result.success is True
    assert explicit_result.success is True
    assert online_result.success is False
    assert online_result.error is not None and "来源" in online_result.error
    assert await repo.get_metadata_by_number("ABC-003") is None


@pytest.mark.asyncio(loop_scope="function")
async def test_offline_scrape_reports_missing_and_invalid_sources(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    library_id = await _offline_library(repo, root)
    empty_video = _write_movie(root / "empty", "ABC-010", nfo=None)
    broken_video = _write_movie(root / "broken", "ABC-011", nfo="<movie><title>broken</title>")
    empty_media = await repo.create_media_file(library_id=library_id, path=str(empty_video))
    broken_media = await repo.create_media_file(library_id=library_id, path=str(broken_video))
    handler = _handler(repo, resource_store)

    empty_result = await handler.handle(
        ScrapePayload(media_file_id=empty_media.id, number="ABC-010", content_type=ContentType.CENSORED)
    )
    broken_result = await handler.handle(
        ScrapePayload(media_file_id=broken_media.id, number="ABC-011", content_type=ContentType.CENSORED)
    )

    assert empty_result.success is False
    assert empty_result.error is not None and "未找到" in empty_result.error
    assert broken_result.success is False
    assert broken_result.error is not None and "NFO 解析失败" in broken_result.error
    assert await repo.get_metadata_by_number("ABC-010") is None
    assert await repo.get_metadata_by_number("ABC-011") is None


@pytest.mark.asyncio(loop_scope="function")
async def test_offline_scrape_respects_locked_fields(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    library_id = await _offline_library(repo, root)
    video = _write_movie(root / "locked", "ABC-020")
    media = await repo.create_media_file(library_id=library_id, path=str(video))
    seeded = await repo.upsert_metadata(
        number="ABC-020", title="手动标题", field_sources={"title": "manual-src"}, tags=["旧标签"]
    )
    assert seeded.id is not None
    await repo.set_metadata_locks(seeded.id, [MetadataField.TITLE])

    result = await _handler(repo, resource_store).handle(
        ScrapePayload(media_file_id=media.id, number="ABC-020", content_type=ContentType.CENSORED)
    )

    assert result.success is True
    updated = await repo.get_metadata_by_number("ABC-020")
    assert updated is not None
    assert updated.title == "手动标题"
    assert updated.tags == ["标签A"]
    assert updated.field_sources["title"] == "manual-src"
    assert updated.locked_fields == ["title"]


@pytest.mark.asyncio(loop_scope="function")
async def test_offline_image_only_scrape_preserves_existing_text(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    library_id = await _offline_library(repo, root)
    video = _write_movie(root / "image-only", "ABC-030", nfo=None)
    _write_image(video.parent / "ABC-030-poster.jpg")
    media = await repo.create_media_file(library_id=library_id, path=str(video))
    seeded = await repo.upsert_metadata(
        number="ABC-030", title="保留标题", plot="保留简介", field_sources={"title": "manual"}
    )
    assert seeded.id is not None

    result = await _handler(repo, resource_store).handle(
        ScrapePayload(media_file_id=media.id, number="ABC-030", content_type=ContentType.CENSORED)
    )

    assert result.success is True
    updated = await repo.get_metadata_by_number("ABC-030")
    assert updated is not None
    assert updated.title == "保留标题"
    assert updated.plot == "保留简介"
    assert updated.field_sources == {"title": "manual"}
    assert updated.poster_urls[0].startswith("/api/resources/")


@pytest.mark.asyncio(loop_scope="function")
async def test_offline_nfo_url_is_kept_when_local_image_is_missing(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    library_id = await _offline_library(repo, root)
    video = _write_movie(root / "remote-fallback", "ABC-040")
    media = await repo.create_media_file(library_id=library_id, path=str(video))

    result = await _handler(repo, resource_store).handle(
        ScrapePayload(media_file_id=media.id, number="ABC-040", content_type=ContentType.CENSORED)
    )

    assert result.success is True
    updated = await repo.get_metadata_by_number("ABC-040")
    assert updated is not None
    assert updated.poster_urls == ["https://img.example/poster.jpg"]
    assert updated.thumb_urls == ["https://img.example/cover.jpg"]
    assert await resource_store.list_all() == []
