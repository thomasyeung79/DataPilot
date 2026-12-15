"""V5.5 本地语义配置库：不可变修订、结构指纹绑定与原子写入。

本模块是纯服务层：不连接 Streamlit、不创建 Provider、不读取 .env、不发起网络请求、不访问数据行。
只保存语义配置文本与必要元数据（版本、修订号、时间戳、内容指纹、结构指纹、显示名），
不保存数据行、样本、原文件路径、密钥或 API 配置。存储位置为应用用户数据目录，
不写入仓库示例目录或项目数据库目录。

严格校验复用 src.semantic_v5 的 parse_semantic_config / _parse_json 与 MAX_CONFIG_BYTES；
损坏、篡改或不兼容的修订一律拒绝加载，不静默修补、不跳过。
"""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import uuid4

from src.ai_analysis import encode_json
from src.semantic_v5 import (
    MAX_CONFIG_BYTES, SemanticConfig, SemanticError, _parse_json, parse_semantic_config,
)

CATALOG_FORMAT_VERSION = 1
APP_DIR_NAME = "DataPilot"
CATALOG_DIR_NAME = "semantic_catalog"
ENTRIES_DIR_NAME = "entries"
CATALOG_DIR_ENV = "DATAPILOT_SEMANTIC_CATALOG_DIR"
MAX_LABEL_CHARS = 80
# 信封 = 语义配置文本 + 固定元数据；仍复用现有 64 KB 配置大小限制，只给元数据留固定余量。
MAX_ENVELOPE_BYTES = MAX_CONFIG_BYTES + 4096

CATALOG_IO = "CATALOG_IO"
CATALOG_FORMAT = "CATALOG_FORMAT"
CATALOG_VERSION = "CATALOG_VERSION"
CATALOG_TOO_LARGE = "CATALOG_TOO_LARGE"
CATALOG_FINGERPRINT = "CATALOG_FINGERPRINT"
CATALOG_SCHEMA_CHANGED = "CATALOG_SCHEMA_CHANGED"
CATALOG_REVISION = "CATALOG_REVISION"
CATALOG_NOT_FOUND = "CATALOG_NOT_FOUND"
CATALOG_CONFIG_INVALID = "CATALOG_CONFIG_INVALID"

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_ENTRY_ID_RE = re.compile(r"[0-9a-f]{32}")
_FINGERPRINT_RE = re.compile(r"[0-9a-f]{64}")
_REVISION_FILE_RE = re.compile(r"revision-(\d{6})\.json")
_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?\+00:00")
_REVISION_KEYS = frozenset({
    "catalog_format_version", "entry_id", "revision", "created_at_utc",
    "label", "config_text", "content_fingerprint", "schema_fingerprint",
})


class CatalogError(ValueError):
    """可直接展示的配置库错误；消息固定或来自现有校验器，不含路径、密钥或异常正文。"""

    def __init__(self, message, *, category=CATALOG_FORMAT):
        super().__init__(message)
        self.category = category


def _is_inside_project(path: Path) -> bool:
    return path == _PROJECT_ROOT or _PROJECT_ROOT in path.parents


def default_catalog_dir() -> Path:
    """返回应用用户数据目录下的配置库位置；显式覆盖只允许指向项目外的目录。"""
    override = os.environ.get(CATALOG_DIR_ENV)
    if override:
        path = Path(override).expanduser().resolve()
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        path = (root / APP_DIR_NAME / CATALOG_DIR_NAME).resolve()
    elif sys.platform == "darwin":
        path = (Path.home() / "Library" / "Application Support" / APP_DIR_NAME
                / CATALOG_DIR_NAME).resolve()
    else:
        base = os.environ.get("XDG_DATA_HOME")
        root = Path(base) if base else Path.home() / ".local" / "share"
        path = (root / APP_DIR_NAME / CATALOG_DIR_NAME).resolve()
    if _is_inside_project(path):
        raise CatalogError("语义配置库必须存放在应用用户数据目录，不能位于项目目录内。",
                           category=CATALOG_IO)
    return path


def dataset_schema_fingerprint(frame) -> str:
    """只按字段名（有序）与字段类型生成结构指纹；不读取数据行、样本或文件信息。"""
    columns = getattr(frame, "columns", None)
    dtypes = getattr(frame, "dtypes", None)
    if columns is None or dtypes is None:
        raise CatalogError("无法读取数据集字段结构。", category=CATALOG_FORMAT)
    names = [str(name) for name in columns]
    types = [str(dtype) for dtype in dtypes]
    if not names or len(names) != len(types):
        raise CatalogError("数据集字段结构为空或不一致。", category=CATALOG_FORMAT)
    return hashlib.sha256(
        encode_json({"columns": names, "dtypes": types}).encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_label(label) -> str:
    if not isinstance(label, str):
        raise CatalogError("配置显示名必须是文本。", category=CATALOG_FORMAT)
    text = label.strip()
    if len(text) > MAX_LABEL_CHARS or any(ord(char) < 32 for char in text) \
            or "/" in text or "\\" in text:
        raise CatalogError("配置显示名最多 80 字符，且不能包含控制字符或路径分隔符。",
                           category=CATALOG_FORMAT)
    return text


def _validate_entry_id(entry_id) -> None:
    if not isinstance(entry_id, str) or not _ENTRY_ID_RE.fullmatch(entry_id):
        raise CatalogError("配置条目标识无效。", category=CATALOG_FORMAT)


def _validate_revision_number(revision) -> None:
    if type(revision) is not int or not 1 <= revision <= 999999:
        raise CatalogError("修订版本号无效。", category=CATALOG_FORMAT)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("重复键")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("非标准 JSON 常量")


def _decode_envelope(raw) -> "CatalogRevision":
    """静态严格校验信封；不修补、不填充默认值、不忽略未知键。"""
    if not isinstance(raw, (bytes, bytearray)):
        raise CatalogError("配置修订文件必须是 UTF-8 JSON 字节。", category=CATALOG_FORMAT)
    if len(raw) > MAX_ENVELOPE_BYTES:
        raise CatalogError("配置修订文件超过大小上限，拒绝加载。", category=CATALOG_TOO_LARGE)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CatalogError("配置修订文件不是有效 UTF-8 文本。", category=CATALOG_FORMAT) from None
    try:
        envelope = json.loads(text, object_pairs_hook=_unique_pairs,
                              parse_constant=_reject_constant)
    except (ValueError, TypeError):
        raise CatalogError("配置修订文件无效：需要完整 JSON 对象，且不能含重复键或 NaN。",
                           category=CATALOG_FORMAT) from None
    if not isinstance(envelope, dict) or set(envelope) != _REVISION_KEYS:
        raise CatalogError("配置修订文件的元数据键不完整或包含未知键，拒绝加载。",
                           category=CATALOG_FORMAT)
    if type(envelope["catalog_format_version"]) is not int \
            or envelope["catalog_format_version"] != CATALOG_FORMAT_VERSION:
        raise CatalogError("配置修订格式版本不兼容，拒绝加载。", category=CATALOG_VERSION)
    entry_id, revision = envelope["entry_id"], envelope["revision"]
    _validate_entry_id(entry_id)
    _validate_revision_number(revision)
    created_at = envelope["created_at_utc"]
    if not isinstance(created_at, str) or not _TIMESTAMP_RE.fullmatch(created_at):
        raise CatalogError("修订时间戳格式无效，拒绝加载。", category=CATALOG_FORMAT)
    try:
        datetime.fromisoformat(created_at)
    except ValueError:
        raise CatalogError("修订时间戳不是有效 UTC 时间。", category=CATALOG_FORMAT) from None
    label = _normalize_label(envelope["label"])
    config_text = envelope["config_text"]
    if not isinstance(config_text, str) or any(ord(char) < 32 for char in config_text):
        raise CatalogError("保存的语义配置格式无效。", category=CATALOG_FORMAT)
    if len(config_text.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise CatalogError("保存的语义配置超过 64 KB，拒绝加载。", category=CATALOG_TOO_LARGE)
    content_fp, schema_fp = envelope["content_fingerprint"], envelope["schema_fingerprint"]
    for value in (content_fp, schema_fp):
        if not isinstance(value, str) or not _FINGERPRINT_RE.fullmatch(value):
            raise CatalogError("配置指纹格式无效，拒绝加载。", category=CATALOG_FINGERPRINT)
    # 复用现有严格 JSON 解析器校验配置文本形状，并核对静态内容指纹。
    try:
        _parse_json(config_text)
    except SemanticError as exc:
        raise CatalogError(str(exc), category=CATALOG_CONFIG_INVALID) from None
    if hashlib.sha256(config_text.encode("utf-8")).hexdigest() != content_fp:
        raise CatalogError("配置内容指纹不匹配，拒绝加载。", category=CATALOG_FINGERPRINT)
    return CatalogRevision(entry_id, revision, created_at, label,
                           config_text, content_fp, schema_fp)


def _verify_revision(revision: "CatalogRevision", frame) -> SemanticConfig:
    """加载前的动态校验：结构指纹必须一致，且配置必须通过现有严格校验。"""
    if dataset_schema_fingerprint(frame) != revision.schema_fingerprint:
        raise CatalogError("数据集字段结构已变化，请重新确认语义配置后再载入。",
                           category=CATALOG_SCHEMA_CHANGED)
    try:
        config = parse_semantic_config(revision.config_text, frame)
    except SemanticError as exc:
        raise CatalogError(str(exc), category=CATALOG_CONFIG_INVALID) from None
    if config.fingerprint != revision.content_fingerprint:
        raise CatalogError("配置内容指纹不匹配，拒绝加载。", category=CATALOG_FINGERPRINT)
    return config


@dataclass(frozen=True)
class CatalogRevision:
    """一次不可变修订；写入后不改写，编辑只会追加新修订。"""

    entry_id: str
    revision: int
    created_at_utc: str
    label: str
    config_text: str
    content_fingerprint: str
    schema_fingerprint: str

    def binding_token(self) -> str:
        """修订身份令牌：修订号、时间戳、内容与结构指纹共同决定，修订变化必然失效。"""
        return hashlib.sha256(encode_json([
            CATALOG_FORMAT_VERSION, self.entry_id, self.revision, self.created_at_utc,
            self.content_fingerprint, self.schema_fingerprint,
        ]).encode("utf-8")).hexdigest()

    def envelope(self) -> dict:
        return {
            "catalog_format_version": CATALOG_FORMAT_VERSION,
            "entry_id": self.entry_id,
            "revision": self.revision,
            "created_at_utc": self.created_at_utc,
            "label": self.label,
            "config_text": self.config_text,
            "content_fingerprint": self.content_fingerprint,
            "schema_fingerprint": self.schema_fingerprint,
        }

    def display(self) -> str:
        label = self.label or "（未命名）"
        return (f"{self.entry_id[:8]} · r{self.revision} · {self.created_at_utc} · "
                f"{self.content_fingerprint[:12]} · {label}")

    def describe(self) -> tuple[str, ...]:
        return (
            f"条目：{self.entry_id[:8]}；修订号：r{self.revision}",
            f"创建时间（UTC）：{self.created_at_utc}",
            f"内容指纹：{self.content_fingerprint[:16]}；结构指纹：{self.schema_fingerprint[:16]}",
            f"修订绑定：{self.binding_token()[:16]}",
        )


@dataclass(frozen=True)
class CatalogEntry:
    entry_id: str
    revisions: tuple[CatalogRevision, ...]

    @property
    def latest(self) -> CatalogRevision:
        return self.revisions[-1]


class SemanticCatalog:
    """本机配置库；base_dir 显式注入仅用于离线测试或自定义部署。"""

    def __init__(self, base_dir=None):
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else default_catalog_dir()

    @property
    def entries_dir(self) -> Path:
        return self.base_dir / ENTRIES_DIR_NAME

    def _revision_path(self, entry_id, revision) -> Path:
        _validate_entry_id(entry_id)
        _validate_revision_number(revision)
        return self.entries_dir / entry_id / f"revision-{revision:06d}.json"

    def _read_bytes(self, path: Path) -> bytes:
        try:
            with path.open("rb") as handle:
                raw = handle.read(MAX_ENVELOPE_BYTES + 1)
            if len(raw) > MAX_ENVELOPE_BYTES:
                raise CatalogError("配置修订文件超过大小上限，拒绝加载。",
                                   category=CATALOG_TOO_LARGE)
            return raw
        except OSError:
            raise CatalogError("无法读取配置修订文件。", category=CATALOG_IO) from None

    def list_entries(self) -> tuple[CatalogEntry, ...]:
        """列出全部修订；任一文件损坏或不兼容即整体拒绝，不静默跳过。"""
        root = self.entries_dir
        if not root.exists():
            return ()
        if not root.is_dir():
            raise CatalogError("配置库目录结构无效。", category=CATALOG_IO)
        entries = []
        root_items = sorted(root.iterdir())
        if any(not path.is_dir() for path in root_items):
            raise CatalogError("配置库根目录包含无法识别的项目，拒绝加载。",
                               category=CATALOG_FORMAT)
        for entry_dir in root_items:
            _validate_entry_id(entry_dir.name)
            revisions = []
            for path in sorted(entry_dir.iterdir()):
                match = _REVISION_FILE_RE.fullmatch(path.name)
                if path.is_dir() or match is None:
                    raise CatalogError("配置库包含无法识别的修订文件，拒绝加载。",
                                       category=CATALOG_FORMAT)
                revision = _decode_envelope(self._read_bytes(path))
                if revision.entry_id != entry_dir.name or revision.revision != int(match.group(1)):
                    raise CatalogError("修订元数据与文件名不一致，拒绝加载。",
                                       category=CATALOG_FORMAT)
                revisions.append(revision)
            if not revisions or tuple(rev.revision for rev in revisions) != \
                    tuple(range(1, len(revisions) + 1)):
                raise CatalogError("配置条目的修订序列不完整，拒绝加载。",
                                   category=CATALOG_REVISION)
            entries.append(CatalogEntry(entry_dir.name, tuple(revisions)))
        return tuple(entries)

    def _find_entry(self, entry_id) -> CatalogEntry:
        for entry in self.list_entries():
            if entry.entry_id == entry_id:
                return entry
        raise CatalogError("找不到指定配置条目。", category=CATALOG_NOT_FOUND)

    def _encode_envelope(self, revision: CatalogRevision) -> bytes:
        data = json.dumps(revision.envelope(), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(data) > MAX_ENVELOPE_BYTES:
            raise CatalogError("配置修订文件超过大小上限，未写入。", category=CATALOG_TOO_LARGE)
        return data

    def _write_revision(self, revision: CatalogRevision) -> None:
        """临时文件 + fsync + 原子替换；已存在的修订文件绝不覆盖。"""
        path = self._revision_path(revision.entry_id, revision.revision)
        if path.exists():
            raise CatalogError("该修订已存在，不可覆盖。", category=CATALOG_REVISION)
        data = self._encode_envelope(revision)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, path)
            except OSError:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                # 只清理本次可能创建的空条目目录，避免留下导致整体拒绝加载的空壳。
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
                raise CatalogError("语义配置写入失败，未生成新修订。", category=CATALOG_IO) from None
        except OSError:
            raise CatalogError("语义配置目录不可用，未生成新修订。", category=CATALOG_IO) from None

    def _parse_config(self, config_text, frame):
        try:
            return parse_semantic_config(config_text, frame)
        except SemanticError as exc:
            raise CatalogError(str(exc), category=CATALOG_CONFIG_INVALID) from None

    def save_new(self, config_text, frame, *, label="") -> CatalogRevision:
        """校验后保存为新条目的 r1；不改写任何既有修订。"""
        config = self._parse_config(config_text, frame)
        revision = CatalogRevision(
            entry_id=uuid4().hex, revision=1, created_at_utc=_utc_now(),
            label=_normalize_label(label), config_text=config.json_text,
            content_fingerprint=config.fingerprint,
            schema_fingerprint=dataset_schema_fingerprint(frame))
        self._write_revision(revision)
        return revision

    def save_revision(self, entry_id, config_text, frame, *, label=None) -> CatalogRevision:
        """以既有条目为基础追加新修订（即复制修订后再编辑）；结构变化要求重新确认。"""
        _validate_entry_id(entry_id)
        entry = self._find_entry(entry_id)
        schema_fp = dataset_schema_fingerprint(frame)
        if entry.latest.schema_fingerprint != schema_fp:
            raise CatalogError("数据集字段结构已变化，请重新确认语义配置后再保存新修订。",
                               category=CATALOG_SCHEMA_CHANGED)
        config = self._parse_config(config_text, frame)
        revision = CatalogRevision(
            entry_id=entry_id, revision=entry.latest.revision + 1,
            created_at_utc=_utc_now(),
            label=entry.latest.label if label is None else _normalize_label(label),
            config_text=config.json_text, content_fingerprint=config.fingerprint,
            schema_fingerprint=schema_fp)
        self._write_revision(revision)
        return revision

    def load_revision(self, entry_id, revision_number, frame):
        """返回 (SemanticConfig, CatalogRevision)；配置带修订绑定令牌。"""
        _validate_entry_id(entry_id)
        _validate_revision_number(revision_number)
        path = self._revision_path(entry_id, revision_number)
        if not path.is_file():
            raise CatalogError("找不到指定配置修订。", category=CATALOG_NOT_FOUND)
        revision = _decode_envelope(self._read_bytes(path))
        if revision.entry_id != entry_id or revision.revision != revision_number:
            raise CatalogError("修订元数据与请求的修订不一致，拒绝加载。",
                               category=CATALOG_FORMAT)
        config = _verify_revision(revision, frame)
        return replace(config, revision_token=revision.binding_token()), revision

    def export_revision(self, entry_id, revision_number) -> bytes:
        """导出严格信封 JSON；不含数据行、样本、路径、密钥或 API 配置。"""
        _validate_entry_id(entry_id)
        _validate_revision_number(revision_number)
        path = self._revision_path(entry_id, revision_number)
        if not path.is_file():
            raise CatalogError("找不到指定配置修订。", category=CATALOG_NOT_FOUND)
        revision = _decode_envelope(self._read_bytes(path))
        if revision.entry_id != entry_id or revision.revision != revision_number:
            raise CatalogError("修订元数据与请求的修订不一致，拒绝导出。",
                               category=CATALOG_FORMAT)
        return self._encode_envelope(revision)

    def import_revision(self, raw, frame, *, label=None) -> CatalogRevision:
        """校验后导入为本地新条目的 r1；损坏或不兼容则拒绝，不覆盖既有文件。"""
        source = _decode_envelope(raw)
        config = _verify_revision(source, frame)
        revision = CatalogRevision(
            entry_id=uuid4().hex, revision=1, created_at_utc=_utc_now(),
            label=source.label if label is None else _normalize_label(label),
            config_text=config.json_text, content_fingerprint=config.fingerprint,
            schema_fingerprint=dataset_schema_fingerprint(frame))
        self._write_revision(revision)
        return revision
