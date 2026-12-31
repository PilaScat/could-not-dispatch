# Changelog

## 0.9.0 — 2026-12-31

- **The Dispatcharr URL is a setting** (PilaScat/gluetun-rotate#3). The plugin always called
  Dispatcharr on port 9191: with one listening on another port, channels stayed on the card and
  the card for a full provider was never shown. The new **Dispatcharr URL** setting, under
  Advanced, is `http://127.0.0.1:9191` by default; nothing changes for installs that keep it.

## 0.8.0 — 2026-11-17

- **Apply works on Dispatcharr 0.34.0.** That version wraps the network calls of plugins, and
  the port check failed with a `TypeError`, so the card never started.
- **Needs Dispatcharr 0.34.0.** That version runs plugin actions in a background worker, where
  the restart that ran when a channel started never started the card: after a reload or a
  restart of Dispatcharr it stayed down until Apply was pressed. A background service that
  Dispatcharr runs on one of its processes now keeps the card running: it starts with
  Dispatcharr and comes back by itself within about half a minute of a restart, a reload or an
  update, with the settings of the last Apply and without reading the card again. The Restart
  fallback action is gone. On older versions of Dispatcharr the Plugin Hub keeps offering
  0.7.5.
- **Dispatcharr asks you to approve what the plugin does** when you update or enable it: a
  background service, a local server, a process of its own, HTTP calls and the live proxy
  internals used to check sources. Declining disables the plugin.
- The settings for the channels in use have a section of their own, and the size, frame rate,
  bitrate and port a collapsed Advanced one.
- The server no longer inherits Dispatcharr's open files and sockets, and one that has ended is
  no longer taken for a running one.

## 0.7.5 — 2026-11-09

- **A card left running by an update is replaced.** An install from the Plugin Hub does not
  stop the plugin's card, so after an update the old one kept running the old code until Apply
  was pressed, and an Apply with unchanged settings kept it too. The card now records the
  version that started it: the first channel that starts after an update, or an Apply, replaces
  one started by an older version. A viewer on the card at that moment sees it start again.
- **A card that cannot start again is logged.** When the image or video cannot be read, for
  example because the file is gone, `dispatcharr.log` gets a warning with the reason, once per
  reason, instead of nothing.
- The README says to keep the card outside `/data/plugins/could_not_dispatch/`, which an update
  replaces.

## 0.7.4 — 2026-11-09

- **The card comes back after an update** (PilaScat/could-not-dispatch#5). An update from the
  Plugin Hub replaces the plugin folder, and with it the file that recorded that the fallback
  was applied. The card then never started again with a channel, and channels created later
  were not covered, while the channels still carried its stream: viewers got an error where
  the card should be. The plugin now also counts the fallback as applied when a channel carries
  its stream, so the card starts again with the next channel, this update included.
- **The plugin's state lives outside the plugin folder**, in
  `/data/plugins/_data/could-not-dispatch`, or in the folder Dispatcharr gives plugins from
  0.34.0. Later updates keep it, with the log, a card downloaded from a link and the channels in
  use. An older `.runtime` folder is moved there by itself.

## 0.7.3 — 2026-11-05

- **A channel goes back from the card only to a stream that answers**
  (PilaScat/could-not-dispatch#4). The plugin used to send the channel to its first stream
  unchecked: when that stream was still dead, Dispatcharr tried it while the viewer waited, and
  each try restarted the timestamps, which stalls Jellyfin's HLS remux. The plugin now opens
  the channel's streams in order and sends it to the first that sends data; when none does,
  the viewer stays on the card undisturbed. Each stream gets Dispatcharr's Stream Startup
  Timeout, 30 seconds in all, and holds a provider connection while it is checked, so nobody
  takes the last one meanwhile. Streams on accounts at their limit are skipped, and when all
  are the channel waits for a free connection without counting a try. On a bench with two
  tries in 130 seconds, Jellyfin cut 46 segments with `FFmpeg` instead of 13, and 45 with
  `Proxy` instead of 19. When the check cannot run, channels go back unchecked as before, and
  the log says so once.
- A switch to a stream that works can still stall Jellyfin with the `FFmpeg` profile
  (Dispatcharr/Dispatcharr#1946). The README points to a Reservoarr profile that keeps the
  timestamps going forwards.
- The README is shorter and shows both cards. The API key's help says when a channel goes back:
  after 30 seconds, then at longer intervals.

## 0.7.2 — 2026-10-31

- **The card uses much less CPU and memory** (PilaScat/could-not-dispatch#4). A still picture was read, decoded and
  scaled at the card's full frame rate, and `ffmpeg` sized its threads on every core it could
  see, which in a container limited to one CPU are all the host's. A picture now enters at
  5 fps, while the stream still leaves at the frame rate you set, and the threads are fixed.
  Limited to 1 CPU, a 1080p picture went from 0.73 to 0.37 core and from 910 to 291 MB, a 720p
  picture from 0.55 to 0.18 core and from 558 to 183 MB, and an 8-second 1080p video from 901 to
  287 MB with almost the same CPU. The first megabyte of a 1080p picture arrives in 1.30 s
  rather than 4.50 s. The card with the channels in use gets the same saving, and its text is
  read five times a second instead of on every frame.

## 0.7.1 — 2026-10-28

- **An offline channel no longer gets the card for a full provider when a connection is
  free.** A channel trying its dead sources holds a provider connection itself, so the plugin
  could see the provider full because of it, and when the channel fell back it got the card
  saying every connection is in use. A full provider is now judged without the channel that
  asks, and a channel back on the card within 30 seconds of being sent back to its stream gets
  the usual card, since its sources were just tried and failed. The same channel is no longer
  sent straight back to its dead sources as if waiting for a connection: it waits the usual
  30 seconds. The log now says `<channel> gets the card for a full provider` each time that
  card is given.
- **Height of the channels in use (%)**: where the lines start, from the top of the picture,
  between 0 and 95. 58.5 by default, where they were in 0.7.0.

## 0.7.0 — 2026-10-28

- **The card for a full provider can say which channels hold the connections.** With
  **Show the channels in use** on, off by default, that card gets one centred line for each
  channel on an account that was full in the last 20 seconds: the channel's name and, when
  Dispatcharr's guide has one, the programme on now, left out when it only repeats the name.
  The lines start at 58.5% of the picture's height, so the picture should leave that part
  empty. The list is rewritten after every check, 2 to 10 seconds, and the encoder reads it
  on every frame without restarting. The guide is asked only while an account is full, with a
  two-second timeout; when it does not answer the lines keep the names alone. It needs an
  `ffmpeg` whose `drawtext` has `text_align`, as the Dispatcharr image has.
- **Font for the channels in use**: a `.ttf`, `.otf` or `.ttc` file inside the data volume
  for those lines. Empty uses the container's sans-serif font.

## 0.6.0 — 2026-10-25

- **A second card for a channel that reached the fallback because the provider was full.**
  With **Image or video when the provider is full** set and an API key, a channel whose every
  source belongs to a provider account that was at its connection limit in the last 20 seconds
  gets that card, so it can say that every connection is in use; every other channel gets the
  usual one. Each fallback stream now points at the card with its channel,
  `slate.ts?channel=<uuid>`, rewritten by the next Apply or Cover new channels. Only these two
  cases are told apart: Dispatcharr does not tell a plugin why each stream failed, so a broken
  link and a passing outage look the same
  ([#1](https://github.com/PilaScat/could-not-dispatch/issues/1), from
  [@ckegels](https://github.com/ckegels)).
- A channel hidden from the output now goes back to its first stream like any other. The
  Dispatcharr channel list leaves hidden channels out unless asked, so such a channel stayed on
  the card until someone tuned away.

## 0.5.1 — 2026-10-24

- The card starts on FFmpeg older than 6.1, which has no `-readrate_initial_burst`: Ubuntu
  22.04 ships 4.4 and Debian 12 ships 5.1, and on a native install the encoder exited at once
  and every channel sent to the card froze for 20 seconds. The server asks ffmpeg once whether
  it has the option and otherwise paces with `-re`, a few seconds slower to the first picture.
  Thanks to [@MrBoyd23](https://github.com/MrBoyd23), who found it and wrote the fix (#2, #3).

## 0.5.0 — 2026-10-07

- The card starts on a picture. A viewer who reached the card while it was already playing
  got a head start that could begin on an audio packet, because ffmpeg marks every AAC packet
  for random access as well as the video keyframes: up to a second of pictures arrived
  without the SPS/PPS needed to decode them. On 6 October 2026 a Plezy client on Android TV
  gave up on 12 of the 13 cards it was sent, 1 to 4 seconds after opening them. The head start
  now begins at the last PAT before a keyframe that opens a video PES; on three cuts of the
  real card the first video packet is a keyframe and no frame lacks its PPS, against 24, 24
  and 5 before.
- A viewer who reaches the card after it stopped for lack of viewers no longer gets the bytes
  of the previous run. Their timestamps ran ahead of the new run, which starts again from
  zero, and the stream jumped backwards a few seconds in.
- A channel goes back to its first stream after 30 seconds on the card instead of two
  minutes, then after 1, 2 and 5 minutes, and every 5 minutes after that (it was 4, 8 and
  15 minutes). A return made for a freed connection that lands on the card again within
  30 seconds counts as a failure.

## 0.4.0 — 2026-09-14

- A channel that lands on the fallback because the provider has no free connection goes back
  to its first stream as soon as a connection frees up, instead of after two minutes. That is
  what a viewer gets when switching channels with every connection in use: the new channel
  finds no room, falls to the card, and used to stay there for two minutes after the old one
  had closed. Measured with 30 simulated viewers on a provider limited to 3 connections, every
  collective channel change left the three new channels on the card for 120 to 130 s. The
  fallback now reads the connections in use per M3U profile every ten seconds, remembers a
  full provider for 20 seconds, and while such a channel waits it checks every two seconds. A
  refusal for capacity does not count as a try; a channel that lands on the card again within
  two minutes of such a return waits like any other.
- The fallback runs at 25 frames per second by default, up from 5. Jellyfin sets the frame
  rate of a transcode from the start of the stream, so a viewer who started a channel on the
  card went on at 5 frames per second after the channel was back on its stream: 938 frames
  in three minutes, measured. The bitrate is unchanged, so the file size and the average
  picture quality stay the same (60.3 dB on the dark card at 2000 kbit/s); the one encode
  shared by every viewer on the card costs about a third of a core more. The default only
  reaches installations that never saved their settings: saved settings keep the 5 they
  stored, so set Frames per second to 25 and press Apply.
- A registry workflow opens the version bump PR on `Dispatcharr/Plugins` when a release is
  published.

## 0.3.3 — 2026-09-14

- Remove fallback says it deletes the fallback streams, plural: every channel has had its
  own since 0.3.0.
- The README links to the licence and to `docs/MEMORY.md` by full address, so they also work
  in the copy the plugin registry keeps.

## 0.3.2 — 2026-09-14

- Apply and Cover new channels now take the fallback off channels excluded since it was
  attached, freeing their streams, and move it back to the end of a channel where a stream
  was added after it. Before, a stream added later sat after the fallback, where the
  failover never reaches it, and an exclusion only held for channels not yet covered.
- The contract tests run the plugin's actions against a temporary runtime folder instead of
  the checkout. Tests, types, lint and build run in CI; `docs/MEMORY.md` holds the
  decisions, the deployment traps and the release routine.

## 0.3.1 — 2026-09-14

- Cover new channels, pressed by hand, covers channels again while Cover new channels
  automatically is off. Only the run started by an M3U refresh is skipped; before, the
  button was skipped too, because the check looked for the action's params where
  Dispatcharr never puts them.
- Checked against Dispatcharr 0.31.0: nothing the plugin relies on changed.

## 0.3.0 — 2026-09-13

- Each channel gets a fallback stream of its own instead of sharing one. Dispatcharr
  records which M3U profile a session holds under the stream, so with one shared stream a
  channel sent back from the card could take a provider connection without counting it,
  or free one another channel still held: a provider limited to 3 connections served 4
  streams at once. Apply and Cover new channels move existing channels to their own
  stream in place, keeping its position in the order.
- Channels on the card are recognised by the fallback URL, so sending them back no longer
  needs a stream id.
- The HDHomeRun tuner count Dispatcharr advertises now grows by one per covered channel,
  since Dispatcharr counts every custom stream as a tuner.
- Disabling or deleting the plugin, and Remove fallback, delete the fallback streams as
  well as detaching them.

## 0.2.1 — 2026-09-13

- The plugin description now says what 0.2.0 added: with an API key, a channel left on
  the fallback is sent back to its first stream.

## 0.2.0 — 2026-09-13

- With a Dispatcharr API key, sends a channel left on the fallback back to its first
  stream. Dispatcharr never leaves the fallback by itself, so a channel whose provider
  came back within minutes stayed on the card for hours while anyone held it.
- The first try comes after two minutes on the card, then 4, 8 and 15 minutes apart while
  the stream keeps failing; the wait starts over once the channel has held a real stream
  for 15 minutes.
- Asks Dispatcharr nothing while nobody watches the card. Without a key, nothing changes.

## 0.1.0 — 2026-08-10

First release.

- Plays a looping image or video when every real stream on a channel has failed.
- Reads the picture from a path inside the data volume or from an `http(s)` link, which is
  downloaded and cached; a failed download falls back to the cached copy.
- Attaches the fallback last in each channel's stream order, so Dispatcharr reaches it
  only after every real stream has failed.
- Excludes channels by group name, channel number, or channel name.
- Covers channels added by an M3U refresh, and restarts the fallback by itself when a
  channel starts.
- Serves one MPEG-TS encode to every viewer at once. The encoder starts on the first
  viewer and stops fifteen seconds after the last one leaves.
- Encodes at a constant bitrate with H.264 filler data, so the card fills Dispatcharr's
  one-megabyte start buffer in a fraction of a second rather than minutes, and survives
  the remux the default `ffmpeg` stream profile performs.
- Matches the picture's own resolution by default, up to 1920x1080.
- Encodes dark gradients without banding and without pulsing between clear and banded: no
  `-tune`, and a four-second VBV buffer.
- Reclaims its port from a fallback left behind by an earlier run, so Apply recovers on
  its own instead of reporting the port as taken.
