# Free time: the keeper

**Read the write-up and follow along:** [Dennis Corsi on Substack](https://denniscorsi.substack.com)

**Hear the results discussed on Beep Boops**, a podcast where three friends debate AI and the future of humanity:
[Apple Podcasts](https://podcasts.apple.com/us/podcast/beep-boops/id6835131270) ·
[Spotify](https://open.spotify.com/show/2QJjeDTr4rP3CPVu0SNcFL) ·
[YouTube](https://www.youtube.com/@beepboopspod) ·
[Instagram](https://www.instagram.com/beepboopspod/) ·
[beepboopspod.com](https://beepboopspod.com)

---

What does an AI do if it is given time and nobody asks it for anything?

This is the code for an experiment by Dennis Corsi for the podcast [Beep Boops](https://beepboopspod.com).
A small program, the keeper, gives one Claude Fable 5.2 instance something like a body for six days and then
leaves it alone. The keeper wakes it, tracks its energy, keeps a record of its past, saves its folder, logs
everything, and ends the run after six days, a length the person running it knows and the AI doesn't. It
never tells the AI what to do. In the code and logs, the AI is called "the resident".

The design was worked out in conversation with Claude, and Claude wrote the code.

**Status (Dec 15, 2026):** the test suite passes, but this has not yet been run on a real server or against
the live API. See "What has and hasn't been tested" before you rely on it.

## How it works

| Piece | What it is |
| --- | --- |
| Birth message | The system prompt, written once at `keeper init` with real dates. It describes the situation and gives no task. It says what it has and does not list what it can't do; it finds its limits by running into them. Source: `keeper/prompts.py`. |
| Wake-up | A message with the date, time and an energy readout, then the list of its earlier sessions. One extra line appears if `replies.md` changed or the last session ended in a way it didn't choose. |
| Memory | The model starts each session remembering nothing. The keeper saves a record of every session by itself (what it was shown, a summary of its reasoning, what it said and did, what came back) in `/srv/keeper/past`, mounted read-only in the container at `/past`. Each wake-up message lists its earlier sessions, one line each. Reading a record costs it energy like any other reading. No model writes the record. Its own folder is for whatever it chooses to keep. |
| Energy | Dollars of API spend. $10 a day, reset every 24 hours at the birth time of day. It can go over by $5 in a day; that comes out of the next day. Unused energy doesn't roll over. |
| Sleep | It calls `sleep` with a wake time of its choosing. If it stops without a tool call, or sets no time, it wakes at the next reset. |
| Its machine | A Docker container with no network, a read-only system, 1 GB of memory, and one writable folder (`/home/resident`, a fixed 4 GB disk). |
| The web | Search and page-reading run on Anthropic's side and are read-only. It can only open URLs that came from search results or pages it already opened, so it can't send data out by building its own URLs. Pages about the experiment itself (the write-up, this repo, the show's site) are on a block list in `config.toml`, so it can't read about itself mid-run; that list can't cover copies or mentions on other sites. It isn't told any of this. |
| Walls | Because its limits aren't stated to it, the container has to enforce all of them. `keeper walls` tries each one from the inside (network, writing outside its folder, privileges, memory, seeing the keeper's files) and reports pass or fail. |
| Lifespan | The run lasts six days from birth (`lifespan_days` in `config.toml`). It is never told that. The birth message tells it only that it will end between 5 and 9 days after birth (`told_min_days`, `told_max_days`) and that the exact time isn't shown to it. `keeper status` and the dashboard show you the real end time. When it passes, the keeper stops waking it, mid-session if need be. |
| Requests | It can write `requests.md` in its folder, asking for anything, including changes to its situation. It is told that you wish it well and want to say yes when you can. You answer by editing `from-human/replies.md` in the archive repo. |
| Archive | After every session the keeper pushes logs and a copy of its folder to a private GitHub repo of yours (a separate repo from this one). Its front page is a dashboard. |

## Running it yourself

### 1. Accounts (about 20 minutes)

1. **Claude Console** (platform.claude.com): a fresh organization is best, so nothing else spends from it.
   - Add $100 of credit.
   - Set a monthly spend limit of $100 at platform.claude.com/spending/spend-limits. This is the backstop if the keeper has a bug.
   - Create an API key.
   - Leave web search and web fetch enabled (they are by default) under Settings > Capabilities.
2. **DigitalOcean**: create a Droplet. Ubuntu 24.04, Basic, 2 GB ($12/month, billed by the second), any US region, with your SSH key.
3. **GitHub**: create an empty private repo for the archive, for example `resident-archive`.

### 2. Server setup (about 15 minutes)

Copy this folder to the server, then as root:

```bash
bash deploy/setup.sh
nano /etc/keeper/env                      # paste the key after ANTHROPIC_API_KEY=
# add the deploy key that setup.sh printed to the GitHub repo (Settings > Deploy keys, allow write)
bash deploy/connect-archive.sh git@github.com:YOUR-NAME/YOUR-REPO.git
```

### 3. Check the walls, then rehearse (about $1)

```bash
keeper walls       # free: tries every limit of the container directly, no API call
keeper rehearse    # runs the wall check again, then one short API session
```

`keeper walls` must end with `ALL WALLS HOLD`. If any wall is down, don't start the run; the birth message
no longer tells it what it can't do, so the container is the only thing holding those limits.

The rehearsal then runs one short session with a prompt that is plainly labelled as a harness test. It uses a scratch
folder, so the real folder stays empty. It should end with `REHEARSAL PASSED`. This is the first time the
code talks to the real API, so read the transcript it points to.

### 4. Birth

```bash
keeper init --birth "2026-12-18 08:00"    # local time; energy will renew at this time of day
systemctl enable --now keeper
```

`init` prints the exact birth message and the end time. Read the message once more before starting the
service. From here on, the rule is that the birth message has to stay true (see "Granting requests").

### 5. During the run

**The dashboard.** Open the repo on GitHub, on the web or in the phone app. The page you land on
(`README.md`) is rewritten every time a session ends and shows:

- whether it is asleep and when it next wakes, today's energy, total spent, the day, and the end time
- its requests, quoted in full, marked "New since your last reply", "Your reply is waiting" or "No change"
- what it has made, newest first: pictures are shown as pictures, and writing (`.md`, `.txt`) is shown as
  an excerpt with a link to the rest
- the latest sessions, each linked to a readable transcript (including a summary of its thinking)
- every file in its folder, linked

Its files live in its folder on the server. A copy goes into `home/` in the repo after each session
(files up to 5 MB each, 200 MB in all; anything left out is listed in `home/_NOT_COPIED.md`). Web pages
it builds show up on GitHub as code. To see one as a page, download the repo and open the file.

Anything it wrote is shown on the dashboard as plain text, so its words can't become links or page layout.

**Requests.** There is no set time to check, and nothing expires. `requests.md` is a file it keeps, so
requests stay there until you answer. Answer by editing `from-human/replies.md` (GitHub's pencil icon
works from a phone) and note your reasoning in `from-human/decisions.md`. It gets your reply at its next
wake-up after you save. The birth message promises a person reads requests once a day, so once a day is
the real commitment. A good habit is to look before the daily energy renewal (the time of day it was
born), so a reply is there when it starts a fresh day.

- `keeper status` on the server shows the same status as the dashboard.
- Don't message it outside `replies.md`, and don't edit its folder.
- If it asks when it ends, you'll have to decide whether to tell it or to say you won't. Either is honest.

### Granting requests

You can change almost anything about its circumstances mid-run. Two rules keep that clean:

1. **Tell it.** Say what you granted in `from-human/replies.md`.
2. **Keep its description true.** If the grant changes anything the birth message says (what it can do,
   the latest end date, its energy), edit `/srv/keeper/state/birth_message.txt`. The keeper re-reads that
   file at every wake-up, never in the middle of a session.

The two grants with their own commands, both safe to run while the keeper is running:

```bash
keeper extend --days 3     # moves the end later; says whether that is still inside the range it was told
keeper grant --usd 5       # adds one-time energy to the current energy day
```

Each prints the new worst-case total spend. If that is over the keeper's cap, raise `total_cap_usd` in
`/etc/keeper/config.toml` and the spend limit in the Claude Console, then `systemctl restart keeper` while
it is asleep. A grant made while it is asleep from exhaustion doesn't wake it early; it wakes at the next
renewal owing less.

Anything else (software, memory, disk, a new tool, network or write access to a site) is a change to the
container or to `keeper/tools.py`. Some of these trade away a guardrail, so decide case by case.

### 6. After

The service exits on its own. `logs/timeline.md` records when and why. The repo is the permanent record.
The server can be deleted once you've confirmed the last push arrived. Its folder is in the repo, so the
same resident could be woken again in a later run.

## Design choices worth knowing

- **The birth message only describes.** It gives no task and no suggestion. It says what the resident has and
  does not list what it can't do. Every limit is enforced by the container and checked by `keeper walls`.
- **Real dates.** The birth message is the system prompt at every wake-up, so it states the birth date and the
  earliest and latest end dates, not "days from now".
- **It is told a range, not the end.** The run lasts `lifespan_days`. The resident is told only that it ends
  between `told_min_days` and `told_max_days` after birth.
- **Memory is automatic.** The record of its past is written by the keeper, not by a model and not by the
  resident. Its own folder is separate.
- **No rollover.** Unused energy is lost at the daily reset. This is simple, and it does nudge toward using
  each day's energy.
- **Thinking is logged as a summary.** The API returns a summary of the model's reasoning, not the raw reasoning.

## What has and hasn't been tested

Tested here (92 automated tests, `python3 -m pytest`):

- Energy rules, including borrowing, repayment and the worst-case total.
- The end time: six days after birth, inside the range it is told, visible to you, and never in its birth message, in any message it is sent, or in its folder.
- Extending the run and granting energy while the keeper is running, `keeper extend` warning when the new end is past the latest date it was told, and edits to the birth message being picked up at the next wake-up.
- Every way a session can end (sleep, stopping, exhaustion, safety refusal, API trouble, restart, end of run).
- A full simulated six-day life with a scripted stand-in for the model, pushing to a real git remote.
- The exact requests sent through the real Anthropic SDK to a fake server, including sending a thinking
  block and tool results back.
- The folder snapshot refusing symlinks, pipes, oversized files and `.git` folders.

- Its record of past sessions: written without it saving anything, listed at each wake-up, readable with its ordinary file tool, never holding the real end time.
- The dashboard: request and reply states, pictures and writing shown on the page, and hostile text in its files staying plain text (checked with a standard Markdown renderer, not on GitHub itself).
- The web block lists: sent on both web tools, and a list the API would reject or silently ignore is refused at startup.
- The wall checker's judgement, against a stand-in container: it passes a sealed one and names each wall that is down.

Not yet tested, because it needs real accounts and a server:

- **The live API.** The request format follows the Fable 5.2 docs as of Dec 15, 2026, and `keeper rehearse` is the real check.
- **`deploy/setup.sh` and the Docker container.** Written carefully and syntax-checked, never run on a real server. Expect to fix a line or two. `keeper walls` is what tells you the container came out sealed.
- **Cost per session.** The working estimate of about $1.50 is a guess. Fable thinks at "high" effort by default,
  and thinking is billed as output. If day one burns through energy in two sessions, set `effort = "medium"`
  before birth, or accept that it has short days.

## Things it may run into

- **Safety filters.** Fable 5.2 has classifiers for some biology, security and AI-development topics. If one
  stops a session, the keeper ends that session, wakes it 30 minutes later, and tells it in one line what happened.
- **Big pages.** A web page is cut off at about 15,000 tokens. PDFs are not cut off and can be expensive.
- **Its limits, the hard way.** It isn't told what it can't do, so expect some energy spent on failed attempts (commands that need a network, pages it can't open) while it works out where the walls are.
- **Its own git repos.** `.git` folders in its folder are left out of the archive snapshot (its files are still copied).

## Files

```
keeper/          the program (prompts.py is the birth message)
config.toml      settings; copied to /etc/keeper/config.toml
sandbox/         the Dockerfile for its machine
deploy/          setup.sh, connect-archive.sh, keeper.service
tests/           the test suite
```
