"""离线刮削的本地来源: 读取视频同目录的 NFO 与图片文件, 不访问网络.

资源匹配只依据视频路径推导候选文件名, 不扫描库根, 也不跨目录猜测. NFO 解析失败抛
``OfflineNfoError``, 由调用方作为任务失败上报; 没有任何本地附属文件时返回 ``None``.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from ..crawlers.models import FilmActor, MediaMetadata
from ..utils.text import normalize_long_text, strip_illegal_xml_chars

if TYPE_CHECKING:
    from collections.abc import Sequence

IMAGE_EXTENSIONS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
"""离线刮削可导入的图片扩展名; 与 ResourceStore.import_local_image 的内容判定共同生效."""

_EXTRAFANART_DIR_NAMES: tuple[str, ...] = ("extrafanart", "extrafanarts")
_DIGITS = re.compile(r"(\d+)")
_INTEGER = re.compile(r"\d+")
_BARE_AMPERSAND = re.compile(r"&(?!(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#x[0-9a-fA-F]+);)")


class OfflineNfoError(ValueError):
    """NFO 无法读取或不是可识别的 Kodi movie NFO."""


class OfflineNfo(MediaMetadata):
    """NFO 解析结果. 字段名与 ``MediaMetadata`` 一致, 可直接作为 raw 快照落库."""

    external_ids: dict[str, str] = Field(default_factory=dict)
    source_urls: dict[str, str] = Field(default_factory=dict)


class OfflineSource(BaseModel):
    """一个媒体文件可用的离线来源: NFO 与按用途分组的本地图片."""

    video_path: Path
    nfo_path: Path | None = None
    nfo: OfflineNfo | None = None
    poster_files: list[Path] = Field(default_factory=list)
    thumb_files: list[Path] = Field(default_factory=list)
    extrafanart_files: list[Path] = Field(default_factory=list)


def _entries(directory: Path) -> tuple[dict[str, Path], dict[str, Path]]:
    """目录直系子项的小写名索引. 读不到目录时返回两个空表."""
    files: dict[str, Path] = {}
    dirs: dict[str, Path] = {}
    try:
        children = list(directory.iterdir())
    except OSError:
        return files, dirs
    for child in children:
        key = child.name.casefold()
        try:
            if child.is_dir():
                dirs[key] = child
            elif child.is_file():
                files[key] = child
        except OSError:
            continue
    return files, dirs


def _pick(files: dict[str, Path], stems: Sequence[str], extensions: Sequence[str]) -> list[Path]:
    """按候选主干与扩展名的优先顺序取存在且不重复的文件."""
    out: list[Path] = []
    seen: set[str] = set()
    for stem in stems:
        if not stem:
            continue
        for ext in extensions:
            key = f"{stem}{ext}".casefold()
            path = files.get(key)
            if path is not None and key not in seen:
                seen.add(key)
                out.append(path)
    return out


def _natural_key(path: Path) -> tuple[tuple[int, int | str], ...]:
    """``fanart2`` 排在 ``fanart10`` 之前; 纯数字段按数值比较."""
    parts = _DIGITS.split(path.name.casefold())
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts if part)


def _extrafanart_files(dirs: dict[str, Path]) -> list[Path]:
    folder = next((dirs[name] for name in _EXTRAFANART_DIR_NAMES if name in dirs), None)
    if folder is None:
        return []
    files, _ = _entries(folder)
    found = [path for key, path in files.items() if any(key.endswith(ext) for ext in IMAGE_EXTENSIONS)]
    return sorted(found, key=_natural_key)


def _child_text(root: ET.Element, *tags: str) -> str | None:
    """按标签优先顺序取首个非空直系文本."""
    for tag in tags:
        for child in root.findall(tag):
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return None


def _inner_xml(element: ET.Element) -> str:
    """保留子元素标记的正文, 供长文本把 <br/> / <p> 转成换行."""
    serialized = ET.tostring(element, encoding="unicode")
    open_end = serialized.find(">")
    if open_end < 0 or serialized[: open_end + 1].endswith("/>"):
        return ""
    close_start = serialized.rfind("</")
    if close_start <= open_end:
        return ""
    return serialized[open_end + 1 : close_start]


def _plot(root: ET.Element) -> str | None:
    for tag in ("plot", "outline", "originalplot"):
        for child in root.findall(tag):
            text = normalize_long_text(_inner_xml(child))
            if text:
                return text
    return None


def _unique_texts(root: ET.Element, *tags: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        for child in root.findall(tag):
            text = (child.text or "").strip()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
    return out


def _series(root: ET.Element) -> str | None:
    series = _child_text(root, "series")
    if series:
        return series
    for element in root.findall("set"):
        name = (element.findtext("name") or "").strip()
        if name:
            return name
    return None


def _strip_title_number(number: str, title: str, *extra_numbers: str) -> str:
    """去掉 NFO 显示标题开头的番号前缀, 与写 NFO 时的拼接互逆. 番号后一个字符是字母数字时不剥."""
    text = title.strip()
    for prefix in (number, *extra_numbers):
        if not prefix:
            continue
        match = re.match(re.escape(prefix), text, re.IGNORECASE)
        if match is None:
            continue
        rest = text[match.end() :]
        if not rest or not rest[0].isalnum():
            stripped = rest.strip()
            if stripped:
                return stripped
    return text


def _actors(root: ET.Element) -> list[FilmActor]:
    out: list[FilmActor] = []
    seen: set[str] = set()
    for element in root.findall("actor"):
        name = (element.findtext("name") or "").strip()
        if not name:
            continue
        actor = FilmActor(name=name)
        if not actor.name or actor.name in seen:
            continue
        seen.add(actor.name)
        out.append(actor)
    return out


def _runtime(root: ET.Element) -> int | None:
    text = _child_text(root, "runtime")
    if text is None:
        return None
    match = _INTEGER.search(text)
    if match is None:
        return None
    value = int(match.group(0))
    return value if value > 0 else None


def _rating(root: ET.Element) -> float | None:
    text = _child_text(root, "rating")
    if text is None:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _ids(root: ET.Element) -> tuple[dict[str, str], dict[str, str]]:
    """``<uniqueid type>`` 与 ``<site>id`` 形态的标识; URL 值归入来源链接."""
    external_ids: dict[str, str] = {}
    source_urls: dict[str, str] = {}
    for child in root:
        tag = child.tag.casefold()
        text = (child.text or "").strip()
        if not text:
            continue
        if tag == "uniqueid":
            key = (child.attrib.get("type") or "").strip().casefold()
            if key:
                external_ids.setdefault(key, text)
        elif tag.endswith("id") and len(tag) > 2:
            key = tag[:-2]
            if text.startswith(("http://", "https://")):
                source_urls.setdefault(key, text)
            else:
                external_ids.setdefault(key, text)
    return external_ids, source_urls


def parse_nfo(path: Path, *, number: str) -> OfflineNfo:
    """解析 Kodi ``<movie>`` NFO; ``number`` 是条目的库内番号, 不信任 NFO 自带番号覆盖它."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise OfflineNfoError(f"无法读取 NFO: {path.name} ({exc})") from exc
    if not raw.strip():
        raise OfflineNfoError(f"NFO 为空: {path.name}")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        # 媒体服务器与整理工具生成的 NFO 常把 URL 里的裸 & 或控制字符原样写出; 清洗后重试一次.
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = raw.decode("gb18030")
            except UnicodeDecodeError:
                raise OfflineNfoError(f"NFO 编码无法识别: {path.name}") from exc
        repaired = _BARE_AMPERSAND.sub("&amp;", strip_illegal_xml_chars(text))
        try:
            root = ET.fromstring(repaired)
        except ET.ParseError as retry_exc:
            raise OfflineNfoError(f"NFO 解析失败: {path.name} ({retry_exc})") from exc
    if root.tag.casefold() != "movie":
        raise OfflineNfoError(f"NFO 根节点必须是 movie: {path.name} (实际为 {root.tag})")

    nfo_number = _child_text(root, "num")
    raw_title = _child_text(root, "title") or _child_text(root, "originaltitle")
    title = _strip_title_number(number, raw_title, nfo_number or "") if raw_title else None
    external_ids, source_urls = _ids(root)
    poster = _child_text(root, "poster")
    cover = _child_text(root, "cover", "thumb")
    trailer = _child_text(root, "trailer")
    return OfflineNfo(
        number=nfo_number or number,
        title=title,
        actors=_actors(root),
        studio=_child_text(root, "studio", "maker"),
        publisher=_child_text(root, "publisher", "label"),
        release=_child_text(root, "release", "premiered"),
        runtime=_runtime(root),
        tags=_unique_texts(root, "tag", "genre"),
        series=_series(root),
        plot=_plot(root),
        directors=_unique_texts(root, "director"),
        poster_urls=[poster] if poster else [],
        thumb_urls=[cover] if cover else [],
        trailer_urls=[trailer] if trailer else [],
        score=_rating(root),
        score_max=10.0,
        external_ids=external_ids,
        source_urls=source_urls,
    )


def discover_offline_source(video_path: Path, number: str) -> OfflineSource | None:
    """按视频路径查找同目录 NFO 与图片. 没有可用附属文件时返回 ``None``."""
    directory = video_path.parent
    files, dirs = _entries(directory)
    nfo_path: Path | None = None
    for stem in (video_path.stem, number, directory.name, "movie"):
        if not stem:
            continue
        nfo_path = files.get(f"{stem}.nfo".casefold())
        if nfo_path is not None:
            break
    nfo = parse_nfo(nfo_path, number=number) if nfo_path is not None else None

    poster_files = _pick(
        files,
        (f"{video_path.stem}-poster", f"{number}-poster", f"{directory.name}-poster", "poster", "folder", "cover"),
        IMAGE_EXTENSIONS,
    )
    thumb_files = _pick(
        files,
        (
            f"{video_path.stem}-thumb",
            f"{video_path.stem}-fanart",
            f"{video_path.stem}-backdrop",
            f"{number}-thumb",
            f"{number}-fanart",
            "thumb",
            "fanart",
            "backdrop",
            "landscape",
            video_path.stem,
        ),
        IMAGE_EXTENSIONS,
    )
    extrafanart_files = _extrafanart_files(dirs)
    if nfo is None and not poster_files and not thumb_files and not extrafanart_files:
        return None
    return OfflineSource(
        video_path=video_path,
        nfo_path=nfo_path,
        nfo=nfo,
        poster_files=poster_files,
        thumb_files=thumb_files,
        extrafanart_files=extrafanart_files,
    )
