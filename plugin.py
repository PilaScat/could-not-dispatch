from __future__ import annotations

import json
import logging
import math
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

try:
    from .could_not_dispatch import media as media_module
    from .could_not_dispatch import process, sources, targeting
    from .could_not_dispatch import state as state_module
    from .could_not_dispatch.constants import (
        API_KEY_ENV,
        DEFAULT_API_URL,
        DEFAULT_PORT,
        HEALTH_PATH,
        IN_USE_FILE_NAME,
        IN_USE_FONT_SUFFIXES,
        IN_USE_TOP_PERCENT,
        IN_USE_TOP_RANGE,
        LISTEN_HOST,
        PLUGIN_DESCRIPTION,
        PLUGIN_NAME,
        PLUGIN_SLUG,
        PLUGIN_VERSION,
        SOURCE_CHECK_ACTION,
        STARTUP_PROBE_SECONDS,
        STREAM_NAME,
        STREAM_PATH,
        SUPERVISE_INTERVAL_SECONDS,
        SUPERVISE_RETRY_SECONDS,
    )
    from .could_not_dispatch.encoder import Caption, EncodeOptions
    from .could_not_dispatch.server import slate_url
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from could_not_dispatch import media as media_module
    from could_not_dispatch import process, sources, targeting
    from could_not_dispatch import state as state_module
    from could_not_dispatch.constants import (
        API_KEY_ENV,
        DEFAULT_API_URL,
        DEFAULT_PORT,
        HEALTH_PATH,
        IN_USE_FILE_NAME,
        IN_USE_FONT_SUFFIXES,
        IN_USE_TOP_PERCENT,
        IN_USE_TOP_RANGE,
        LISTEN_HOST,
        PLUGIN_DESCRIPTION,
        PLUGIN_NAME,
        PLUGIN_SLUG,
        PLUGIN_VERSION,
        SOURCE_CHECK_ACTION,
        STARTUP_PROBE_SECONDS,
        STREAM_NAME,
        STREAM_PATH,
        SUPERVISE_INTERVAL_SECONDS,
        SUPERVISE_RETRY_SECONDS,
    )
    from could_not_dispatch.encoder import Caption, EncodeOptions
    from could_not_dispatch.server import slate_url

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = BASE_DIR.parent / "_data" / PLUGIN_SLUG
LEGACY_RUNTIME_DIR = BASE_DIR / ".runtime"
STATE_FILE = "state.json"
LOG_FILE = "fallback.log"
MEDIA_CACHE_FOLDER = "media"

DETACHING_REASONS = frozenset({"disable", "delete"})

_warning_lock = threading.Lock()
_last_warning = ""


def _warn_once(message: str) -> None:
    global _last_warning
    with _warning_lock:
        if message == _last_warning:
            return
        _last_warning = message
    logger.warning("%s", message)


def _forget_warning() -> None:
    global _last_warning
    with _warning_lock:
        _last_warning = ""


def _read_manifest() -> dict[str, Any]:
    try:
        with (BASE_DIR / "plugin.json").open(encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


_MANIFEST = _read_manifest()


def _close_database_connection() -> None:
    try:
        from django.db import connection
    except ImportError:
        return
    connection.close()


def _as_int(value: object, fallback: int) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return fallback


def _as_percent(value: object, fallback: float) -> float:
    try:
        percent = float(str(value))
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(percent):
        return fallback
    lowest, highest = IN_USE_TOP_RANGE
    return max(lowest, min(percent, highest))


def _api_key(settings: dict) -> str:
    return str(settings.get("api_key") or "").strip()


def _api_url(values: dict) -> str:
    return str(values.get("api_url") or "").strip() or DEFAULT_API_URL


class Plugin:
    name = _MANIFEST.get("name", PLUGIN_NAME)
    version = _MANIFEST.get("version", PLUGIN_VERSION)
    description = _MANIFEST.get("description", PLUGIN_DESCRIPTION)
    author = _MANIFEST.get("author", "")
    help_url = _MANIFEST.get("help_url", "")
    fields = _MANIFEST.get("fields", [])
    actions = _MANIFEST.get("actions", [])

    def __init__(self) -> None:
        self._key = BASE_DIR.name.replace(" ", "_").lower()
        self._runtime = RUNTIME_DIR

    @property
    def _state_path(self) -> Path:
        return self._runtime / STATE_FILE

    @property
    def _log_path(self) -> Path:
        return self._runtime / LOG_FILE

    @property
    def _media_cache(self) -> Path:
        return self._runtime / MEDIA_CACHE_FOLDER

    def _locate(self, context: dict) -> None:
        given = str(context.get("data_dir") or "").strip()
        self._runtime = Path(given) if given else RUNTIME_DIR
        state_module.migrate([RUNTIME_DIR, LEGACY_RUNTIME_DIR], self._runtime)

    def run(self, action: str, params: dict, context: dict) -> dict:
        handlers = {
            "apply": self._apply,
            "status": self._status,
            "remove": self._remove,
            "reapply": self._reapply,
            SOURCE_CHECK_ACTION: self._check_sources,
        }
        handler = handlers.get((action or "").strip().lower())
        if handler is None:
            return {"status": "error", "message": f"Unknown action '{action}'."}
        self._locate(dict(context or {}))
        try:
            return handler({**(context or {}), "params": dict(params or {})})
        except media_module.MediaError as exc:
            return {"status": "error", "message": str(exc)}
        except Exception as exc:
            logger.exception("Could Not Dispatch action '%s' failed", action)
            return {"status": "error", "message": f"{type(exc).__name__}: {exc}"}

    def stop(self, context: dict | None = None) -> dict:
        context = dict(context or {})
        self._locate(context)
        settings = dict(context.get("settings") or {})
        reason = str(context.get("reason") or "")

        stopped = self._stop_fallback(settings)

        detached = 0
        if reason in DETACHING_REASONS:
            detached = targeting.detach(STREAM_NAME)
            targeting.delete_streams(STREAM_NAME)
            self._remember({}, clear=["pid", "token", "signature", "stream_id", "applied"])
        else:
            self._remember({}, clear=["pid", "token"])

        return {
            "status": "ok",
            "message": self._stop_message(reason, stopped, detached),
        }

    def _stop_message(self, reason: str, stopped: bool, detached: int) -> str:
        if reason in DETACHING_REASONS:
            return f"Fallback stopped and detached from {detached} channel(s)."
        return "Fallback stopped." if stopped else "Fallback was not running."

    def _apply(self, context: dict) -> dict:
        settings = dict(context.get("settings") or {})
        port = _as_int(settings.get("port"), DEFAULT_PORT)

        resolved = media_module.resolve(settings.get("media_source", ""), self._media_cache)
        media = media_module.inspect(resolved.path)
        full = self._optional_media(settings, "media_source_full")
        empty = self._optional_media(settings, "media_source_empty")
        caption = self._caption(settings)
        options = self._encode_options(settings, media)

        api_key = _api_key(settings)
        api_url = _api_url(settings)
        signature = self._signature(
            media, options, port, bool(api_key), full, caption, empty, api_url
        )

        started = self._ensure_process(
            signature, media, options, port, api_key, full, caption, empty, api_url
        )

        channel_ids = targeting.target_channel_ids(
            settings.get("exclude_groups"), settings.get("exclude_channels")
        )
        attachment = targeting.attach(STREAM_NAME, self._stream_url(port), channel_ids)

        self._remember({"signature": signature, "applied": True}, clear=["stream_id"])

        return {
            "status": "ok",
            "message": self._apply_message(
                resolved,
                media,
                options,
                started,
                attachment,
                len(channel_ids),
                full,
                api_key,
                caption,
                empty,
            ),
        }

    def _apply_message(
        self,
        resolved: media_module.Resolved,
        media: media_module.Media,
        options: EncodeOptions,
        started: bool,
        attachment: targeting.Attachment,
        covered: int,
        full: media_module.Media | None = None,
        api_key: str = "",
        caption: Caption | None = None,
        empty: media_module.Media | None = None,
    ) -> str:
        parts = [
            f"Fallback {'started' if started else 'already running'} from the "
            f"{media.kind} at {options.width}x{options.height}."
        ]
        if resolved.from_cache:
            parts.append("The download failed, so the cached copy is in use.")
        if full is not None:
            parts.append(
                f"A channel that reaches it with the provider full gets the {full.kind} "
                f"set for that{', with the channels in use written on it' if caption else ''}."
                if api_key
                else "The card for a full provider needs the API key, so it is not in use."
            )
        elif caption is not None:
            parts.append("The channels in use need a card for a full provider, so none is shown.")
        if empty is not None:
            parts.append(
                f"A channel with no stream of its own gets the {empty.kind} set for that."
                if api_key
                else "The card for a channel with no stream of its own needs the API key, "
                "so it is not in use."
            )
        parts.append(self._coverage_message(attachment, covered))
        return " ".join(parts)

    def _coverage_message(self, attachment: targeting.Attachment, covered: int) -> str:
        parts = [
            f"Attached to {attachment.attached} new channel(s); "
            f"{covered} channel(s) covered in total."
        ]
        if attachment.separated:
            parts.append(
                f"Gave {attachment.separated} channel(s) a fallback stream of their own."
            )
        if attachment.created:
            parts.append(f"Created {attachment.created} '{STREAM_NAME}' stream(s).")
        if attachment.detached:
            parts.append(f"Removed it from {attachment.detached} excluded channel(s).")
        if attachment.moved:
            parts.append(
                f"Moved it back to the end of {attachment.moved} channel(s) "
                "with streams added after it."
            )
        return " ".join(parts)

    def _reapply(self, context: dict) -> dict:
        settings = dict(context.get("settings") or {})
        if not self._applied(self._state()):
            return {"status": "ok", "message": "Nothing to do: the fallback is not applied."}
        started_by_an_event = bool(dict(context.get("params") or {}).get("event"))
        if started_by_an_event and not settings.get("auto_reapply", True):
            return {"status": "ok", "message": "Covering new channels is switched off."}

        port = _as_int(settings.get("port"), DEFAULT_PORT)
        channel_ids = targeting.target_channel_ids(
            settings.get("exclude_groups"), settings.get("exclude_channels")
        )
        attachment = targeting.attach(STREAM_NAME, self._stream_url(port), channel_ids)
        return {"status": "ok", "message": self._coverage_message(attachment, len(channel_ids))}

    def on_leader_acquired(self, context: dict) -> None:
        context = dict(context or {})
        self._locate(context)
        snapshot = dict(context.get("settings") or {})
        reader = context.get("get_settings")

        def read_settings() -> dict:
            return dict(reader() or {}) if callable(reader) else snapshot

        supervise = partial(self._supervise, read_settings=read_settings)
        context["start_service"](supervise, name="fallback")

    def _supervise(self, stop_event: threading.Event, read_settings: Callable[[], dict]) -> None:
        reported = ""
        while not stop_event.is_set():
            problem = self._supervise_once(stop_event, read_settings)
            if problem:
                _warn_once(f"Could Not Dispatch could not keep the fallback running: {problem}")
            elif reported:
                _forget_warning()
            reported = problem
            stop_event.wait(SUPERVISE_RETRY_SECONDS if problem else SUPERVISE_INTERVAL_SECONDS)
        process.reap_spawned()

    def _supervise_once(
        self, stop_event: threading.Event, read_settings: Callable[[], dict]
    ) -> str:
        try:
            process.reap_spawned()
            return self._keep_running(stop_event, read_settings)
        except Exception as exc:
            logger.exception("Could Not Dispatch could not keep the fallback running")
            return f"{type(exc).__name__}: {exc}"
        finally:
            _close_database_connection()

    def _keep_running(self, stop_event: threading.Event, read_settings: Callable[[], dict]) -> str:
        if self._superseded():
            return ""
        state = self._state()
        if self._current(state) or not self._applied(state):
            return ""
        values = self._applied_values_of(state)
        if values is None:
            return "the last Apply left nothing to start it from. Press Apply."
        api_key = _api_key(read_settings())
        if stop_event.is_set():
            return ""
        latest = self._state()
        if self._current(latest):
            return ""
        if process.is_running(latest.get("pid"), latest.get("token")):
            logger.info(
                "Could Not Dispatch replaces the fallback started by %s",
                state_module.started_version(latest) or "an older version",
            )
            process.terminate(latest.get("pid"), latest.get("token"))
        self._spawn(values, api_key)
        return ""

    def _superseded(self) -> bool:
        return state_module.is_older(PLUGIN_VERSION, _read_manifest().get("version"))

    def _applied_values_of(self, state: dict) -> dict | None:
        try:
            values = json.loads(str(state.get("signature") or ""))
        except ValueError:
            return None
        if not isinstance(values, dict) or not values.get("media") or not values.get("kind"):
            return None
        return values

    def _applied(self, state: dict) -> bool:
        return bool(state.get("applied")) or targeting.attached_count(STREAM_NAME) > 0

    def _check_sources(self, context: dict) -> dict:
        requested = (context.get("params") or {}).get("streams")
        ids = [_as_int(value, 0) for value in requested] if isinstance(requested, list) else []
        verdict = sources.check([stream for stream in ids if stream > 0])
        return {"status": "ok", "stream_id": verdict.stream_id, "full": verdict.full}

    def _status(self, context: dict) -> dict:
        settings = dict(context.get("settings") or {})
        state = self._state()
        port = _as_int(settings.get("port"), DEFAULT_PORT)
        tracked = process.is_running(state.get("pid"), state.get("token"))
        answering = self._probe(port)
        strays = [] if tracked else process.find_servers(port)
        covered = targeting.attached_count(STREAM_NAME)

        if tracked and answering:
            headline = "Fallback is running."
        elif answering:
            headline = "Fallback answers on its port but is not the one this plugin started."
        elif strays:
            headline = (
                "A stale fallback holds the port without answering. "
                "Press Apply to reclaim it."
            )
        else:
            headline = "Fallback is not running."

        return {
            "status": "ok" if tracked and answering else "error",
            "message": f"{headline} {covered} channel(s) carry it.",
            "url": self._stream_url(port),
            "running": tracked and answering,
            "channels": covered,
        }

    def _remove(self, context: dict) -> dict:
        settings = dict(context.get("settings") or {})
        self._stop_fallback(settings)

        detached = targeting.detach(STREAM_NAME)
        targeting.delete_streams(STREAM_NAME)

        state_module.save(self._state_path, {})
        return {
            "status": "ok",
            "message": f"Fallback removed from {detached} channel(s) and stopped.",
        }

    def _ensure_process(
        self,
        signature: str,
        media: media_module.Media,
        options: EncodeOptions,
        port: int,
        api_key: str,
        full: media_module.Media | None = None,
        caption: Caption | None = None,
        empty: media_module.Media | None = None,
        api_url: str = DEFAULT_API_URL,
    ) -> bool:
        state = self._state()
        pid = state.get("pid")
        token = state.get("token")
        if process.is_running(pid, token):
            if state.get("signature") == signature and not self._older(state):
                return False
            process.terminate(pid, token)
        self._start_process(media, options, port, api_key, full, caption, empty, api_url)
        return True

    def _older(self, state: dict) -> bool:
        return state_module.is_older(state_module.started_version(state), PLUGIN_VERSION)

    def _current(self, state: dict) -> bool:
        return process.is_running(state.get("pid"), state.get("token")) and not self._older(state)

    def _stop_fallback(self, settings: dict) -> bool:
        state = self._state()
        stopped = process.terminate(state.get("pid"), state.get("token"))
        strays = process.terminate_strays(_as_int(settings.get("port"), DEFAULT_PORT))
        if strays:
            logger.info("Could Not Dispatch stopped %s stray fallback process(es)", strays)
        return stopped or bool(strays)

    def _start_process(
        self,
        media: media_module.Media,
        options: EncodeOptions,
        port: int,
        api_key: str,
        full: media_module.Media | None = None,
        caption: Caption | None = None,
        empty: media_module.Media | None = None,
        api_url: str = DEFAULT_API_URL,
    ) -> None:
        values = self._applied_values(
            media, options, port, bool(api_key), full, caption, empty, api_url
        )
        self._spawn(values, api_key)

    def _spawn(self, values: dict, api_key: str) -> None:
        port = _as_int(values.get("port"), DEFAULT_PORT)
        if not process.port_is_free(LISTEN_HOST, port):
            reclaimed = process.terminate_strays(port)
            if reclaimed:
                logger.info(
                    "Could Not Dispatch reclaimed port %s from %s stray process(es)",
                    port,
                    reclaimed,
                )
            if not process.port_is_free(LISTEN_HOST, port):
                raise RuntimeError(
                    f"Port {port} on {LISTEN_HOST} is held by something else; "
                    f"pick another one."
                )

        token = uuid.uuid4().hex
        pid = process.spawn(
            BASE_DIR,
            self._server_arguments(values, port),
            token,
            self._log_path,
            extra_env={API_KEY_ENV: api_key} if api_key else None,
        )
        self._remember(
            {
                "pid": pid,
                "token": token,
                "started_at": time.time(),
                "version": PLUGIN_VERSION,
                "version_token": token,
            }
        )

        if not self._wait_for_port(port):
            process.terminate(pid)
            process.terminate_strays(port)
            self._remember({}, clear=["pid", "token"])
            raise RuntimeError(
                f"The fallback did not answer on port {port}. See {self._log_path} for details."
            )

    def _wait_for_port(self, port: int) -> bool:
        deadline = time.monotonic() + STARTUP_PROBE_SECONDS
        while time.monotonic() < deadline:
            if self._probe(port):
                return True
            time.sleep(0.25)
        return False

    def _probe(self, port: int, timeout: float = 2.0) -> bool:
        url = f"http://{LISTEN_HOST}:{port}{HEALTH_PATH}"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return response.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def _server_arguments(self, values: dict, port: int) -> list[str]:
        arguments = [
            "--media",
            str(values["media"]),
            "--kind",
            str(values["kind"]),
            "--host",
            LISTEN_HOST,
            "--port",
            str(port),
            "--path",
            STREAM_PATH,
            "--width",
            str(values["width"]),
            "--height",
            str(values["height"]),
            "--fps",
            str(values["fps"]),
            "--video-kbps",
            str(values["video_kbps"]),
            "--plugin-key",
            self._key,
            "--api-url",
            _api_url(values),
        ]
        if values.get("has_audio"):
            arguments.append("--has-audio")
        if values.get("full_media"):
            arguments += [
                "--full-media",
                str(values["full_media"]),
                "--full-kind",
                str(values["full_kind"]),
            ]
            if values.get("full_has_audio"):
                arguments.append("--full-has-audio")
            if values.get("in_use"):
                arguments += ["--in-use-file", str(self._runtime / IN_USE_FILE_NAME)]
                if values.get("in_use_font"):
                    arguments += ["--in-use-font", str(values["in_use_font"])]
                arguments += ["--in-use-top", str(values["in_use_top"])]
        if values.get("empty_media"):
            arguments += [
                "--empty-media",
                str(values["empty_media"]),
                "--empty-kind",
                str(values["empty_kind"]),
            ]
            if values.get("empty_has_audio"):
                arguments.append("--empty-has-audio")
        return arguments

    def _encode_options(
        self, settings: dict, media: media_module.Media | None = None
    ) -> EncodeOptions:
        return EncodeOptions.normalized(
            settings.get("width"),
            settings.get("height"),
            settings.get("fps"),
            settings.get("video_kbps"),
            source_width=media.width if media else 0,
            source_height=media.height if media else 0,
        )

    def _signature(
        self,
        media: media_module.Media,
        options: EncodeOptions,
        port: int,
        recovery: bool,
        full: media_module.Media | None = None,
        caption: Caption | None = None,
        empty: media_module.Media | None = None,
        api_url: str = DEFAULT_API_URL,
    ) -> str:
        return json.dumps(
            self._applied_values(media, options, port, recovery, full, caption, empty, api_url),
            sort_keys=True,
        )

    def _applied_values(
        self,
        media: media_module.Media,
        options: EncodeOptions,
        port: int,
        recovery: bool,
        full: media_module.Media | None = None,
        caption: Caption | None = None,
        empty: media_module.Media | None = None,
        api_url: str = DEFAULT_API_URL,
    ) -> dict:
        return {
            "full_media": str(full.path) if full else "",
            "full_kind": full.kind if full else "",
            "full_has_audio": full.has_audio if full else False,
            "empty_media": str(empty.path) if empty else "",
            "empty_kind": empty.kind if empty else "",
            "empty_has_audio": empty.has_audio if empty else False,
            "in_use": caption is not None,
            "in_use_font": str(caption.font) if caption and caption.font else "",
            "in_use_top": caption.top_percent if caption else None,
            "media": str(media.path),
            "kind": media.kind,
            "has_audio": media.has_audio,
            "port": port,
            "api_url": api_url,
            "width": options.width,
            "height": options.height,
            "fps": options.fps,
            "video_kbps": options.video_kbps,
            "recovery": recovery,
        }

    def _optional_media(self, settings: dict, key: str) -> media_module.Media | None:
        source = str(settings.get(key) or "").strip()
        if not source:
            return None
        resolved = media_module.resolve(source, self._media_cache)
        return media_module.inspect(resolved.path)

    def _caption(self, settings: dict) -> Caption | None:
        if not settings.get("show_in_use", False):
            return None
        source = str(settings.get("in_use_font") or "").strip()
        font = None
        if source:
            font = media_module.validate_local_path(source)
            if font.suffix.lower() not in IN_USE_FONT_SUFFIXES:
                raise media_module.MediaError(f"'{source}' is not a .ttf, .otf or .ttc font.")
        return Caption(
            text_file=self._runtime / IN_USE_FILE_NAME,
            font=font,
            top_percent=_as_percent(settings.get("in_use_top"), IN_USE_TOP_PERCENT),
        )

    def _stream_url(self, port: int) -> str:
        return slate_url(LISTEN_HOST, port, STREAM_PATH)

    def _state(self) -> dict:
        return state_module.load(self._state_path)

    def _remember(self, updates: dict, clear: list[str] | None = None) -> dict:
        return state_module.remember(self._state_path, updates, clear or [])
