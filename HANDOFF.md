# Handoff: Urban Rivals Advisor (as of 2026-12-11)

Read this first in a new chat. It lists where things stand, the rules, and what's next.

## Rules (from the user)
- **Never print or commit `local\pairing-token.txt`.**
- **No auto-clicking.** The Advisor only reads the screen and suggests moves. Nothing goes online.
- **Heavy jobs only on Anti-Surfboard (the desktop), never on Dog Dad (the laptop).** That means training (`improve`, `train-value`, `selfplay`), video batches (`vod`) and the 30-minute `real-check`; check `hostname` before starting any of them. Reading code, small edits and single tests are fine on the laptop.
- The user downloads videos themselves. Never run yt-dlp.
- Show per-video tables before merging video data. Only real reads go in: rows that are rebuilt or inferred must be the only possible fit, and must be marked.
- Before every commit, run both test suites (from the repo root):
  - `python -m unittest discover -s tests`
  - `node --test browser-extension/policy.test.js browser-extension/popup.test.js browser-extension/worker.test.js`
- Keep updates short and plain. Don't stop while there is known work left.
- Target: the pipeline works by **2026-12-11**.

## Repository and branches
- GitHub: `AmericanElegy/urban-rivals-agent`.
- On Anti-Surfboard, development happens in a second folder, `../ur-dev`, on branch `claude/vod-gaps`. Each change is then fast-forwarded into the main folder on branch `claude/pensive-meitner-cqvzul`, and both are pushed. Both branches are at the same commit.
- **On Dog Dad, check out `claude/pensive-meitner-cqvzul`** and commit there. If Anti-Surfboard is used again later, pull that branch there first.
- CI (`.github/workflows/checks.yml`) runs once per commit, skipping `claude/vod-gaps`. The last run passed.
- **2026-12-11, cloud session:** two more commits are on `claude/optimistic-lamport-exrg2a`, which starts from `claude/pensive-meitner-cqvzul` (see "Done on 2026-12-11" below). To use them, fast-forward on the desktop or laptop: `git fetch origin` then `git merge --ff-only origin/claude/optimistic-lamport-exrg2a`.

## What's not in git (only on Anti-Surfboard, in `local/`)
- `matches.jsonl`: 4,234 training rows from the videos (backup: `matches.before-sapphire.jsonl`).
- `value_model.npz`: the live model (backup: `value_model.before-sapphire.npz`).
- `human_policy.json`: the human-style opponent model, refit on 2,796 bids.
- `advisor-frames/`: every live Advisor frame with what it read (`readings.jsonl`).
- `failures/`: saved frames from failed live reads.
- `ADVISOR-STATUS.md`: the longer status write-up.

On the laptop, these files are missing. Tests use `tests/fixtures`, so they still run.

## Where things stand
**Live Advisor (Chrome extension plus the local server, `Start-TrainingAgent.ps1`):**
- Confirmed in real matches on 2026-12-10: it reads the board and suggests a move in rounds 1–4 of the Dec 2026 browser client.
- A suggestion takes 0.3–0.5 s per frame, about 2 s on a new match's first frame.
- Fixed on 2026-12-10:
  - text recognition remembers parts of the screen that haven't changed;
  - the HUD (each player's life and pillz) is found by its icons;
  - a green HUD, shown while Moriadanov's Mindwipe drains a player 1 life and 1 pill per round, also when the Advisor joins mid-match;
  - cards with blue stars, like Mighty Kyrioz, were taken for played cards;
  - no advice when the user leads round 4 and the game goes straight to the stake panel (commit `950885c`). This one has not been seen live yet.
- The only live errors left are single frames caught mid-animation, which the Advisor skips.

**Model:**
- The live model beats the human-style bot about 78–80% of the time.
- Retraining has stopped improving it. Training only against the bot did worse (43% head-to-head). Mixing self-play with bot games tied (49%). Neither was used.
- New yardstick from real play, `python -m urban_rivals real-check` (about 30 minutes, desktop only):

  | | Advisor picked the same card | By chance |
  |---|---|---|
  | Round 1 | 39% | 25% |
  | Round 2 | 44% | 33% |
  | Round 3 | 60% | 50% |

  Players won 52.8% of rounds when they played its card and 47.3% when they didn't.
- A new model should only go live if it does at least as well on this check as on the bot tests.

## Next steps
1. **Confirm the round-4 fix live.** Play a match that the user leads in round 4, then check `local/advisor-frames/readings.jsonl` on the desktop for a "round 4" suggestion while the stake panel is open.
2. **Find what the round-3 replay read differently.** The Advisor already gives the same suggestion for the same board: it takes the top-scoring move, and its rollouts are seeded from the board (`mode_policy.recommend_move`, `planner.py:79`). So the live and replayed round-3 suggestions in the 16:43 match (10 Dec) differed because two different boards were read. Live frame `20261210-164334-00148.jpg` was read as: round 3, they led with Rauta (card 2), our life 9 / pillz 8, theirs 8 / 7. Replay the match up to that frame and compare the replay's board with this one. On the desktop, from the repo root: `python -m urban_rivals advisor-replay 20261210-164334-00148.jpg`. It replays that match's saved frames through a fresh Advisor session and prints each frame's live and replayed status. It names the first frame whose board differs and lists the fields that differ. At the target frame it prints both boards and the full state the replay built (the saved board leaves out `last_won` and the starting life/pillz). It writes nothing to `local/`. The saved frames are JPEG copies of the PNG the Advisor read live, so a borderline digit can also read differently because of the compression.
3. **First frame of a match:** partly done on 2026-12-11 (below). The rest of the time is mostly the OCR model itself. A narrower input for digit reads is 2–3× faster but can change reads; it needs checking against `local/advisor-frames/` on the desktop before use.
4. **Opponent model:** it predicts card choice no better than random. About 3,000 more moves from videos would help.
5. **Video reader:** French client videos aren't supported yet.

## Done on 2026-12-11 (cloud session)
- **Live advice and `real-check` pick the card the same way** (`planner.pick`). This does not fix next step 2; live advice was already the same for the same board. Live took the single most likely move, while `real-check` took the card with the most total probability. When we respond, they named different cards on 10 of 96 random boards, so live advice now changes on boards like those. Both now use `pick`: the card with the most total probability, then its most likely bid. The suggested card also changed less when the values moved slightly (10 times instead of 21). Leading is unchanged.
- **Faster new hand:** each card's power and damage are read on 4 threads first; the board then reads the same values from the OCR memory. A later match's first frame: 1.36 → 1.25 s and 1.19 → 0.90 s on 4 cores. `CanvasReader.PREFETCH_THREADS = 0` turns it off.
- Not checked live yet: neither change has been seen in a real match.

## Main files
- `urban_rivals/vision.py`:
  - `CanvasReader`: the board reader, including `grey_card` and the HUD reader `_located_resources`.
  - `VisionSession`: the per-frame logic, including the round-4 advice in `_last_round_lead`.
  - `_RememberedOCR`: the memory that stops unchanged parts of the screen being read twice.
- `urban_rivals/vod.py`: the video readers and `AdvisorReader`, the live reader for the newer layouts.
- `urban_rivals/bridge.py`: the local server the extension talks to. It saves every Advisor frame.
- `urban_rivals/planner.py`, `value_model.py`, `selfplay.py`: decision-making and training.
- `urban_rivals/real_check.py`: the real-player check.
- `browser-extension/`: `worker.js`, `overlay.js`, `popup.js`.
