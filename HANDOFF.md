# Handoff: Urban Rivals Advisor (as of 2026-12-12)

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
2. **Replay from the main folder only.** The trained model is `local/value_model.npz` in the folder the command runs from. `ur-dev` has no copy, so a replay or `real-check` run there quietly falls back to simulations and gives different advice (checked 2026-12-11: the live round-3 advice, Dr Sheleto with 1 pillz, was the model's; the 'different' replay was the simulation). The same board always gets the same advice.
3. **First frame of a match:** it still takes about 2 s, mostly reading each card's power and damage.
4. **Opponent model:** its bid side works (held-out log-likelihood −2.01 vs −2.59 for the default). Its card side doesn't, and more video moves won't fix it (checked 2026-12-12 on 4,247 rows):
   - A model on power, damage, stars, clan bonus, matchups, lead and round gained only +0.002 over random. That's noise.
   - "Plays like the Advisor, 20% of the time" gained +0.037, the best found. It needs a planner run per simulated move, too slow for rollouts.
   - So don't chase card prediction. After merging new video rows, refit the bids (`human-policy`) and check with `real-check`.
5. **Merge the Mini Macho videos (needs the user's OK).** All 20 were re-read on 2026-12-12 with the fixed reader (`9e94ede`: opponent's-turn label, heart beside the life number, bets that leave the counter early). 13 of them had also been read with the old reader: 189 rounds before, 241 now; round 3 went 33 to 59, round 4 went 8 to 18.
   - Rows to merge: `local/vod-batch-macho-final/` (334 rounds, 278 of which the engine replays). It is `local/vod-batch-macho2/` with 6 misread bid badges corrected by `local/vod-tools/heal_bids.py`.
   - Bids come from the "xN" badge on a played card (N = bid + 1). Only badge misreads seen on video are corrected (`BADGE_MISREADS` in `recorder.py`). "The only bid that fits" is not enough: in 2 of 8 rounds checked on video it was wrong.
   - After merging: refit bids, then run `real-check` from the main folder.
6. **WMDSapphire videos:** same screen layout, read with the old reader, so they miss rounds the same way, and their 133 rebuilt last rounds may hold bids that are too low for the loser. Re-reading them and replacing the merged rows needs the user's OK.
7. **Older videos show cards with other stats than today's catalog** (Dark Lumia is 8/2 in one, 7/4 now). Those rounds don't replay and are left out of `real-check`.
8. **Video reader:** French client videos aren't supported yet.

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
