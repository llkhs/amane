"""离线刮削本地来源的 NFO 解析、资源发现与本地图片导入."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from PIL import Image

from amane.enums import ActorGender
from amane.media import OfflineNfoError, discover_offline_source, parse_nfo

if TYPE_CHECKING:
    from pathlib import Path

    from amane.media import ResourceStore

NFO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<movie>
  <plot>第一段<br/>第二段 &amp; 更多</plot>
  <outline>only outline</outline>
  <num>DANDY-915</num>
  <title>DANDY-915 未知演员 标题</title>
  <actor>
    <name>演员 甲</name>
    <type>Actor</type>
  </actor>
  <actor>
    <name>演员 乙</name>
  </actor>
  <actor>
    <name>演员甲</name>
  </actor>
  <director>导演一</director>
  <director>导演二</director>
  <rating>4.2</rating>
  <runtime>145 min</runtime>
  <release>2024-04-25</release>
  <series>系列名</series>
  <set>
    <name>集合名</name>
  </set>
  <studio>DANDY</studio>
  <maker>Maker</maker>
  <publisher>发行</publisher>
  <label>Label</label>
  <tag>标签A</tag>
  <genre>标签A</genre>
  <tag>标签B</tag>
  <poster>https://img.example/poster.jpg</poster>
  <cover>https://img.example/cover.jpg</cover>
  <trailer>https://example.com/trailer.mp4?a=1&b=2</trailer>
  <dmmid>https://video.dmm.co.jp/av/content/?id=abc&i3_ord=1</dmmid>
  <javdbsearchid>DANDY-915</javdbsearchid>
  <uniqueid type="tmdb">12345</uniqueid>
</movie>
"""


def _write_image(path: Path, color: str = "red", size: tuple[int, int] = (24, 36)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)


def test_parse_nfo_maps_kodi_fields(tmp_path: Path) -> None:
    nfo_path = tmp_path / "DANDY-915-C.nfo"
    nfo_path.write_text(NFO_XML, encoding="utf-8")

    nfo = parse_nfo(nfo_path, number="DANDY-915")

    assert nfo.number == "DANDY-915"
    assert nfo.title == "未知演员 标题"
    assert [(actor.name, actor.gender) for actor in nfo.actors] == [
        ("演员甲", ActorGender.UNKNOWN),
        ("演员乙", ActorGender.UNKNOWN),
    ]
    assert nfo.studio == "DANDY"
    assert nfo.publisher == "发行"
    assert nfo.release == "2024-04-25"
    assert nfo.runtime == 145
    assert nfo.score == pytest.approx(4.2)
    assert nfo.tags == ["标签A", "标签B"]
    assert nfo.series == "系列名"
    assert nfo.plot == "第一段\n第二段 & 更多"
    assert nfo.directors == ["导演一", "导演二"]
    assert nfo.poster_urls == ["https://img.example/poster.jpg"]
    assert nfo.thumb_urls == ["https://img.example/cover.jpg"]
    assert nfo.trailer_urls == ["https://example.com/trailer.mp4?a=1&b=2"]
    assert nfo.external_ids == {"javdbsearch": "DANDY-915", "tmdb": "12345"}
    assert nfo.source_urls == {"dmm": "https://video.dmm.co.jp/av/content/?id=abc&i3_ord=1"}


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "为空"),
        (b"<tvshow><title>x</title></tvshow>", "根节点必须是 movie"),
        (b"<movie><title>x</title>", "NFO \u89e3\u6790\u5931\u8d25"),
    ],
)
def test_parse_nfo_rejects_invalid_files(tmp_path: Path, content: bytes, message: str) -> None:
    nfo_path = tmp_path / "bad.nfo"
    nfo_path.write_bytes(content)

    with pytest.raises(OfflineNfoError, match=message):
        parse_nfo(nfo_path, number="BAD-001")


def test_parse_nfo_reports_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(OfflineNfoError, match="无法读取 NFO"):
        parse_nfo(tmp_path / "missing.nfo", number="BAD-001")


def test_discover_prefers_video_stem_and_natural_sorts_extrafanart(tmp_path: Path) -> None:
    folder = tmp_path / "movie"
    folder.mkdir()
    video = folder / "ABC-123-C.mp4"
    video.write_bytes(b"")
    (folder / "ABC-123-C.nfo").write_text("<movie><title>ABC-123 标题</title></movie>", encoding="utf-8")
    (folder / "ABC-123-C-poster.png").write_bytes(b"png")
    (folder / "ABC-123-C-poster.jpg").write_bytes(b"jpg")
    (folder / "poster.jpg").write_bytes(b"generic poster")
    (folder / "ABC-123-C-thumb.jpg").write_bytes(b"thumb")
    (folder / "ABC-123-C-fanart.jpg").write_bytes(b"fanart")
    (folder / "fanart.jpg").write_bytes(b"generic fanart")
    extra = folder / "extrafanart"
    extra.mkdir()
    for name in ("fanart10.jpg", "fanart2.jpg", "fanart1.jpg", "notes.txt"):
        (extra / name).write_bytes(b"x")

    source = discover_offline_source(video, "ABC-123")

    assert source is not None
    assert source.nfo_path == folder / "ABC-123-C.nfo"
    assert [path.name for path in source.poster_files] == [
        "ABC-123-C-poster.jpg",
        "ABC-123-C-poster.png",
        "poster.jpg",
    ]
    assert [path.name for path in source.thumb_files] == [
        "ABC-123-C-thumb.jpg",
        "ABC-123-C-fanart.jpg",
        "fanart.jpg",
    ]
    assert [path.name for path in source.extrafanart_files] == ["fanart1.jpg", "fanart2.jpg", "fanart10.jpg"]


def test_discover_falls_back_to_folder_conventions(tmp_path: Path) -> None:
    folder = tmp_path / "movie"
    folder.mkdir()
    video = folder / "video.mp4"
    video.write_bytes(b"")
    (folder / "movie.nfo").write_text("<movie><title>ABC-124 标题</title></movie>", encoding="utf-8")
    (folder / "poster.jpg").write_bytes(b"poster")
    (folder / "fanart.jpg").write_bytes(b"fanart")

    source = discover_offline_source(video, "ABC-124")

    assert source is not None
    assert source.nfo_path == folder / "movie.nfo"
    assert [path.name for path in source.poster_files] == ["poster.jpg"]
    assert [path.name for path in source.thumb_files] == ["fanart.jpg"]


def test_discover_returns_none_without_assets(tmp_path: Path) -> None:
    video = tmp_path / "ABC-125.mp4"
    video.write_bytes(b"")

    assert discover_offline_source(video, "ABC-125") is None


@pytest.mark.asyncio(loop_scope="function")
async def test_import_local_image_is_content_addressed(resource_store: ResourceStore, tmp_path: Path) -> None:
    first_path = tmp_path / "poster.jpg"
    _write_image(first_path, "red")
    second_path = tmp_path / "poster-copy.jpg"
    _write_image(second_path, "blue")
    not_image = tmp_path / "fake.jpg"
    not_image.write_text("not an image", encoding="utf-8")

    first = await resource_store.import_local_image(first_path)
    repeated = await resource_store.import_local_image(first_path)
    second = await resource_store.import_local_image(second_path)
    rejected = await resource_store.import_local_image(not_image)
    missing = await resource_store.import_local_image(tmp_path / "missing.jpg")

    assert first is not None
    assert first.url.startswith("local:")
    assert resource_store.full_path(first).is_file()
    assert repeated is not None and repeated.id == first.id
    assert second is not None and second.url != first.url
    assert rejected is None
    assert missing is None
