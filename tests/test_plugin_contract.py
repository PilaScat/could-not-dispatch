from __future__ import annotations

import importlib.util
import json
import logging
import sys
import threading
import types
from pathlib import Path

import pytest

from could_not_dispatch.server import parse_args

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "_dispatcharr_plugin_could_not_dispatch"

ALLOWED_FIELD_TYPES = {"boolean", "number", "string", "text", "select", "info", "section"}
PLUGIN_HOOK_EVENTS = {
    "channel_start",
    "channel_stop",
    "channel_reconnect",
    "channel_error",
    "channel_buffering",
    "channel_failover",
    "stream_switch",
    "recording_start",
    "recording_end",
    "epg_refresh",
    "epg_error",
    "m3u_refresh",
    "m3u_error",
    "client_connect",
    "client_disconnect",
    "login_failed",
    "epg_blocked",
    "m3u_blocked",
    "vod_start",
    "vod_stop",
}


@pytest.fixture(scope="module")
def manifest() -> dict:
    with (ROOT / "plugin.json").open(encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def loaded_module():
    namespace = types.ModuleType(PACKAGE_NAME)
    namespace.__path__ = [str(ROOT)]  # type: ignore[attr-defined]
    namespace.__package__ = PACKAGE_NAME
    sys.modules[PACKAGE_NAME] = namespace

    module_name = f"{PACKAGE_NAME}.plugin"
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "plugin.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    REAL_PATHS.update(runtime=module.RUNTIME_DIR, legacy=module.LEGACY_RUNTIME_DIR)
    yield module

    for name in list(sys.modules):
        if name == PACKAGE_NAME or name.startswith(f"{PACKAGE_NAME}."):
            del sys.modules[name]


REAL_PATHS: dict[str, Path] = {}


@pytest.fixture(autouse=True)
def runtime_paths(request, tmp_path, monkeypatch):
    if "loaded_module" not in request.fixturenames:
        return None
    module = request.getfixturevalue("loaded_module")
    runtime = tmp_path / "_data" / "could-not-dispatch"
    monkeypatch.setattr(module, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(module, "LEGACY_RUNTIME_DIR", tmp_path / "could_not_dispatch" / ".runtime")
    return runtime


@pytest.fixture
def isolated_runtime(loaded_module, runtime_paths, monkeypatch):
    runtime = runtime_paths
    monkeypatch.setattr(loaded_module.targeting, "attached_count", lambda *_a: 0)
    monkeypatch.setattr(loaded_module.process, "terminate_strays", lambda *_a, **_k: [])
    if hasattr(loaded_module.process, "find_servers"):
        monkeypatch.setattr(loaded_module.process, "find_servers", lambda *_a, **_k: [])
    return runtime


def test_the_loader_import_path_finds_a_plugin_class(loaded_module):
    assert hasattr(loaded_module, "Plugin")


def test_importing_the_plugin_does_not_need_django(loaded_module):
    assert "django" not in sys.modules
    assert not any(name.startswith("apps.") for name in sys.modules)


def test_the_instance_reports_the_manifest_metadata(loaded_module, manifest):
    plugin = loaded_module.Plugin()
    assert plugin.name == manifest["name"]
    assert plugin.version == manifest["version"]
    assert plugin.description == manifest["description"]
    assert plugin.author == manifest["author"]
    assert plugin.fields == manifest["fields"]
    assert plugin.actions == manifest["actions"]


def test_every_manifest_action_has_a_handler(loaded_module, manifest, isolated_runtime):
    plugin = loaded_module.Plugin()
    for action in manifest["actions"]:
        result = plugin.run(action["id"], {}, {"settings": {}})
        assert not str(result.get("message", "")).startswith("Unknown action")


def test_an_unknown_action_is_refused_without_touching_the_database(
    loaded_module, isolated_runtime
):
    result = loaded_module.Plugin().run("nope", {}, {"settings": {}})
    assert result["status"] == "error"
    assert "Unknown action" in result["message"]


def test_manifest_fields_use_only_types_dispatcharr_can_render(manifest):
    for field in manifest["fields"]:
        assert field["type"] in ALLOWED_FIELD_TYPES, field["id"]


def test_manifest_field_ids_are_unique(manifest):
    ids = [field["id"] for field in manifest["fields"]]
    assert len(ids) == len(set(ids))


def test_the_action_buttons_look_like_one_set(manifest):
    actions = manifest["actions"]
    variants = [action.get("button_variant") for action in actions]
    assert variants.count("filled") == 1
    assert set(variants) <= {"filled", "default"}
    assert all(action.get("button_label") for action in actions)
    assert max(len(a["button_label"]) for a in actions) <= 8


def test_the_destructive_action_is_last_coloured_and_confirmed(manifest):
    last = manifest["actions"][-1]
    assert last["id"] == "remove"
    assert last["button_color"] == "red"
    assert last["confirm"]["required"] is True
    assert [a for a in manifest["actions"] if a.get("button_color")] == [last]


def test_action_labels_and_descriptions_stay_short_and_parallel(manifest):
    for action in manifest["actions"]:
        assert len(action["label"].split()) <= 3, action["id"]
        description = action["description"]
        assert description.endswith("."), action["id"]
        assert description.count(".") == 1, action["id"]
        assert len(description.split()) <= 13, action["id"]


def test_an_action_does_not_repeat_what_its_event_chip_already_says(manifest):
    for action in manifest["actions"]:
        if action.get("events"):
            assert "runs by itself" not in action["description"].lower(), action["id"]


def test_manifest_binds_only_events_that_reach_plugin_hooks(manifest):
    for action in manifest["actions"]:
        for event in action.get("events", []):
            assert event in PLUGIN_HOOK_EVENTS, event


def test_manifest_carries_what_the_registry_requires(manifest):
    for key in ("name", "version", "description", "author", "license"):
        assert manifest.get(key), key
    assert manifest["license"] == "MIT"
    assert manifest["source_type"] == "external"
    assert "{version}" in manifest["source_url"]


def test_manifest_version_matches_the_package_constant(manifest):
    from could_not_dispatch.constants import PLUGIN_VERSION

    assert manifest["version"] == PLUGIN_VERSION


def test_runtime_state_is_not_kept_in_the_plugin_settings():
    source = (ROOT / "plugin.py").read_text(encoding="utf-8")
    assert "runtime_" not in source
    assert "PluginConfig" not in source
    assert "STATE_FILE" in source


def test_the_state_lives_in_a_data_folder_beside_the_plugin_folder(loaded_module):
    assert REAL_PATHS["runtime"] == ROOT.parent / "_data" / "could-not-dispatch"
    assert REAL_PATHS["legacy"] == ROOT / ".runtime"


def test_the_data_folder_given_by_dispatcharr_holds_the_state(
    loaded_module, isolated_runtime, tmp_path
):
    given = tmp_path / "given"
    loaded_module.Plugin().stop({"settings": {}, "reason": "reload", "data_dir": str(given)})
    assert (given / "state.json").is_file()
    assert not isolated_runtime.exists()


def test_a_runtime_folder_left_inside_the_plugin_folder_moves_to_the_data_folder(
    loaded_module, isolated_runtime
):
    legacy = loaded_module.LEGACY_RUNTIME_DIR
    loaded_module.state_module.save(legacy / "state.json", {"applied": True, "signature": "s"})
    (legacy / "media").mkdir()
    (legacy / "media" / "card.png").write_bytes(b"png")
    loaded_module.Plugin().stop({"settings": {}, "reason": "reload"})
    assert loaded_module.state_module.load(isolated_runtime / "state.json") == {
        "applied": True,
        "signature": "s",
    }
    assert (isolated_runtime / "media" / "card.png").read_bytes() == b"png"
    assert not legacy.exists()


@pytest.mark.parametrize("reason", ["reload", "disable", "delete"])
def test_stopping_never_removes_the_data_folder(
    loaded_module, isolated_runtime, monkeypatch, reason
):
    monkeypatch.setattr(loaded_module.targeting, "detach", lambda _name: 0)
    monkeypatch.setattr(loaded_module.targeting, "delete_streams", lambda _name: 0)
    loaded_module.state_module.save(isolated_runtime / "state.json", {"applied": True})
    (isolated_runtime / "fallback.log").write_text("log", encoding="utf-8")
    loaded_module.Plugin().stop({"settings": {}, "reason": reason})
    assert (isolated_runtime / "fallback.log").read_text(encoding="utf-8") == "log"
    assert (isolated_runtime / "state.json").is_file()


@pytest.fixture
def covering(loaded_module, isolated_runtime, monkeypatch):
    covered: list[list[int]] = []

    def attach(name, url, channel_ids):
        covered.append(list(channel_ids))
        return loaded_module.targeting.Attachment(attached=len(channel_ids), separated=0, created=0)

    monkeypatch.setattr(loaded_module.Plugin, "_state", lambda self: {"applied": True})
    monkeypatch.setattr(loaded_module.targeting, "target_channel_ids", lambda *_: [7, 8])
    monkeypatch.setattr(loaded_module.targeting, "attach", attach)
    return covered


def test_cover_pressed_by_hand_covers_even_with_automatic_cover_off(loaded_module, covering):
    settings = {"auto_reapply": False}
    result = loaded_module.Plugin().run("reapply", {}, {"settings": settings})
    assert result["status"] == "ok"
    assert covering == [[7, 8]]


def test_an_m3u_refresh_covers_nothing_with_automatic_cover_off(loaded_module, covering):
    params = {"event": "m3u_refresh", "payload": {}}
    result = loaded_module.Plugin().run("reapply", params, {"settings": {"auto_reapply": False}})
    assert result["message"] == "Covering new channels is switched off."
    assert covering == []


def test_an_m3u_refresh_covers_new_channels_by_default(loaded_module, covering):
    params = {"event": "m3u_refresh", "payload": {}}
    loaded_module.Plugin().run("reapply", params, {"settings": {}})
    assert covering == [[7, 8]]


M3U_REFRESH = {"event": "m3u_refresh", "payload": {}}


def _card(loaded_module):
    return loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)


def _signature(loaded_module, full=None, caption=None) -> str:
    options = loaded_module.EncodeOptions.normalized()
    return loaded_module.Plugin()._signature(
        _card(loaded_module), options, 9721, True, full, caption
    )


def _supervise(plugin, settings: dict, stopped: bool = False) -> str:
    event = threading.Event()
    if stopped:
        event.set()
    return plugin._keep_running(event, lambda: settings)


@pytest.fixture
def restarting(loaded_module, isolated_runtime, monkeypatch):
    started: list[dict] = []

    def unreadable(*_args):
        raise AssertionError("the supervisor read the card")

    monkeypatch.setattr(loaded_module.process, "is_running", lambda *_a: False)
    monkeypatch.setattr(loaded_module.media_module, "resolve", unreadable)
    monkeypatch.setattr(loaded_module.media_module, "inspect", unreadable)
    monkeypatch.setattr(
        loaded_module.Plugin, "_spawn", lambda self, values, api_key: started.append(values)
    )
    return started


def _remember(loaded_module, isolated_runtime, values: dict) -> None:
    loaded_module.state_module.save(isolated_runtime / "state.json", values)


@pytest.mark.parametrize(("carried", "starts"), [(148, 1), (0, 0)])
def test_the_supervisor_reads_from_the_channels_whether_the_fallback_is_applied(
    loaded_module, isolated_runtime, restarting, monkeypatch, carried, starts
):
    monkeypatch.setattr(loaded_module.targeting, "attached_count", lambda _name: carried)
    _remember(loaded_module, isolated_runtime, {"signature": _signature(loaded_module)})
    assert _supervise(loaded_module.Plugin(), {}) == ""
    assert len(restarting) == starts


def test_the_supervisor_restarts_from_the_last_apply_without_reading_the_card(
    loaded_module, isolated_runtime, restarting
):
    signature = _signature(loaded_module)
    _remember(loaded_module, isolated_runtime, {"applied": True, "signature": signature})
    _supervise(loaded_module.Plugin(), {"api_key": "k"})
    assert restarting == [json.loads(signature)]


def test_the_supervisor_starts_the_server_with_the_arguments_of_the_apply(
    loaded_module, isolated_runtime, monkeypatch
):
    plugin = loaded_module.Plugin()
    caption = plugin._caption({"show_in_use": True, "in_use_top": 40})
    full = loaded_module.media_module.Media(Path("/data/full.mp4"), "video", has_audio=True)
    applied = _started_arguments(loaded_module, monkeypatch, full, caption)
    values = json.loads(_signature(loaded_module, full, caption))
    assert plugin._server_arguments(values, 9721) == applied


def test_without_an_applied_card_the_supervisor_asks_for_an_apply(
    loaded_module, isolated_runtime, restarting
):
    _remember(loaded_module, isolated_runtime, {"applied": True})
    assert "Press Apply" in _supervise(loaded_module.Plugin(), {})
    assert restarting == []


def test_the_supervisor_does_not_bring_back_a_removed_fallback(
    loaded_module, isolated_runtime, restarting, monkeypatch
):
    monkeypatch.setattr(loaded_module.targeting, "detach", lambda _name: 0)
    monkeypatch.setattr(loaded_module.targeting, "delete_streams", lambda _name: 0)
    _remember(
        loaded_module, isolated_runtime, {"applied": True, "signature": _signature(loaded_module)}
    )
    plugin = loaded_module.Plugin()
    plugin.run("remove", {}, {"settings": {}})
    _supervise(plugin, {})
    assert restarting == []


def test_the_supervisor_starts_nothing_once_it_is_told_to_stop(
    loaded_module, isolated_runtime, restarting
):
    _remember(
        loaded_module, isolated_runtime, {"applied": True, "signature": _signature(loaded_module)}
    )
    _supervise(loaded_module.Plugin(), {}, stopped=True)
    assert restarting == []


def test_the_supervisor_of_an_older_version_leaves_the_start_to_the_newer_one(
    loaded_module, isolated_runtime, restarting, monkeypatch
):
    _remember(
        loaded_module, isolated_runtime, {"applied": True, "signature": _signature(loaded_module)}
    )
    monkeypatch.setattr(loaded_module, "_read_manifest", lambda: {"version": "99.0.0"})
    _supervise(loaded_module.Plugin(), {})
    assert restarting == []


def test_a_running_fallback_is_checked_without_the_database(
    loaded_module, isolated_runtime, monkeypatch
):
    def refuse(_name):
        raise AssertionError("the database was asked")

    monkeypatch.setattr(loaded_module.process, "is_running", lambda *_a: True)
    monkeypatch.setattr(loaded_module.targeting, "attached_count", refuse)
    _remember(
        loaded_module,
        isolated_runtime,
        {"pid": 7, "token": "t", "version": loaded_module.PLUGIN_VERSION, "version_token": "t"},
    )
    assert _supervise(loaded_module.Plugin(), {}) == ""


class _Rounds:
    def __init__(self, count: int) -> None:
        self.count = count
        self.waits: list[float] = []

    def is_set(self) -> bool:
        return len(self.waits) >= self.count

    def wait(self, seconds: float) -> bool:
        self.waits.append(seconds)
        return self.is_set()


def _warnings(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def _supervised(loaded_module, monkeypatch, outcomes: list[str]) -> _Rounds:
    steps = iter(outcomes)
    monkeypatch.setattr(loaded_module, "_last_warning", "")
    monkeypatch.setattr(
        loaded_module.Plugin, "_supervise_once", lambda self, *_a: next(steps)
    )
    rounds = _Rounds(len(outcomes))
    loaded_module.Plugin()._supervise(rounds, lambda: {})
    return rounds


def test_a_fallback_that_cannot_start_is_logged_once_per_reason(
    loaded_module, isolated_runtime, monkeypatch, caplog
):
    with caplog.at_level(logging.WARNING):
        rounds = _supervised(loaded_module, monkeypatch, ["gone", "gone", "unreadable"])
    assert _warnings(caplog) == [
        "Could Not Dispatch could not keep the fallback running: gone",
        "Could Not Dispatch could not keep the fallback running: unreadable",
    ]
    assert rounds.waits == [loaded_module.SUPERVISE_RETRY_SECONDS] * 3


def test_after_a_start_the_same_reason_is_logged_again(
    loaded_module, isolated_runtime, monkeypatch, caplog
):
    with caplog.at_level(logging.WARNING):
        rounds = _supervised(loaded_module, monkeypatch, ["gone", "", "gone"])
    assert len(_warnings(caplog)) == 2
    assert rounds.waits[1] == loaded_module.SUPERVISE_INTERVAL_SECONDS


def test_an_error_in_a_round_is_reported_and_the_supervisor_goes_on(
    loaded_module, isolated_runtime, monkeypatch
):
    def fail(self, *_args):
        raise RuntimeError("The fallback did not answer on port 9721.")

    monkeypatch.setattr(loaded_module.Plugin, "_keep_running", fail)
    problem = loaded_module.Plugin()._supervise_once(threading.Event(), lambda: {})
    assert problem == "RuntimeError: The fallback did not answer on port 9721."


def test_leadership_starts_one_supervisor_that_reads_the_current_settings(
    loaded_module, isolated_runtime, restarting
):
    _remember(
        loaded_module, isolated_runtime, {"applied": True, "signature": _signature(loaded_module)}
    )
    services: list[tuple] = []
    context = {
        "settings": {},
        "get_settings": lambda: {"api_key": "fresh"},
        "start_service": lambda target, name=None: services.append((target, name)),
    }
    loaded_module.Plugin().on_leader_acquired(context)
    assert [name for _target, name in services] == ["fallback"]
    rounds = _Rounds(1)
    services[0][0](rounds)
    assert len(restarting) == 1


def test_starting_the_fallback_records_the_version_that_started_it(
    loaded_module, isolated_runtime, monkeypatch
):
    _started_arguments(loaded_module, monkeypatch, None)
    state = loaded_module.state_module.load(isolated_runtime / "state.json")
    assert state["version"] == loaded_module.PLUGIN_VERSION
    assert state["version_token"] == state["token"]


@pytest.fixture
def replacing(loaded_module, restarting, isolated_runtime, monkeypatch):
    stopped: list[tuple] = []
    monkeypatch.setattr(loaded_module.process, "is_running", lambda *_a: True)
    monkeypatch.setattr(
        loaded_module.process, "terminate", lambda *args, **_k: stopped.append(args) or True
    )
    monkeypatch.setattr(loaded_module.targeting, "attached_count", lambda _name: 148)

    def remember(values: dict) -> None:
        loaded_module.state_module.save(isolated_runtime / "state.json", values)

    return remember, stopped


@pytest.mark.parametrize(
    ("recorded", "replaced"),
    [
        ({}, True),
        ({"version": "0.1.0", "version_token": "t"}, True),
        ({"version": "current", "version_token": "another"}, True),
        ({"version": "current", "version_token": "t"}, False),
        ({"version": "99.0.0", "version_token": "t"}, False),
    ],
)
def test_the_supervisor_replaces_a_fallback_started_by_an_older_version(
    loaded_module, replacing, restarting, recorded, replaced
):
    remember, stopped = replacing
    if recorded.get("version") == "current":
        recorded = {**recorded, "version": loaded_module.PLUGIN_VERSION}
    signature = _signature(loaded_module)
    remember({"applied": True, "signature": signature, "pid": 7, "token": "t", **recorded})
    _supervise(loaded_module.Plugin(), {})
    assert stopped == ([(7, "t")] if replaced else [])
    assert len(restarting) == (1 if replaced else 0)


def test_an_older_fallback_stays_when_there_is_nothing_to_start_from(
    loaded_module, replacing, restarting
):
    remember, stopped = replacing
    remember({"applied": True, "pid": 7, "token": "t"})
    assert "Press Apply" in _supervise(loaded_module.Plugin(), {})
    assert stopped == []
    assert restarting == []


def test_a_fallback_another_worker_already_replaced_is_left_alone(
    loaded_module, replacing, restarting, monkeypatch
):
    _remember_state, stopped = replacing
    older = {"applied": True, "signature": _signature(loaded_module), "pid": 7, "token": "t"}
    current = {**older, "pid": 8, "token": "u", "version_token": "u"}
    current["version"] = loaded_module.PLUGIN_VERSION
    states = iter([older, current])
    monkeypatch.setattr(loaded_module.Plugin, "_state", lambda self: next(states))
    _supervise(loaded_module.Plugin(), {})
    assert stopped == []
    assert restarting == []


@pytest.mark.parametrize(("version", "kept"), [("0.1.0", False), ("current", True)])
def test_apply_with_the_same_settings_replaces_only_an_older_fallback(
    loaded_module, replacing, monkeypatch, version, kept
):
    remember, stopped = replacing
    version = loaded_module.PLUGIN_VERSION if version == "current" else version
    remember({"pid": 7, "token": "t", "signature": "s", "version": version, "version_token": "t"})
    started: list[bool] = []
    monkeypatch.setattr(
        loaded_module.Plugin, "_start_process", lambda self, *a: started.append(True)
    )
    card = _card(loaded_module)
    options = loaded_module.EncodeOptions.normalized()
    restarted = loaded_module.Plugin()._ensure_process("s", card, options, 9721, "")
    assert restarted is not kept
    assert stopped == ([] if kept else [(7, "t")])
    assert started == ([] if kept else [True])


@pytest.mark.parametrize(("carried", "covered"), [(148, [[7, 8]]), (0, [])])
def test_an_m3u_refresh_reads_from_the_channels_whether_the_fallback_is_applied(
    loaded_module, isolated_runtime, monkeypatch, carried, covered
):
    attached: list[list[int]] = []

    def attach(name, url, channel_ids):
        attached.append(list(channel_ids))
        return loaded_module.targeting.Attachment(attached=0, separated=0, created=0)

    monkeypatch.setattr(loaded_module.targeting, "attached_count", lambda _name: carried)
    monkeypatch.setattr(loaded_module.targeting, "target_channel_ids", lambda *_: [7, 8])
    monkeypatch.setattr(loaded_module.targeting, "attach", attach)
    loaded_module.Plugin().run("reapply", M3U_REFRESH, {"settings": {}})
    assert attached == covered


def test_the_manifest_declares_version_one_and_what_the_plugin_does(manifest):
    assert manifest["manifest_version"] == 1
    assert manifest["capabilities"] == [
        "network_listener",
        "outbound_network",
        "persistent_service",
        "proxy_internals",
        "subprocess",
    ]


def test_every_field_sits_in_a_declared_section_or_at_the_top(manifest):
    sections = {f["id"] for f in manifest["fields"] if f["type"] == "section"}
    assert sections == {"channels_in_use", "advanced"}
    for field in manifest["fields"]:
        assert field.get("section", "advanced") in sections, field["id"]
    advanced = next(f for f in manifest["fields"] if f["id"] == "advanced")
    assert advanced["collapsed"] is True


def test_no_action_waits_for_a_channel_to_start(manifest):
    events = [event for action in manifest["actions"] for event in action.get("events", [])]
    assert events == ["m3u_refresh"]


def test_settings_read_by_the_code_are_declared_in_the_manifest(manifest):
    declared = {field["id"] for field in manifest["fields"]}
    used = {
        "media_source",
        "media_source_full",
        "media_source_empty",
        "port",
        "api_url",
        "width",
        "height",
        "fps",
        "video_kbps",
        "exclude_groups",
        "exclude_channels",
        "auto_reapply",
        "api_key",
        "show_in_use",
        "in_use_font",
        "in_use_top",
    }
    assert used <= declared


def test_the_dispatcharr_url_setting_starts_at_the_standard_port(loaded_module, manifest):
    field = next(field for field in manifest["fields"] if field["id"] == "api_url")
    assert field["type"] == "string"
    assert field["default"] == loaded_module.DEFAULT_API_URL == "http://127.0.0.1:9191"


@pytest.mark.parametrize(
    ("settings", "url"),
    [
        ({}, "http://127.0.0.1:9191"),
        ({"api_url": None}, "http://127.0.0.1:9191"),
        ({"api_url": "  "}, "http://127.0.0.1:9191"),
        ({"api_url": " http://127.0.0.1:9292 "}, "http://127.0.0.1:9292"),
    ],
)
def test_the_dispatcharr_url_of_an_apply_reaches_the_server_and_its_restarts(
    loaded_module, isolated_runtime, monkeypatch, settings, url
):
    spawned: list[list[str]] = []
    module = loaded_module
    media = _card(module)
    monkeypatch.setattr(module.process, "port_is_free", lambda *_a: True)
    monkeypatch.setattr(module.process, "is_running", lambda *_a: False)
    monkeypatch.setattr(
        module.process, "spawn", lambda _base, arguments, *_a, **_k: spawned.append(arguments) or 7
    )
    monkeypatch.setattr(module.Plugin, "_wait_for_port", lambda self, port: True)
    monkeypatch.setattr(
        module.media_module, "resolve", lambda *_a: module.media_module.Resolved(media.path, False)
    )
    monkeypatch.setattr(module.media_module, "inspect", lambda _path: media)
    monkeypatch.setattr(module.targeting, "target_channel_ids", lambda *_a: [])
    nothing = module.targeting.Attachment(0, 0, 0)
    monkeypatch.setattr(module.targeting, "attach", lambda *_a: nothing)
    result = module.Plugin().run("apply", {}, {"settings": {"api_key": "k", **settings}})
    assert result["status"] == "ok", result
    assert _supervise(module.Plugin(), {"api_key": "k"}) == ""
    assert [arguments[arguments.index("--api-url") + 1] for arguments in spawned] == [url, url]


def test_an_apply_from_before_the_dispatcharr_url_setting_restarts_with_the_default(
    loaded_module, isolated_runtime
):
    values = json.loads(_signature(loaded_module))
    del values["api_url"]
    arguments = loaded_module.Plugin()._server_arguments(values, 9721)
    assert arguments[arguments.index("--api-url") + 1] == "http://127.0.0.1:9191"


def test_another_dispatcharr_url_starts_the_server_again(loaded_module):
    plugin, card = loaded_module.Plugin(), _card(loaded_module)
    options = loaded_module.EncodeOptions.normalized()
    assert plugin._signature(card, options, 9721, True) != plugin._signature(
        card, options, 9721, True, api_url="http://127.0.0.1:9292"
    )


def test_the_channels_in_use_are_off_by_default(manifest):
    field = next(field for field in manifest["fields"] if field["id"] == "show_in_use")
    assert field["type"] == "boolean"
    assert field["default"] is False


def _started_arguments(loaded_module, monkeypatch, full, caption=None, empty=None) -> list[str]:
    spawned: list[list[str]] = []

    def spawn(_base, arguments, *_args, **_kwargs):
        spawned.append(arguments)
        return 4242

    monkeypatch.setattr(loaded_module.process, "port_is_free", lambda *_a: True)
    monkeypatch.setattr(loaded_module.process, "spawn", spawn)
    monkeypatch.setattr(loaded_module.Plugin, "_wait_for_port", lambda self, port: True)
    card = loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)
    options = loaded_module.EncodeOptions.normalized()
    loaded_module.Plugin()._start_process(card, options, 9721, "key", full, caption, empty)
    return spawned[0]


def test_the_card_for_a_full_provider_reaches_the_server(
    loaded_module, isolated_runtime, monkeypatch
):
    full = loaded_module.media_module.Media(Path("/data/full.mp4"), "video", has_audio=True)
    arguments = _started_arguments(loaded_module, monkeypatch, full)
    assert arguments[arguments.index("--full-media") + 1] == str(Path("/data/full.mp4"))
    assert arguments[arguments.index("--full-kind") + 1] == "video"
    assert "--full-has-audio" in arguments


def test_without_a_card_for_a_full_provider_the_server_gets_none(
    loaded_module, isolated_runtime, monkeypatch
):
    arguments = _started_arguments(loaded_module, monkeypatch, None)
    assert "--full-media" not in arguments


def test_the_card_for_a_channel_with_no_stream_reaches_the_server(
    loaded_module, isolated_runtime, monkeypatch
):
    empty = loaded_module.media_module.Media(Path("/data/empty.mp4"), "video", has_audio=True)
    arguments = _started_arguments(loaded_module, monkeypatch, None, empty=empty)
    assert arguments[arguments.index("--empty-media") + 1] == str(Path("/data/empty.mp4"))
    assert arguments[arguments.index("--empty-kind") + 1] == "video"
    assert "--empty-has-audio" in arguments
    assert "--full-media" not in arguments
    assert parse_args(arguments).empty_media == str(Path("/data/empty.mp4"))


def test_without_a_card_for_a_channel_with_no_stream_the_server_gets_none(
    loaded_module, isolated_runtime, monkeypatch
):
    arguments = _started_arguments(loaded_module, monkeypatch, None)
    assert "--empty-media" not in arguments


def test_the_arguments_of_an_apply_from_0_8_0_start_the_server_without_that_card(
    loaded_module,
):
    values = json.loads(_signature(loaded_module))
    for key in ("empty_media", "empty_kind", "empty_has_audio"):
        values.pop(key)
    arguments = loaded_module.Plugin()._server_arguments(values, 9721)
    assert "--empty-media" not in arguments
    assert parse_args(arguments).media == str(Path("/data/card.png"))


def test_setting_a_card_for_a_channel_with_no_stream_restarts_the_fallback(loaded_module):
    plugin = loaded_module.Plugin()
    card = loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)
    empty = loaded_module.media_module.Media(Path("/data/empty.png"), "image", has_audio=False)
    options = loaded_module.EncodeOptions.normalized()
    assert plugin._signature(card, options, 9721, True) != plugin._signature(
        card, options, 9721, True, None, None, empty
    )


@pytest.mark.parametrize(
    ("api_key", "expected"),
    [
        ("key", "A channel with no stream of its own gets the image set for that."),
        ("", "The card for a channel with no stream of its own needs the API key, so it is not"),
    ],
)
def test_apply_says_whether_the_card_for_a_channel_with_no_stream_is_in_use(
    loaded_module, api_key, expected
):
    card = loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)
    empty = loaded_module.media_module.Media(Path("/data/empty.png"), "image", has_audio=False)
    message = loaded_module.Plugin()._apply_message(
        loaded_module.media_module.Resolved(path=Path("/data/card.png"), from_cache=False),
        card,
        loaded_module.EncodeOptions.normalized(),
        True,
        loaded_module.targeting.Attachment(attached=0, separated=0, created=0),
        3,
        api_key=api_key,
        empty=empty,
    )
    assert expected in message


def test_the_server_gets_the_plugin_key_it_checks_streams_through(
    loaded_module, isolated_runtime, monkeypatch
):
    arguments = _started_arguments(loaded_module, monkeypatch, None)
    expected = loaded_module.BASE_DIR.name.replace(" ", "_").lower()
    assert arguments[arguments.index("--plugin-key") + 1] == expected


def test_the_stream_check_is_an_action_without_a_button(loaded_module, manifest):
    assert "check_sources" not in [action["id"] for action in manifest["actions"]]
    result = loaded_module.Plugin().run("check_sources", {"streams": [1]}, {"settings": {}})
    assert not str(result.get("message", "")).startswith("Unknown action")


def test_with_the_channels_in_use_off_the_server_writes_none(loaded_module, isolated_runtime):
    assert loaded_module.Plugin()._caption({}) is None
    assert loaded_module.Plugin()._caption({"show_in_use": False}) is None


def test_the_channels_in_use_reach_the_server_with_the_card_for_a_full_provider(
    loaded_module, isolated_runtime, monkeypatch
):
    caption = loaded_module.Plugin()._caption({"show_in_use": True})
    assert caption.text_file == isolated_runtime / "in-use.txt"
    assert caption.font is None
    full = loaded_module.media_module.Media(Path("/data/full.png"), "image", has_audio=False)
    arguments = _started_arguments(loaded_module, monkeypatch, full, caption)
    assert arguments[arguments.index("--in-use-file") + 1] == str(caption.text_file)
    assert "--in-use-font" not in arguments


def test_without_a_card_for_a_full_provider_the_channels_in_use_go_nowhere(
    loaded_module, isolated_runtime, monkeypatch
):
    caption = loaded_module.Plugin()._caption({"show_in_use": True})
    arguments = _started_arguments(loaded_module, monkeypatch, None, caption)
    assert "--in-use-file" not in arguments


def test_a_font_for_the_channels_in_use_is_checked_like_the_card(
    loaded_module, isolated_runtime, monkeypatch, tmp_path
):
    font, picture = tmp_path / "sky.ttf", tmp_path / "card.png"
    font.write_bytes(b"font")
    picture.write_bytes(b"png")
    real = loaded_module.media_module.validate_local_path
    monkeypatch.setattr(
        loaded_module.media_module,
        "validate_local_path",
        lambda source: real(source, allowed_roots=[tmp_path]),
    )
    plugin = loaded_module.Plugin()
    caption = plugin._caption({"show_in_use": True, "in_use_font": str(font)})
    assert caption.font == font.resolve()
    with pytest.raises(loaded_module.media_module.MediaError, match="font"):
        plugin._caption({"show_in_use": True, "in_use_font": str(picture)})
    with pytest.raises(loaded_module.media_module.MediaError, match="outside"):
        plugin._caption({"show_in_use": True, "in_use_font": str(tmp_path.parent / "x.ttf")})


def test_switching_the_channels_in_use_restarts_the_fallback(loaded_module, isolated_runtime):
    plugin = loaded_module.Plugin()
    card = loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)
    options = loaded_module.EncodeOptions.normalized()
    caption = plugin._caption({"show_in_use": True})
    assert plugin._signature(card, options, 9721, True, card) != plugin._signature(
        card, options, 9721, True, card, caption
    )


def test_setting_a_card_for_a_full_provider_restarts_the_fallback(loaded_module):
    plugin = loaded_module.Plugin()
    card = loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)
    full = loaded_module.media_module.Media(Path("/data/full.png"), "image", has_audio=False)
    options = loaded_module.EncodeOptions.normalized()
    assert plugin._signature(card, options, 9721, True) != plugin._signature(
        card, options, 9721, True, full
    )


def test_the_height_of_the_channels_in_use_defaults_to_the_operator_card(manifest):
    field = next(field for field in manifest["fields"] if field["id"] == "in_use_top")
    assert field["type"] == "number"
    assert field["default"] == 58.5


@pytest.mark.parametrize(
    ("given", "expected"),
    [(None, 58.5), ("", 58.5), ("40", 40.0), (12.5, 12.5), (-3, 0.0), (120, 95.0), ("nan", 58.5)],
)
def test_the_height_of_the_channels_in_use_is_read_within_its_range(
    loaded_module, isolated_runtime, given, expected
):
    caption = loaded_module.Plugin()._caption({"show_in_use": True, "in_use_top": given})
    assert caption.top_percent == expected


def test_the_height_of_the_channels_in_use_reaches_the_server_and_restarts_it(
    loaded_module, isolated_runtime, monkeypatch
):
    plugin = loaded_module.Plugin()
    caption = plugin._caption({"show_in_use": True, "in_use_top": 40})
    full = loaded_module.media_module.Media(Path("/data/full.png"), "image", has_audio=False)
    arguments = _started_arguments(loaded_module, monkeypatch, full, caption)
    assert arguments[arguments.index("--in-use-top") + 1] == "40.0"
    card = loaded_module.media_module.Media(Path("/data/card.png"), "image", has_audio=False)
    options = loaded_module.EncodeOptions.normalized()
    assert plugin._signature(card, options, 9721, True, full, caption) != plugin._signature(
        card, options, 9721, True, full, plugin._caption({"show_in_use": True})
    )


def test_the_supervisor_reaps_on_every_round_and_on_its_way_out(
    loaded_module, isolated_runtime, monkeypatch
):
    reaped: list[bool] = []
    monkeypatch.setattr(loaded_module.process, "reap_spawned", lambda: reaped.append(True))
    monkeypatch.setattr(loaded_module.Plugin, "_keep_running", lambda self, *_a: "")
    rounds = _Rounds(1)
    loaded_module.Plugin()._supervise(rounds, lambda: {})
    assert reaped == [True, True]
