from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from could_not_dispatch import recovery as recovery_module
from could_not_dispatch.recovery import (
    ApiError,
    Catalogue,
    Dispatcharr,
    InUse,
    Program,
    Recovery,
    SlatedChannel,
    Status,
    channel_card_url,
    is_card_url,
)
from could_not_dispatch.server import Broadcaster, build_recovery, slate_url
from could_not_dispatch.sources import Verdict

SLATE_URL = "http://127.0.0.1:9721/slate.ts"
WEB3 = "uuid-web3"
CALCIO = "uuid-calcio"
OWN_SLATE = {WEB3: 22924, CALCIO: 22931}
PROVIDER, PROVIDER_PROFILE, CUSTOM, CUSTOM_PROFILE = 2, 2, 1, 1


class FakeApi:
    def __init__(self) -> None:
        self.slated: dict[str, SlatedChannel] = {}
        self.chain: dict[str, list[int]] = {
            WEB3: [2262, 2263, OWN_SLATE[WEB3]],
            CALCIO: [1289, OWN_SLATE[CALCIO]],
        }
        self.accounts = {2262: PROVIDER, 2263: PROVIDER, 1289: PROVIDER,
                         OWN_SLATE[WEB3]: CUSTOM, OWN_SLATE[CALCIO]: CUSTOM}
        self.limits = {PROVIDER: {PROVIDER_PROFILE: 3}, CUSTOM: {CUSTOM_PROFILE: 0}}
        self.busy = 0
        self.on_provider: list[str] = []
        self.names: dict[str, str] = {}
        self.changes: list[tuple[str, int]] = []
        self.status_calls = 0
        self.status_fails = False
        self.change_fails = False
        self.capacity_refusals = 0
        self.catalogue_calls = 0
        self.dead: set[int] = set()
        self.checks: list[list[int]] = []
        self.check_fails = False
        self.no_room = False

    def put_on_slate(self, uuid: str, clients: int = 1) -> None:
        self.slated[uuid] = SlatedChannel(
            uuid=uuid, name=f"Channel {uuid}", clients=clients, stream_id=OWN_SLATE[uuid]
        )

    def take_off_slate(self, uuid: str) -> None:
        self.slated.pop(uuid, None)

    def status(self, url: str) -> Status:
        assert url == SLATE_URL
        self.status_calls += 1
        if self.status_fails:
            raise ApiError("GET /proxy/ts/status failed: timed out")
        on_provider = [f"uuid-busy-{index}" for index in range(self.busy)] + self.on_provider
        return Status(slated=list(self.slated.values()), playing={PROVIDER_PROFILE: on_provider})

    def catalogue(self, url: str) -> Catalogue:
        assert url == SLATE_URL
        self.catalogue_calls += 1
        return Catalogue(
            chains={uuid: list(streams) for uuid, streams in self.chain.items()},
            accounts=dict(self.accounts),
            limits={account: dict(profiles) for account, profiles in self.limits.items()},
            slates=frozenset(OWN_SLATE.values()),
            names=dict(self.names),
        )

    def change_stream(self, uuid: str, stream_id: int) -> None:
        if self.capacity_refusals:
            self.capacity_refusals -= 1
            raise ApiError(
                "POST change_stream returned 503 No profiles available with connection capacity"
            )
        if self.change_fails:
            raise ApiError("POST change_stream returned 404")
        self.changes.append((uuid, stream_id))
        self.take_off_slate(uuid)

    def check_streams(self, streams: list[int]) -> Verdict:
        self.checks.append(list(streams))
        if self.check_fails:
            raise ApiError("POST /api/plugins/plugins/could_not_dispatch/run/ returned 500")
        if self.no_room:
            return Verdict(None, full=True)
        return Verdict(next((stream for stream in streams if stream not in self.dead), None))


def build(
    watching: int = 1, waits: tuple[float, ...] | None = None
) -> tuple[Recovery, FakeApi, list[str]]:
    api = FakeApi()
    lines: list[str] = []
    if waits is None:
        recovery = Recovery(api, SLATE_URL, lambda: watching, lines.append)
    else:
        recovery = Recovery(api, SLATE_URL, lambda: watching, lines.append, waits=waits)
    return recovery, api, lines


def seconds(start: float, end: float, step: float = 10.0) -> Iterator[float]:
    now = start
    while now <= end:
        yield now
        now += step


def run(recovery: Recovery, start: float, end: float, step: float = 10.0) -> None:
    for now in seconds(start, end, step):
        recovery.tick(now)


def test_a_channel_on_the_fallback_goes_back_to_its_first_stream_after_thirty_seconds():
    recovery, api, lines = build()
    api.put_on_slate(WEB3)
    run(recovery, 0, 20)
    assert api.changes == []
    recovery.tick(30)
    assert api.changes == [(WEB3, 2262)]
    assert lines[-1] == f"sent Channel {WEB3} back to stream 2262 after 30s on the fallback"


def test_nothing_is_sent_back_while_nobody_watches_the_fallback():
    recovery, api, _ = build(watching=0)
    api.put_on_slate(WEB3)
    run(recovery, 0, 600)
    assert api.changes == []


def test_a_channel_nobody_is_watching_stays_where_it_is():
    recovery, api, _ = build()
    api.put_on_slate(WEB3, clients=0)
    run(recovery, 0, 600)
    assert api.changes == []


def test_the_wait_grows_after_each_failed_attempt():
    recovery, api, lines = build()
    api.change_fails = True
    api.put_on_slate(WEB3)
    attempts: list[float] = []
    for now in seconds(0, 1200):
        before = len(lines)
        recovery.tick(now)
        if len(lines) > before:
            attempts.append(now)
    assert attempts == [30, 90, 210, 510, 810, 1110]
    assert "could not send" in lines[0]


def test_a_channel_that_falls_back_again_waits_longer_before_the_next_try():
    recovery, api, _ = build()
    api.put_on_slate(WEB3)
    run(recovery, 0, 30)
    assert len(api.changes) == 1
    run(recovery, 40, 100)
    api.put_on_slate(WEB3)
    run(recovery, 110, 160)
    assert len(api.changes) == 1
    recovery.tick(170)
    assert len(api.changes) == 2


def test_the_wait_starts_over_once_the_channel_has_settled_on_a_real_stream():
    recovery, api, _ = build()
    api.put_on_slate(WEB3)
    run(recovery, 0, 30)
    run(recovery, 40, 1000)
    api.put_on_slate(WEB3)
    run(recovery, 1010, 1030)
    assert len(api.changes) == 1
    recovery.tick(1040)
    assert len(api.changes) == 2


def test_two_channels_on_the_fallback_both_go_back():
    recovery, api, _ = build()
    api.put_on_slate(WEB3)
    api.put_on_slate(CALCIO)
    run(recovery, 0, 120)
    assert sorted(api.changes) == [(CALCIO, 1289), (WEB3, 2262)]


def test_a_channel_whose_only_stream_is_the_fallback_is_left_there():
    recovery, api, lines = build()
    api.chain[WEB3] = [OWN_SLATE[WEB3]]
    api.put_on_slate(WEB3)
    run(recovery, 0, 120)
    assert api.changes == []
    assert lines[-1] == f"Channel {WEB3} has no stream besides the fallback"


def test_a_channel_whose_every_stream_is_a_card_is_empty():
    recovery, api, _ = build()
    api.chain[WEB3] = [OWN_SLATE[WEB3]]
    recovery.tick(0)
    assert recovery.empty(WEB3)
    assert not recovery.empty(CALCIO)


def test_a_channel_the_catalogue_does_not_know_is_not_empty():
    recovery, _, _ = build()
    recovery.tick(0)
    assert not recovery.empty("uuid-new")


def test_an_empty_channel_is_looked_up_again_every_thirty_seconds_while_watched():
    recovery, api, _ = build(waits=(600.0,))
    api.chain[WEB3] = [OWN_SLATE[WEB3]]
    recovery.tick(0)
    api.put_on_slate(WEB3)
    run(recovery, 10, 20)
    assert api.catalogue_calls == 1
    recovery.tick(30)
    assert api.catalogue_calls == 2
    run(recovery, 40, 50)
    assert api.catalogue_calls == 2
    recovery.tick(60)
    assert api.catalogue_calls == 3


def test_an_empty_channel_nobody_watches_leaves_the_catalogue_alone():
    recovery, api, _ = build()
    api.chain[WEB3] = [OWN_SLATE[WEB3]]
    api.put_on_slate(WEB3, clients=0)
    run(recovery, 0, 600)
    assert api.catalogue_calls == 1


def test_an_empty_channel_goes_back_within_a_minute_of_a_stream_added_after_ten_minutes():
    recovery, api, lines = build()
    api.chain[WEB3] = [OWN_SLATE[WEB3]]
    api.put_on_slate(WEB3)
    run(recovery, 0, 600)
    assert api.changes == []
    api.chain[WEB3] = [2262, OWN_SLATE[WEB3]]
    run(recovery, 610, 660)
    assert api.changes == [(WEB3, 2262)]
    assert lines.count(f"Channel {WEB3} has no stream besides the fallback") == 1


def test_the_first_source_skips_the_channels_own_fallback_wherever_it_sits():
    recovery, api, _ = build()
    api.chain[WEB3] = [OWN_SLATE[WEB3], 22930]
    api.accounts[22930] = PROVIDER
    api.put_on_slate(WEB3)
    run(recovery, 0, 120)
    assert api.changes == [(WEB3, 22930)]


def test_an_unreachable_api_is_reported_once_and_the_loop_carries_on():
    recovery, api, lines = build()
    api.put_on_slate(WEB3)
    api.status_fails = True
    run(recovery, 0, 300)
    assert lines == ["Dispatcharr API unavailable: GET /proxy/ts/status failed: timed out"]
    api.status_fails = False
    run(recovery, 310, 430)
    assert api.changes == [(WEB3, 2262)]


def test_a_channel_created_after_the_catalogue_was_read_is_looked_up_again():
    recovery, api, _ = build()
    del api.chain[CALCIO]
    recovery.tick(0)
    api.chain[CALCIO] = [1289, OWN_SLATE[CALCIO]]
    api.put_on_slate(CALCIO)
    run(recovery, 10, 150)
    assert api.changes == [(CALCIO, 1289)]


def test_a_first_stream_of_unknown_account_is_looked_up_again_every_thirty_seconds_at_most():
    recovery, api, _ = build(waits=(600.0,))
    api.chain[WEB3] = [2270, OWN_SLATE[WEB3]]
    recovery.tick(0)
    assert api.catalogue_calls == 1
    api.put_on_slate(WEB3)
    run(recovery, 10, 20)
    assert api.catalogue_calls == 1
    recovery.tick(30)
    assert api.catalogue_calls == 2
    api.accounts[2270] = PROVIDER
    run(recovery, 40, 50)
    assert api.catalogue_calls == 2
    recovery.tick(60)
    assert api.catalogue_calls == 3
    run(recovery, 70, 300)
    assert api.catalogue_calls == 3


def test_a_channel_that_found_the_provider_full_goes_back_as_soon_as_a_connection_frees_up():
    recovery, api, lines = build()
    api.busy = 3
    recovery.tick(0)
    api.busy = 2
    api.put_on_slate(WEB3)
    recovery.tick(2)
    assert api.changes == [(WEB3, 2262)]
    assert lines == [
        f"Channel {WEB3} is on the fallback while the provider is full; "
        f"it goes back as soon as a connection frees up",
        f"sent Channel {WEB3} back to stream 2262 after 0s on the fallback "
        f"as a connection freed up",
    ]


def test_while_the_provider_stays_full_nothing_is_tried_and_the_check_runs_every_two_seconds():
    recovery, api, _ = build()
    api.busy = 3
    api.put_on_slate(WEB3)
    run(recovery, 0, 600, step=2.0)
    assert api.changes == []
    assert recovery.interval == 2.0
    api.busy = 2
    recovery.tick(602)
    assert api.changes == [(WEB3, 2262)]
    assert recovery.interval == 10.0


def test_a_full_provider_seen_long_before_the_fallback_keeps_the_usual_wait():
    recovery, api, _ = build()
    api.busy = 3
    recovery.tick(0)
    api.busy = 1
    run(recovery, 10, 30)
    api.put_on_slate(WEB3)
    run(recovery, 40, 60)
    assert api.changes == []
    recovery.tick(70)
    assert api.changes == [(WEB3, 2262)]


def test_a_capacity_refusal_does_not_count_as_a_try():
    recovery, api, lines = build()
    api.busy = 3
    recovery.tick(0)
    api.busy = 2
    api.capacity_refusals = 2
    api.put_on_slate(WEB3)
    run(recovery, 2, 6, step=2.0)
    assert api.changes == [(WEB3, 2262)]
    assert sum("could not send" in line for line in lines) == 2
    assert recovery.interval == 10.0


def test_one_free_connection_takes_back_the_channel_that_has_waited_longest():
    recovery, api, _ = build()
    api.busy = 3
    api.put_on_slate(WEB3)
    recovery.tick(0)
    api.put_on_slate(CALCIO)
    recovery.tick(2)
    api.busy = 2
    recovery.tick(4)
    assert api.changes == [(WEB3, 2262)]


def test_a_channel_back_on_the_fallback_soon_after_a_crowded_return_waits_like_a_failure():
    recovery, api, _ = build()
    api.busy = 3
    recovery.tick(0)
    api.busy = 2
    api.put_on_slate(WEB3)
    recovery.tick(2)
    assert len(api.changes) == 1
    recovery.tick(12)
    api.busy = 3
    api.put_on_slate(WEB3)
    api.busy = 2
    run(recovery, 24, 74)
    assert len(api.changes) == 1
    recovery.tick(84)
    assert len(api.changes) == 2


class Routed:
    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.requests: list[object] = []

    def urlopen(self, request: Any, timeout: float) -> Response:
        self.requests.append(request)
        url = request.full_url
        path = url.split("//", 1)[1].split("/", 1)[1]
        return Response(self.routes["/" + path])


class Response:
    def __init__(self, payload: object) -> None:
        self.payload = payload

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


@pytest.fixture
def routed(monkeypatch):
    def install(routes: dict[str, object]) -> Routed:
        fake = Routed(routes)
        monkeypatch.setattr(recovery_module.urllib.request, "urlopen", fake.urlopen)
        return fake

    return install


def test_status_reports_fallback_channels_and_counts_the_rest_per_profile(routed):
    routed(
        {
            "/proxy/ts/status": {
                "channels": [
                    {"channel_id": WEB3, "channel_name": "DAZN Web 3", "stream_id": 22924,
                     "url": SLATE_URL, "client_count": 2, "m3u_profile_id": CUSTOM_PROFILE},
                    {"channel_id": CALCIO, "channel_name": "Sky Calcio", "stream_id": 1289,
                     "url": "http://provider/live/u/p/1289.ts", "client_count": 1,
                     "m3u_profile_id": PROVIDER_PROFILE},
                    {"channel_id": "uuid-bench", "channel_name": "Bench", "stream_id": 23660,
                     "url": f"{SLATE_URL}?bench=a", "client_count": 1,
                     "m3u_profile_id": PROVIDER_PROFILE},
                ]
            }
        }
    )
    status = Dispatcharr("http://dispatcharr", "key").status(SLATE_URL)
    assert status.slated == [
        SlatedChannel(uuid=WEB3, name="DAZN Web 3", clients=2, stream_id=22924)
    ]
    assert status.usage == {PROVIDER_PROFILE: 2}


def test_the_catalogue_follows_pages_and_skips_inactive_accounts_and_profiles(routed):
    routed(
        {
            "/api/channels/channels/?page_size=500&visibility_filter=all": {
                "results": [{"uuid": WEB3, "streams": [2262, 2263, 22924]}],
                "next": "http://dispatcharr/api/channels/channels/?page=2&page_size=500&visibility_filter=all",
            },
            "/api/channels/channels/?page=2&page_size=500&visibility_filter=all": {
                "results": [{"uuid": "", "streams": [1]},
                            {"uuid": "uuid-vetrina", "streams": [22929, 22930]}],
                "next": None,
            },
            "/api/channels/streams/?page_size=9000": [
                {"id": 2262, "m3u_account": PROVIDER, "url": "http://provider/2262.ts"},
                {"id": 22924, "m3u_account": CUSTOM, "url": channel_card_url(SLATE_URL, WEB3)},
                {"id": 23660, "m3u_account": PROVIDER, "url": f"{SLATE_URL}?bench=a"},
            ],
            "/api/m3u/accounts/": [
                {"id": PROVIDER, "is_active": True, "profiles": [
                    {"id": PROVIDER_PROFILE, "max_streams": 3, "is_active": True},
                    {"id": 9, "max_streams": 2, "is_active": False},
                ]},
                {"id": 5, "is_active": False, "profiles": [{"id": 6, "max_streams": 1}]},
            ],
        }
    )
    catalogue = Dispatcharr("http://dispatcharr", "key").catalogue(SLATE_URL)
    assert catalogue.chains == {WEB3: [2262, 2263, 22924], "uuid-vetrina": [22929, 22930]}
    assert catalogue.accounts == {2262: PROVIDER, 22924: CUSTOM, 23660: PROVIDER}
    assert catalogue.limits == {PROVIDER: {PROVIDER_PROFILE: 3}}
    assert catalogue.slates == {22924}


def test_a_card_url_is_the_slate_with_at_most_the_channel_it_belongs_to():
    assert is_card_url(SLATE_URL, SLATE_URL)
    assert is_card_url(channel_card_url(SLATE_URL, WEB3), SLATE_URL)
    assert channel_card_url(SLATE_URL, WEB3) == f"{SLATE_URL}?channel={WEB3}"
    assert not is_card_url(f"{SLATE_URL}?bench=a", SLATE_URL)
    assert not is_card_url("http://127.0.0.1:9721/other.ts?channel=x", SLATE_URL)
    assert not is_card_url("", SLATE_URL)


def test_status_counts_a_channel_on_its_own_card_url_as_on_the_fallback(routed):
    routed(
        {
            "/proxy/ts/status": {
                "channels": [
                    {"channel_id": WEB3, "channel_name": "DAZN Web 3", "stream_id": 22924,
                     "url": channel_card_url(SLATE_URL, WEB3), "client_count": 1,
                     "m3u_profile_id": CUSTOM_PROFILE},
                ]
            }
        }
    )
    status = Dispatcharr("http://dispatcharr", "key").status(SLATE_URL)
    assert [channel.uuid for channel in status.slated] == [WEB3]
    assert status.usage == {}


def test_a_channel_is_crowded_while_every_source_of_it_is_on_a_full_account():
    recovery, api, _ = build()
    api.busy = 3
    recovery.tick(0)
    assert recovery.crowded(WEB3, 5)
    assert recovery.crowded(CALCIO, 20)
    assert not recovery.crowded(WEB3, 21)


def test_a_channel_that_fills_the_account_itself_while_trying_its_sources_is_not_crowded():
    recovery, api, _ = build()
    api.busy = 2
    api.on_provider = [WEB3]
    recovery.tick(0)
    assert not recovery.crowded(WEB3, 5)
    assert recovery.crowded(CALCIO, 5)


def test_a_channel_that_filled_the_account_itself_waits_like_a_failure_on_the_card():
    recovery, api, lines = build()
    api.busy = 2
    api.on_provider = [WEB3]
    recovery.tick(0)
    api.on_provider = []
    api.put_on_slate(WEB3)
    run(recovery, 2, 22)
    assert api.changes == []
    assert not any("while the provider is full" in line for line in lines)
    recovery.tick(32)
    assert api.changes == [(WEB3, 2262)]


def test_a_full_account_seen_without_the_channel_counts_for_twenty_seconds():
    recovery, api, _ = build()
    api.busy = 3
    recovery.tick(0)
    api.busy = 2
    api.on_provider = [WEB3]
    recovery.tick(5)
    assert recovery.crowded(WEB3, 20)
    assert not recovery.crowded(WEB3, 21)


def test_a_channel_back_on_the_card_soon_after_being_sent_back_failed_its_sources():
    recovery, api, _ = build()
    api.busy = 3
    api.put_on_slate(WEB3)
    recovery.tick(0)
    api.busy = 2
    recovery.tick(2)
    assert api.changes == [(WEB3, 2262)]
    api.busy = 3
    recovery.tick(4)
    assert not recovery.crowded(WEB3, 10)
    assert recovery.crowded(CALCIO, 10)
    recovery.tick(35)
    assert recovery.crowded(WEB3, 36)


def test_a_channel_is_named_from_the_catalogue():
    recovery, api, _ = build()
    api.names = {WEB3: "DAZN | Web 3"}
    recovery.tick(0)
    assert recovery.name_of(WEB3) == "DAZN | Web 3"
    assert recovery.name_of("uuid-new") == "uuid-new"


def test_a_channel_with_a_source_on_an_account_with_room_is_not_crowded():
    recovery, api, _ = build()
    api.limits[7] = {8: 5}
    api.accounts[3001] = 7
    api.chain[WEB3] = [2262, 3001, OWN_SLATE[WEB3]]
    api.busy = 3
    recovery.tick(0)
    assert not recovery.crowded(WEB3, 1)
    assert recovery.crowded(CALCIO, 1)


def test_a_channel_the_catalogue_does_not_know_is_not_crowded():
    recovery, api, _ = build()
    api.busy = 3
    recovery.tick(0)
    assert not recovery.crowded("uuid-new", 1)


def test_nothing_is_crowded_while_the_provider_has_room():
    recovery, api, _ = build()
    api.busy = 2
    recovery.tick(0)
    assert not recovery.crowded(WEB3, 1)


def test_changing_stream_posts_the_stream_id_with_the_key(routed):
    fake = routed({f"/proxy/ts/change_stream/{WEB3}": {"message": "ok"}})
    Dispatcharr("http://dispatcharr/", "secret").change_stream(WEB3, 2262)
    request = fake.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == f"http://dispatcharr/proxy/ts/change_stream/{WEB3}"
    assert json.loads(request.data) == {"stream_id": 2262}
    assert request.get_header("X-api-key") == "secret"


def test_a_timed_return_goes_to_the_first_stream_that_answers():
    recovery, api, lines = build()
    api.dead = {2262}
    api.put_on_slate(WEB3)
    run(recovery, 0, 30)
    assert api.checks == [[2262, 2263]]
    assert api.changes == [(WEB3, 2263)]
    assert "sent Channel uuid-web3 back to stream 2263 after 30s on the fallback" in lines


def test_with_no_stream_answering_the_channel_stays_on_the_card_until_the_next_try():
    recovery, api, lines = build()
    api.dead = {2262, 2263}
    api.put_on_slate(WEB3)
    run(recovery, 0, 30)
    assert api.changes == []
    assert lines[-1] == (
        "Channel uuid-web3 stays on the fallback after 30s: none of its streams answered"
    )
    run(recovery, 40, 80)
    assert len(api.checks) == 1
    api.dead = set()
    recovery.tick(90)
    assert api.changes == [(WEB3, 2262)]


def test_with_every_stream_on_a_full_account_nothing_is_sent_until_a_connection_frees_up():
    recovery, api, lines = build()
    api.put_on_slate(WEB3)
    run(recovery, 0, 20)
    api.busy = 3
    api.no_room = True
    recovery.tick(30)
    assert api.checks == [[2262, 2263]]
    assert api.changes == []
    assert recovery.interval == 2.0
    run(recovery, 32, 60, step=2)
    assert len(api.checks) == 1
    api.busy = 2
    recovery.tick(62)
    assert len(api.checks) == 2
    assert api.changes == []
    api.no_room = False
    recovery.tick(64)
    assert api.changes == [(WEB3, 2262)]
    assert sum("waits for a free connection" in line for line in lines) == 1


def test_a_return_as_a_connection_frees_up_is_not_checked():
    recovery, api, _ = build()
    api.busy = 3
    api.put_on_slate(WEB3)
    recovery.tick(0)
    api.busy = 2
    recovery.tick(2)
    assert api.changes == [(WEB3, 2262)]
    assert api.checks == []


def test_when_the_check_fails_channels_go_back_unchecked_and_it_is_logged_once():
    recovery, api, lines = build()
    api.check_fails = True
    api.put_on_slate(WEB3)
    api.put_on_slate(CALCIO)
    run(recovery, 0, 30)
    assert sorted(api.changes) == [(CALCIO, 1289), (WEB3, 2262)]
    assert sum("could not check the streams" in line for line in lines) == 1


def test_checking_the_streams_runs_the_plugin_action(routed):
    fake = routed(
        {
            "/api/plugins/plugins/cnd/run/": {
                "success": True, "result": {"status": "ok", "stream_id": 2263},
            }
        }
    )
    api = Dispatcharr("http://dispatcharr", "secret", "cnd")
    assert api.check_streams([2262, 2263]) == Verdict(2263)
    request = fake.requests[0]
    assert request.get_method() == "POST"
    assert json.loads(request.data) == {
        "action": "check_sources", "params": {"streams": [2262, 2263]},
    }


def test_a_check_with_no_stream_answering_reads_as_none(routed):
    routed(
        {
            "/api/plugins/plugins/could_not_dispatch/run/": {
                "success": True, "result": {"status": "ok", "stream_id": None},
            }
        }
    )
    assert Dispatcharr("http://dispatcharr", "key").check_streams([2262]) == Verdict(None)


def test_a_check_that_found_no_free_connection_says_so(routed):
    routed(
        {
            "/api/plugins/plugins/could_not_dispatch/run/": {
                "success": True, "result": {"status": "ok", "stream_id": None, "full": True},
            }
        }
    )
    verdict = Dispatcharr("http://dispatcharr", "key").check_streams([2262])
    assert verdict == Verdict(None, full=True)


def test_a_check_the_plugin_refuses_is_an_api_error(routed):
    routed(
        {
            "/api/plugins/plugins/could_not_dispatch/run/": {
                "success": True,
                "result": {"status": "error", "message": "Unknown action 'check_sources'."},
            }
        }
    )
    with pytest.raises(ApiError, match="Unknown action"):
        Dispatcharr("http://dispatcharr", "key").check_streams([2262])


def test_the_server_sends_channels_back_only_with_a_key():
    broadcaster = Broadcaster(["ffmpeg"])
    try:
        assert build_recovery(SLATE_URL, "", broadcaster) is None
        assert build_recovery(SLATE_URL, "key", broadcaster) is not None
    finally:
        broadcaster.close()


def test_the_server_calls_the_dispatcharr_url_it_is_given():
    broadcaster = Broadcaster(["ffmpeg"])
    try:
        given = build_recovery(SLATE_URL, "key", broadcaster, api_url="http://127.0.0.1:9292")
        assert given is not None and given._api.base_url == "http://127.0.0.1:9292"
        default = build_recovery(SLATE_URL, "key", broadcaster)
        assert default is not None and default._api.base_url == "http://127.0.0.1:9191"
    finally:
        broadcaster.close()


def test_the_server_watches_the_url_the_plugin_attaches():
    assert slate_url("127.0.0.1", 9721, "/slate.ts") == SLATE_URL


def test_status_keeps_which_channels_hold_each_profile(routed):
    routed(
        {
            "/proxy/ts/status": {
                "channels": [
                    {"channel_id": WEB3, "channel_name": "DAZN Web 3", "stream_id": 22924,
                     "url": channel_card_url(SLATE_URL, WEB3), "client_count": 1,
                     "m3u_profile_id": CUSTOM_PROFILE},
                    {"channel_id": CALCIO, "channel_name": "Sky Sport Calcio FHD",
                     "stream_id": 1289, "url": "http://provider/1289.ts", "client_count": 1,
                     "m3u_profile_id": PROVIDER_PROFILE},
                ]
            }
        }
    )
    status = Dispatcharr("http://dispatcharr", "key").status(SLATE_URL)
    assert status.playing == {PROVIDER_PROFILE: [CALCIO]}
    assert status.usage == {PROVIDER_PROFILE: 1}


def test_the_catalogue_names_a_channel_by_its_override_first(routed):
    routed(
        {
            "/api/channels/channels/?page_size=500&visibility_filter=all": [
                {"uuid": WEB3, "name": "DAZN WEB 3 FULL HD", "effective_name": "DAZN | Web 3",
                 "streams": [2262]},
                {"uuid": CALCIO, "name": "Sky | Calcio", "streams": [1289]},
            ],
            "/api/channels/streams/?page_size=9000": [],
            "/api/m3u/accounts/": [],
        }
    )
    catalogue = Dispatcharr("http://dispatcharr", "key").catalogue(SLATE_URL)
    assert catalogue.names == {WEB3: "DAZN | Web 3", CALCIO: "Sky | Calcio"}


def test_the_programme_guide_is_asked_for_the_channels_with_a_short_timeout(
    routed, monkeypatch
):
    fake = routed(
        {
            "/api/epg/current-programs/": [
                {"channel_uuid": WEB3, "title": "Genoa - Juventus",
                 "end_time": "2026-10-28T22:00:00Z"},
                {"channel_uuid": CALCIO, "title": "", "end_time": "2026-10-28T22:00:00Z"},
            ]
        }
    )
    timeouts: list[float] = []

    def timed(request: Any, timeout: float) -> Response:
        timeouts.append(timeout)
        return fake.urlopen(request, timeout)

    monkeypatch.setattr(recovery_module.urllib.request, "urlopen", timed)
    programs = Dispatcharr("http://dispatcharr", "key").current_programs([WEB3, CALCIO])
    assert json.loads(fake.requests[0].data) == {"channel_uuids": [WEB3, CALCIO]}
    assert fake.requests[0].get_method() == "POST"
    assert timeouts == [2.0]
    ends_at = datetime(2026, 10, 28, 22, tzinfo=UTC).timestamp()
    assert programs == {WEB3: Program(title="Genoa - Juventus", ends_at=ends_at)}


def test_the_channels_in_use_are_the_ones_on_a_full_account_named_from_the_catalogue():
    recovery, api, _ = build()
    api.busy = 3
    api.names = {"uuid-busy-0": "Sky | Calcio", "uuid-busy-1": "DAZN | Web 4"}
    recovery.tick(0)
    assert [channel.name for channel in recovery.in_use(5)] == [
        "DAZN | Web 4",
        "Sky | Calcio",
        "uuid-busy-2",
    ]
    assert recovery.in_use(21) == []


def test_nobody_is_listed_while_the_provider_has_room():
    recovery, api, _ = build()
    api.busy = 2
    recovery.tick(0)
    assert recovery.in_use(0) == []


def _listening(watching: int = 1) -> tuple[Recovery, FakeApi, list[list[InUse]], list[str]]:
    api, lines, heard = FakeApi(), [], []
    recovery = Recovery(api, SLATE_URL, lambda: watching, lines.append, on_in_use=heard.append)
    return recovery, api, heard, lines


def test_the_channels_in_use_are_reported_after_every_check():
    recovery, api, heard, _ = _listening()
    api.busy = 3
    recovery.tick(0)
    api.busy = 2
    recovery.tick(30)
    assert [len(channels) for channels in heard] == [3, 0]


def test_the_channels_in_use_are_not_reported_while_the_api_is_down():
    recovery, api, heard, _ = _listening()
    api.status_fails = True
    recovery.tick(0)
    assert heard == []


def test_a_failing_caption_does_not_stop_a_channel_from_going_back():
    api, lines = FakeApi(), []

    def broken(channels: list[InUse]) -> None:
        raise OSError("disk full")

    recovery = Recovery(api, SLATE_URL, lambda: 1, lines.append, on_in_use=broken)
    api.put_on_slate(WEB3)
    run(recovery, 0, 40)
    assert api.changes == [(WEB3, 2262)]
    assert sum("could not update the channels in use" in line for line in lines) == 1


def test_viewers_of_either_card_count_as_watching_the_fallback(monkeypatch):
    plain, full = Broadcaster(["ffmpeg"]), Broadcaster(["ffmpeg"])
    monkeypatch.setattr(plain, "subscriber_count", lambda: 0)
    monkeypatch.setattr(full, "subscriber_count", lambda: 2)
    try:
        recovery = build_recovery(SLATE_URL, "key", plain, full)
        assert recovery is not None
        assert recovery._watching() == 2
    finally:
        plain.close()
        full.close()
