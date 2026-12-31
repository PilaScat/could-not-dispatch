# Could Not Dispatch — working notes

Decisions, traps and the release routine. What the plugin does for a user is in the
[README](../README.md).

## Decisions

- **One custom stream per channel.** Dispatcharr keeps the M3U profile a session holds under
  `stream_profile:<stream_id>`, per stream, not per channel. With one shared fallback stream a
  channel sent back from the card could take a provider connection without counting it: a
  provider limited to 3 connections served 4 streams (0.3.0). Dispatcharr counts every custom
  stream as a HDHomeRun tuner, so the advertised tuner count grows by one per channel.
- **The slate is a detached process** serving `http://127.0.0.1:<port>/slate.ts`, not a view
  inside Dispatcharr.
- **A leader-elected service keeps it running** (0.8.0). On Dispatcharr 0.34.0 actions and
  event hooks run in a Celery worker, where the old `restart` bound to `channel_start` always
  skipped, so the card never came back after a reload or a restart. `on_leader_acquired` starts
  one service, which checks every 10 s and starts the server with the arguments of the last
  Apply, rebuilt from its `signature` in `state.json`: the service neither downloads nor probes
  the card, which stays with Apply, now in Celery. The API key comes from
  `context["get_settings"]()`. A state without a signature asks for an Apply. A problem is
  logged as a WARNING once per reason, again after a successful start, and retried after 60 s.
  Losing the leadership does not stop the server, so the next leader adopts it; `stop()` kills
  it on reload, disable and delete, and `remove` empties the state. A service whose
  `plugin.json` on disk is newer than its own code starts nothing.
- **The Dispatcharr URL is a setting** (`api_url`, 0.9.0, PilaScat/gluetun-rotate#3), with the
  same id, label and default as in Underfed and Gluetun Rotate. Dispatcharr listens on
  `DISPATCHARR_PORT` inside its container, 9191 unless changed. It is part of the `signature`,
  so an Apply with another URL starts the server again; a signature from before 0.9.0 has none
  and gets the default.
- **The server starts with `os.posix_spawn`** (0.8.0): the leader can be a uWSGI worker with
  gevent's `patch_all()`, where `fork()` can hang in gevent's atfork handler.
  `POSIX_SPAWN_CLOSEFROM` from 3 keeps uWSGI's sockets out of the server, and `PYTHONSAFEPATH`
  replaces the `cwd` that `posix_spawn` cannot set. A zombie (`Z` in `/proc/<pid>/stat`) counts
  as gone.
- **Manifest version 1** (0.8.0) declares `persistent_service`, `subprocess`,
  `outbound_network`, `network_listener` (the server, and the port check) and `proxy_internals`
  (the source check); the registry derives the minimum Dispatcharr 0.34.0 from it. The
  channels in use get a section, and the size, frame rate, bitrate and port a collapsed Advanced
  one.
- **A fallback started by an older version is replaced** (0.7.5). An install from the hub does
  not stop the plugin's processes, and with the state kept in the data folder the old one was
  found running and left. The start records `version` with `version_token`, the token of that
  process: a version counts only while the token matches, since `remember` merges and code that
  does not know the field would leave it beside a new pid. The supervisor replaces a process
  whose version is missing or older, never one that is newer, or a process still on the old code
  would replace it back. It reads the state again before starting, so a process another one
  just started stays; the replacement is logged at INFO. Apply with unchanged
  settings keeps the process only if it is not older. `state.is_older` and
  `state.started_version` are copied in Gluetun Rotate and Underfed.
- **The fallback stays last and off excluded channels.** Apply and Cover new channels detach it
  from channels excluded since, and move it back to the end where a stream was added after it.
- **Sending a channel back** uses `POST /proxy/ts/change_stream/<uuid>` after 30 s on the card,
  then after 1, 2 and 5 minutes, then every 5 minutes (0.5.0; 120 s, 4, 8 and 15 minutes
  before). A channel on the card is recognised by its URL: the slate URL
  alone or with `?channel=<uuid>` and nothing else, so the bench's `?bench=a` stays a provider
  stream.
- **A timed return checks the streams first** (0.7.3, issue #4). A try on a dead source left
  the viewer 9.5 s without data per silent stream, and with the `FFmpeg` profile a timestamp
  jump that stalls Jellyfin. The server asks the plugin's hidden `check_sources` action, which
  runs inside Dispatcharr because only there the URL (profile transform, XC credentials) and
  the user agent are known: it uses `_resolve_live_stream_url`, private, so if Dispatcharr
  renames it the action fails and channels go back unchecked, logged once. Streams are opened
  in chain order, on the first profile with room, and closed at the first bytes; the channel
  goes to the first that answers. While open, a stream holds a slot taken with Dispatcharr's
  `reserve_profile_slot` and given back with `release_profile_slot`, so nobody else takes the
  last connection meanwhile; a profile with `max_streams` 0 is neither reserved nor released,
  since Dispatcharr counts nothing on it. A worker killed during a check leaves its slot taken.
  A stream on a full account, or whose slot is gone by the time of the reservation, is skipped;
  if nothing else answers the channel sends nothing and counts no try, but waits, polled every
  2 s, until one of its accounts has room, and is checked then (chosen by the operator on 5
  November 2026). A stream not over HTTP is left to Dispatcharr unchecked, and so is one past a
  30 s budget, since the recovery loop waits for the answer. A provider that still counts the
  closed connection could refuse the switch right after. A return as a connection frees up for
  a channel that reached the card with the provider full is not checked: its streams did not
  fail.
- **A second card for a full provider** (0.6.0, issue #1, chosen by the operator on 24 October
  2026: two cards, not the three asked for). Each fallback stream points at
  `slate.ts?channel=<uuid>`, so the server knows the channel at connect time and serves the
  second encoder when every source of the chain, cards left out, belongs to an account full in
  the last 20 s (`Recovery.crowded`). The cards are recognised in the catalogue by their URL,
  since they sit on the `custom` account, which has no limit and would never read as full. A
  broken link and a passing outage cannot be told apart: Dispatcharr does not tell a plugin
  why each stream failed. A provider that fills up less than one poll (10 s) before the
  failover is not seen yet, and the channel gets the usual card.
- **A full account is judged without the channel asking for the card** (0.7.1). Each
  observation of a full account keeps the channels holding it, and `crowded(uuid)` leaves the
  asker out. On 28 October 2026 an offline channel sent back as a connection freed up held the
  third connection while it walked its four dead sources, the check saw the account full, and
  15 s later it fell back onto the card for a full provider with a connection free. A channel
  back on the card within 30 s of a `change_stream` (`Episode.sent_at`, either kind) has failed
  its sources and gets the usual card even if others filled the provider meanwhile. The first
  arrival of an offline channel on a provider full of others still gets the full card: its
  sources were never tried. The same holds for the return: a channel that filled the account
  itself is not taken for one waiting for a connection, so it waits 30 s instead of being sent
  back to its dead sources the moment it leaves them (bench of 28 October: 0 s before). `in_use`
  still counts every channel holding a connection.
- **A third card for a channel with no stream of its own** (0.9.0, issue #6: event channels
  that get a stream only around game time). `Recovery.empty(uuid)` holds when the channel is in
  the catalogue and every stream of its chain is a card; a channel not in it yet gets the usual
  card. `card_for` checks it before the full provider, which a chain without sources never
  reaches anyway. While such a channel is watched it counts as unknown, so the catalogue is read
  again at most every 30 s instead of every 15 minutes, and a channel with no stream besides the
  fallback counts no try: the wait stays at 30 s, the log says it once per episode, and a stream
  added later is reached within about a minute. A channel whose first stream is less than 15
  minutes old still gets this card if that stream fails, until the next read.
- **The channels in use are written by `drawtext` from a file** (0.7.0, off by default,
  asked by the operator on 28 October 2026). The recovery loop already reads
  `/proxy/ts/status` every 2-10 s, so after each check it writes the channels on the
  profiles of accounts full in the last 20 s to `in-use.txt` in the data folder, through a
  `.part` and `os.replace`, as `drawtext` with `reload=1` needs; the encoder never restarts. The file
  carries only names, no heading: the picture says what the list is, in its own language.
  Names come from the catalogue's `effective_name`, never from `channel_name` of the status,
  which is at times the stream's name. The programme comes from
  `POST /api/epg/current-programs/`, asked only while an account is full, only for channels
  without a programme still on, with a 2 s timeout and a minute before trying again after an
  error, so a slow guide costs at most 2 s once a minute. A failure inside the caption is
  logged once and never leaves `tick`. Size, spacing and colour are fixed, set on the
  operator's 1080p card and scaled to the encoder's height; the height of the first line is a
  setting since 0.7.1, 58.5% by default.
- **A late listener starts on a video picture.** The head start begins at the last PAT before
  a packet that both carries the random-access flag and opens a video PES. ffmpeg's muxer sets
  the flag on every AAC packet too, and up to 0.4.0 an audio packet could open the head start:
  the client got up to a second of pictures without SPS/PPS, and Plezy gave up on 12 of 13
  cards on 6 October 2026. A head start is only taken from a running encoder: after an idle
  stop the buffer belongs to the previous run, whose timestamps run ahead of the new one.
- **A full provider is remembered, not observed at the moment of the fallback** (0.4.0). With
  `channel_shutdown_delay` at 0 the channel a viewer left frees its connection within a couple
  of seconds, so by the next poll the provider may have room again. The status is therefore
  read every 10 s even with nobody on the card, and a channel whose first stream's account was
  full in the last 20 s goes back as soon as there is room. The usage per profile comes from
  `/proxy/ts/status` (channels not on the card), the limits from `/api/m3u/accounts/`; a profile
  with `max_streams` 0 has no limit.
- **The catalog is read every 15 minutes** (chains, accounts), and at once, at most every 30 s,
  when a channel on the card is not in it: a channel created after the last read still gets its
  return (0.4.0).
- **The card runs at 25 fps by default** (0.4.0): Jellyfin takes a transcode's frame rate from
  its first input, so a session that began on a 5 fps card stayed at 5 fps after going back to
  the provider. Saved settings keep their stored value.
- **A picture enters at 5 fps and the threads are fixed** (0.7.2, issue #4: 1 CPU limit on
  Kubernetes, card at the limit). `-loop 1` used to read, decode and scale the file at the full
  25 fps, and ffmpeg sized its threads on the cores it sees, which in a pod are the node's: 119
  threads on 16 cores. Now `-framerate 5`, `-threads 1` on the decoder, `-filter_threads 1` and
  `-threads 2` on x264. Under `docker run --cpus=1`, 1080p PNG: 0.73 → 0.37 core, 910 → 291 MB,
  first megabyte 4.50 → 1.30 s, PSNR on a quadrant 66.76 → 66.94 dB. Not 1 fps, though it saves
  0.05 core more: all 25 frames of each second then reach x264 together, the output comes in
  blocks with gaps up to 0.85 s, against 0.19 s at 5 fps, and they hit the CPU quota, 124 ms/s
  of throttling against 0. Looping a pre-encoded file with `-c copy` costs about 0 CPU, but
  needs a cache, a loop length aligned to AAC frames and a new check of the seam on every
  client, and the card with `drawtext` would still encode: left out unless this is not enough.
- **The encode is built to start fast.** Dispatcharr buffers four 256 KB chunks before it sends
  a client anything, and a still picture would trickle out at some 15 kbit/s: the card is a true
  CBR padded with H.264 filler (`nal-hrd=cbr:filler=1`), which lives inside the video and
  survives the `-c copy` of the `FFmpeg` profile, where TS null packets would be dropped.
  `-readrate_initial_burst` is sized to cover that megabyte and the lookahead. Inside the image,
  unconstrained: the megabyte 0.27 s after a cold connection at 720p, 0.52 s at 1080p, 0.02 s
  joining a running encoder.
- **Dark gradients set the encoder options.** No `stillimage` tune, which weakens deblocking,
  and a 4 s VBV buffer instead of 1 s: on the dark quadrant of a 1080p card 61.4 dB at 2000
  kbit/s against 56.1, 65.5 against 61.8 at 4000. No `zerolatency` either: it drops the
  lookahead and the picture pulses, a spread of 8.2 dB across frames against 2.6 and a worst
  frame of 57.9 against 63.1. With the lookahead 2000 beats 4000 without it, hence the default.
- **State lives in a data folder outside the plugin folder** (0.7.4, issue #5), never in the
  plugin settings: saving the settings replaces the whole object. An update replaces the plugin
  folder, `.runtime/` included. The folder is `context["data_dir"]` when Dispatcharr gives it
  (0.34.0, `_data/<slug>` from the hub, `_data/<key>` by hand), else
  `/data/plugins/_data/could-not-dispatch`, the hub's path. It holds `state.json`,
  `fallback.log`, `in-use.txt` and the `media/` cache. `state.migrate` moves an old `.runtime/`
  (or the fallback folder) there on the first `run` or `stop`, only into a missing or empty
  folder; the same function is copied in Gluetun Rotate and Underfed. Nothing removes it on
  delete: on 0.34.0 Dispatcharr asks the user. Whether the fallback is applied is also read from
  the channels: one carrying the stream counts, so the first update to 0.7.4, which still loses
  `.runtime/`, brings the card back. The supervisor asks the database only when the fallback
  is not running, and closes the connection after each round.

## Traps

- Dispatcharr passes `params` to `run()` and never puts them in `context`. An action started by
  an event gets `{"event": ..., "payload": ...}`; a button gets `{}`.
- Only the events in `apps/connect/models.py:SUPPORTED_EVENTS` reach a plugin: 20 in 0.32.0
  and 0.34.0. `tests/test_plugin_contract.py` keeps that list.
- From 0.34.0 every action, by hand or from an event, runs in a Celery worker of the `plugins`
  queue, not in the web process. The server's call of `check_sources` through
  `POST …/run/` waits for that worker, up to 55 s on Dispatcharr's side.
- From 0.34.0 Dispatcharr wraps `socket`, `subprocess`, `threading`, `requests`,
  `urllib.request` and `http.client` in every plugin module, manifest version 0 included. The
  socket proxy has no `__enter__`, so `with socket.socket()` raised `TypeError` in
  `port_is_free` and Apply failed (0.8.0 closes the socket by hand). A replacement of
  `subprocess.Popen` is a function, not a class. A grep on 17 November 2026 found no other such
  use in the code that runs inside Dispatcharr; the server is a process of its own and is not
  wrapped.
- From Dispatcharr 0.31.0 a profile URL transform that does not match fails closed. The
  `custom` account's default profile must keep `^(.*)$` → `$1`, or the slate cannot start.
- Importing a zip with `overwrite=true` replaces the plugin folder: a `media_source` kept inside
  it is lost, the data folder is not. The new code only runs after a reload;
  `POST /api/plugins/plugins/could_not_dispatch/reload/` (0.34.0) reloads this plugin only, its
  `stop()` kills the server and the supervisor of the new code starts it again, without an Apply.
- `/api/channels/channels/` leaves out channels hidden from the output unless asked with
  `visibility_filter=all`: up to 0.5.1 such a channel never went back to the provider, and the
  first bench of 0.6.0, on hidden channels, gave them the usual card.
- On an auto-created channel `name` is the provider's raw name (`DAZN WEB 4 FULL HD`); the
  name the operator gave it is in `override.name`, and `effective_name` resolves both.
  `/api/channels/channels/` ignores a `uuid` filter and returns the whole list.
- `/api/epg/current-programs/` asked by `channel_uuids` reads only the database: a channel
  whose guide is still being parsed, or comes from a dummy source, is simply missing.
- Dispatcharr fetches the card through the channel's stream profile, like any source: a profile
  that cannot start (a wrapper script saved with CRLF endings, or one that never exits on a
  refused source) keeps the channel off the card too.
- A source change sends timestamps backwards with the `FFmpeg` and `Proxy` stream profiles, and
  Jellyfin's HLS remux (`-copyts`) then stops cutting segments: issue #4, a player stuck after a
  try on a dead source. On 31 October 2026, with Jellyfin's flags over 130 s and two tries, 13
  segments on `FFmpeg` and 19 on `Proxy`, against 44-46 with no try and 49 on reservoarr, whose
  `-output_ts_offset` only ever jumps forwards, set per channel with `RESV_TS_CHANNEL={channelId}`.
  Each silent source also leaves the viewer 9.5 s without data, a refusing one about 1.5 s.
  Image and video behave alike. Reported upstream as Dispatcharr#1946.
- Dispatcharr rotates the alternates from the current stream and wraps around: if a channel's
  first stream was unavailable at connect time, the rotation can reach the card before the
  streams sitting before the current one. Only with M3U profiles at capacity, one retry.
- On Windows the `posix_only` and `proc_fs_only` tests are skipped and `mypy .` reports
  `os.WNOHANG`; `mypy --platform linux .` is clean. The CI on Linux is the reference.

## Checking the connection count

Redo this after any change to the way a channel goes back to the provider. It uses no provider
connection: an `STD` M3U account uploaded from a file (`POST /api/m3u/accounts/` with the file,
`max_streams` 1, then enable its group and refresh), whose streams point at the card with a
different query (`http://127.0.0.1:9721/slate.ts?bench=a`: no `channel`, so the usual card).
Three channels `[test stream, card]`: A takes the slot, B and C fall on the card, A leaves.
With a card set for a full provider, B and C get that one: a second ffmpeg on that file starts
when B connects. A channel just created is not in the catalogue yet, so its first arrival gets the
usual card: connect B once for about 10 s, leave, wait 35 s, and only then start the bench. A new
account also gets the existing `Default Group`: delete only the group the bench created.
After 120 s `/proxy/ts/status` must show one channel on that profile, and the other still on
the card; with the shared card of 0.2.1 there were two. Since 0.4.0 the other one does not
even try while the provider is full, so there is no `No profiles available with connection
capacity` in the log (25 October 2026: B back 5 s after A left, C on the card). Afterwards delete the channels, the account, its group, and the uploaded file in
`/data/uploads/m3us/`, which deleting the account leaves behind.

## The README cards

`docs/images/card-*.png` come from `scripts/readme_cards.py`, run inside the Dispatcharr
container with the installed plugin on the path (`docker exec -i -e
PYTHONPATH=/data/plugins/could_not_dispatch <container> /dispatcharrpy/bin/python - <out dir> <
scripts/readme_cards.py`), so the heading uses the container's Sans and the lines the plugin's
own `caption_filter`, with invented channel names. The README links them at the tag on
`raw.githubusercontent.com`, since the registry copies the README without `docs/`; they are not
in the zip.

## Release

1. Version in `plugin.json`, `could_not_dispatch/constants.py` and `pyproject.toml`.
2. A `CHANGELOG.md` section, written before the tag.
3. `python scripts/build_zip.py`, then an annotated tag `vX.Y.Z` named `Could Not Dispatch X.Y.Z`.
4. A GitHub Release with the CHANGELOG text, the list of commits it contains, and the zip.
5. Publishing the Release starts `.github/workflows/registry-pr.yml`, which opens the PR to
   `Dispatcharr/Plugins` from the `PilaScat/Plugins` fork: the version and the description of
   `plugin.json` in `plugins/could-not-dispatch/plugin.json`, with its `manifest_version`, which
   the registry wants equal to the zip's, the README next to it when it changed, and the
   CHANGELOG section as the description. It needs the `REGISTRY_PR_TOKEN` secret, a classic PAT
   of PilaScat with `public_repo` only; it can be rerun by hand with the tag. The registry
   installs the zip at `source_url`, so a README change reaches users only with a new version.
