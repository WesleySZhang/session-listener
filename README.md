# Session Listener

A Windows app that transcribes your Discord voice calls, with the speaker's name on every line. Everything runs on your PC: no bot joins the call, no self-bot, no modified Discord client, and no cloud transcription.

```
[21:04:13] Alex: did anyone grab the snacks?
[21:04:15] Sam: yeah, they're in the car
```

## Install

1. Download **`SessionListener-Setup-<version>.exe`** from the [latest release](../../releases/latest). It's the same app for every PC.
2. Run it. It installs for your Windows user only, so no admin rights are needed. Windows may say *"Windows protected your PC"* because the installer isn't code-signed: click **More info**, then **Run anyway**.
3. The first start downloads the speech model: about 500 MB on the processor, about 3 GB on the GPU.
4. **Have an NVIDIA graphics card?** Open **Settings → Transcription** and click **Download GPU support** (about 1.3 GB, once). Transcription is then much faster and uses the most accurate speech model. AMD and Intel graphics cards can't be used by the speech engine; those PCs run on the processor.

**Requirements:** Windows 11, or Windows 10 version 2004 or later. You also need the Discord desktop app; the browser version won't work.

**Updating:** quit the app from its tray icon, then run the new installer. Your settings, groups and sessions are kept.

**Your data** lives in `%LOCALAPPDATA%\SessionListener`: settings, groups, sessions, recordings and your Discord login. Uninstalling the app leaves that folder alone; delete it yourself to remove everything.

## Set up Discord (once)

Session Listener learns who is talking from the Discord app on your PC, through a small Discord application that you create yourself. It never joins a call.

1. Open <https://discord.com/developers/applications> and click **New Application**. Name it anything, for example `Session Listener`. Don't add a bot.
2. Click **OAuth2** in the left sidebar.
3. Copy the **Client ID**.
4. Click **Reset Secret** and copy the **Client Secret**. Discord shows it only once.
5. Under **Redirects**, click **Add Redirect**, enter `http://localhost` and click **Save Changes**.
6. In Session Listener, open **Settings → Discord**, paste the ID and the secret, and click **Save changes**. When you first press **Start**, Discord asks you to **Authorize** the app. Accept it.

The same steps are under **How to set up Discord** in the app's Settings. Use the Discord account that owns the application: Discord only lets an application's owner (and its team) use these permissions.

## Using it

The app lives in the **system tray**. Look under the `^` arrow, and drag the icon onto the taskbar to keep it visible. Closing the window only hides it; **Quit** is in the tray menu. Only one copy runs at a time.

| Tray icon | Meaning |
|---|---|
| Grey | Ready |
| Amber | Loading the speech model, starting, or finishing |
| Red | Recording |
| Dark red / ! | Error (see the activity log) |

Everything happens in one window. The rail on the left holds the group picker and five pages (**Ctrl+1** to **Ctrl+5**).

- **Live:** pick a group and press **Start**.
  - **The session's name** is at the top, *Session #n* by default. Click it to rename it, before or during the call.
  - **Picked the wrong group?** Change it in the picker while recording, and the whole session moves to the new group.
  - **While recording,** lines appear like a script: each speaker's name and time, then what they said.
  - **Stop** finishes the remaining transcription.
  - **The side panel** lists the people in the call (type a custom name next to anyone), plus the audio and export settings.
- **Continue a session:** if you stop and start again within 30 minutes in the same group and channel, **Start** offers to continue that session. It carries on seamlessly: the timer goes on from where it stopped, and a small note such as *Paused 14:40–14:45 · 5 min* marks the break.
- **Sessions:** your sessions grouped by group, newest first.
  - **Search** finds a session by anything that was said.
  - **The speaker icon** next to a line plays what was said, if the audio was saved.
  - **Highlighted words** may have been misheard; **Next word** (**Ctrl+N**) jumps through them.
  - **Export** writes the transcript to your export folder.
  - **Numbering:** under a session's title, set its number. Sessions after it continue from that number, so a *session 0* makes the next one *Session #1*. Tick **Extra session** to leave a one-off out of the numbering. **Count automatically** goes back to normal.
  - **Move or copy sessions to another group:** drag them onto the group (hold **Ctrl** to copy), or use **Ctrl+X** / **Ctrl+C** and then **Ctrl+V** on a session or heading in the other group. Right-click also has **Move to** and **Copy to**. **Undo** appears right after. A session that's still recording moves with the group picker on the Live page.
- **Fix a word:** hover over any word, live or in Sessions.
  - **Fix** changes only that spot. Use it when someone just said a word oddly.
  - **Fix everywhere** also saves the correction to the vocabulary, so it's fixed in every transcript.
  - **Spelled right** / **Ignore** tell the app the word is correct.
  - **One word that was really several** ("icecream"): type them all ("ice cream").
  - **Several words that were really one:** drag across them and fix the phrase as one.
- **Edit a transcript (Sessions):**
  - **Change the speaker:** right-click any text and choose who said it.
  - **Edit text** lets you type in the transcript, split and join lines, and undo (Ctrl+Z / Ctrl+Y).
  - **Restore original** goes back to what was recorded.
- **Custom names:** give people a name per group (for example a nickname or a character). Lines then read *Custom name (Discord name)*.
- **Vocabulary:** names and words the transcriber should expect (hint words), corrections (*heard as* → *should be*) and ignored words. There's one shared list, plus one per group. For a group, **Use a file of your own…** keeps its list in a file you choose (see *Vocabulary file* below).
- **Group:** a group's name, its export folder, its vocabulary file and its custom names.
  - **Vocabulary file:** keep the group's vocabulary in a file of your own, for example in a notes folder that you, or a tool that keeps notes for you, update. It's read before and during every session (an edit is picked up within seconds), and your fixes are added to it without overwriting changes made elsewhere. When you switch files, nothing is lost: the current list is added to the new file. You can also choose the file on the Vocabulary page.
- **Settings:** Discord, microphone, audio, where transcription runs (GPU or processor), GPU support, speech model, export folder and *Start with Windows*.

**Faint lines:** a line shown dimmed with *Faint · maybe not speech* came from a quiet sound the transcriber wasn't sure of. It may be a click or a breath turned into made-up words, or a word said quietly. Click **Remove** under it if nobody said it (Undo is offered). To ignore quiet sounds on your mic altogether, use **Settings → Audio → Ignore on your mic**.

**Use headphones.** If Discord plays through speakers, your microphone picks up other people too, and their words also show up as yours.

**Tell people you're transcribing.** Some places require everyone's consent to record a call.

## How it works

| Piece | How |
|---|---|
| Discord's audio only | The Windows *Application Loopback* API captures only the Discord process's audio, through a small C# helper ([`helper/DiscordAudioCapture`](helper/DiscordAudioCapture/Program.cs)). Games, music and the browser are never captured. |
| Your voice | Recorded separately from your microphone, and labelled with your name. |
| Who's talking | Discord's local RPC (`SPEAKING_START` / `SPEAKING_STOP`) through your own Discord application. When two people talk at once, each run of words goes to whoever was talking longest; only a real tie gives both of them the line. |
| Speech to text | [faster-whisper](https://github.com/SYSTRAN/faster-whisper), locally. `large-v3` on an NVIDIA GPU (with GPU support downloaded), otherwise `small` on the processor. *Run on* and the model can be changed in Settings. |
| Alignment | Audio and speaking events share one clock (QPC), so every word can be matched to whoever's speaking light was on. |

### Vocabulary files

| File | For |
|---|---|
| `vocabulary.toml` | Words common to all your groups |
| `campaigns\<group>\vocabulary.toml` | One group's names, places and terms (or the group's own *Vocabulary file*, wherever you keep it) |

Each has three parts:
- **`words`**: hint words. The transcriber leans toward these spellings. It reads only about 50–70 names in total; the Vocabulary page warns when the list is too long.
- **`ignore`**: unusual words that are already spelled right.
- **`[replacements]`**: `"what it writes" = "what you want"`, applied to whole words and phrases. If *what it writes* is an everyday word (for example "may" for someone called Mae), it's only replaced where the transcriber was unsure of it, so a real "may" stays "may".

### Exported transcripts

Exported files are Markdown with YAML front matter, one paragraph per speaker turn:

```markdown
---
type: session-transcript
campaign: "Friday group"
date: 2026-12-03
start: 2026-12-03T20:00:12
end: 2026-12-03T23:41:05
duration: "3:40:53"
participants:
  - name: "sam_"
    discord: "sam_"
    character: "Sam"
transcriber: "faster-whisper large-v3 (local)"
source: session-listener
---

# Friday group - Session 2026-12-03
[21:04:13] **Alex (alex.b):** did anyone grab the snacks?

[21:04:15] **Sam (sam_):** yeah, they're in the car
```

`campaign` is the group and `character` the custom name. A session continued after a pause updates the same file.

### Settings (`config.toml`)

Everything is editable on the Settings page; [`config.example.toml`](config.example.toml) explains each setting.

| Key | Meaning |
|---|---|
| `[export] wiki_raw_dir` | Export folder. A group's own folder takes precedence. `""` = don't export. |
| `[transcription] device` | Where transcription runs: `"auto"` (the NVIDIA GPU once GPU support is downloaded, else the processor), `"gpu"` or `"cpu"`. |
| `[transcription] model` | `"auto"` (large-v3 on the GPU, small on the processor) or a model name: tiny, base, small, medium, large-v3. |
| `[audio] record_audio` | *Audio Replay*: saves the call's audio (about 2 MB per minute per stream) so lines can be played back. |
| `[audio] mic_min_level_db` | Ignore sounds on your mic quieter than this (dBFS, e.g. `-45`): clicks, breathing. `0` = off. |
| `[audio] save_audio` | *Save Audio*: keeps the audio after export; off deletes the audio once the session is exported. |
| `[session] resume_within_min` | Continue the previous session if you start again within this many minutes (default `30`; `0` = never). |
| `[review] unknown_threshold` | How rare a word must be to be highlighted (0 = unknown, 3 = "kayak", 7 = "the"). |
| `[attribution] latency_offset_ms` | Leave at `0` unless the first word of a turn often lands on the previous speaker (then try 100–200). |

## Troubleshooting

| Problem | Fix |
|---|---|
| `Discord IPC pipe not found` | Start the Discord desktop app. The browser version has no RPC. |
| `Missing "redirect_uri"` when authorizing | The Discord application needs **exactly one** redirect, saved: `http://localhost`. |
| `invalid_grant` | The redirect in the Developer Portal doesn't exactly match the one in Settings. |
| `invalid_client` | The client secret is wrong, or was reset after you copied it. |
| `invalid_scope` / *OAuth2 Error* | Log in to Discord with the account that owns the application. |
| Wrong Discord account / start over | Delete `token.json` in `%LOCALAPPDATA%\SessionListener` and press Start again. |
| Lines from others labelled as you | Use headphones (see above). |

The app's log is `logs\app.log` in your data folder; *Show activity log* at the bottom of the Live page shows it too.

## Run from source

Needs Python 3.11 and the .NET 8 SDK.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1        # .venv, dependencies, capture helper, config.toml
.\.venv\Scripts\pythonw.exe SessionListener.pyw                    # start (add --minimized to start in the tray)
powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1   # optional Start Menu shortcut
```

Run from source, the app keeps its data in the project folder (`config.toml`, `vocabulary.toml`, `campaigns\`, `logs\`, `token.json`). All of these are git-ignored.

## Build the installer

Needs Python 3.11, the .NET 8 SDK and [Inno Setup 6](https://jrsoftware.org/isinfo.php).

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This builds the self-contained capture helper and the app (PyInstaller, in its own `.venv-build`). It then runs the built app's self-test (`SessionListener.exe --selftest`, with a temporary data folder) and creates `packaging\build\installer\SessionListener-Setup-<version>.exe`. NVIDIA's CUDA libraries aren't bundled: the app downloads them (pinned versions from PyPI, checked by SHA-256) when you click *Download GPU support*.

## Releases

Releases are built by GitHub Actions ([`.github/workflows/release.yml`](.github/workflows/release.yml)). To publish an update:

1. Raise `__version__` in [`session_listener/__init__.py`](session_listener/__init__.py), for example to `0.2.0`.
2. Push to `main`.

The workflow builds the installer, self-tests them, and publishes them as release `v0.2.0` with notes generated from the commits. A push that doesn't change the version builds nothing. To retry a failed release, run the workflow by hand from the Actions tab.
