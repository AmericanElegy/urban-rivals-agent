# Handoff: Urban Rivals Advisor (as of 2026-12-24)

Read this first in a new chat. It lists where things stand, the rules, and what's next.

## Rules (from the user)
- **Never print or commit `local\pairing-token.txt`.**
- **No auto-clicking.** The Advisor only reads the screen and suggests moves. Nothing goes online.
- **Heavy jobs only on Anti-Surfboard (the desktop), never on Dog Dad (the laptop).** That means training (`improve`, `train-value`, `selfplay`), video batches (`vod`) and the 30-minute `real-check`; check `hostname` before starting any of them. Reading code, small edits and single tests are fine on the laptop.
- The user downloads videos themselves. Never run yt-dlp.
- Show per-video tables before merging video data. Only real reads go in: rows that are rebuilt or inferred must be the only possible fit, and must be marked.
- Before every commit, run both test suites (from the repo root):
  - `python tests/run_parallel.py 10` (every test in ten parts, about 3 minutes; or `python -m unittest discover -s tests`)
  - `node --test browser-extension/policy.test.js browser-extension/popup.test.js browser-extension/worker.test.js`
- Keep updates short and plain. Don't stop while there is known work left.
- Target: the pipeline works by **2026-12-11**.

## Repository and branches
- GitHub: `AmericanElegy/urban-rivals-agent`.
- On Anti-Surfboard, development happens in a second folder, `../ur-dev`, on branch `claude/vod-gaps`. Each change is then fast-forwarded into the main folder on branch `claude/pensive-meitner-cqvzul`, and both are pushed. Both branches are at the same commit.
- **On Dog Dad, check out `claude/pensive-meitner-cqvzul`** and commit there. If Anti-Surfboard is used again later, pull that branch there first.
- CI (`.github/workflows/checks.yml`) runs once per commit, skipping `claude/vod-gaps`. The last run passed.

## What's not in git (only on Anti-Surfboard, in `local/`)
- `matches.jsonl`: about 4,850 rows (videos + live matches). The live server adds rows while the user plays, so never overwrite it from an old copy; `local/vod-tools/fix_knockouts.py` shows the safe way. Latest backup: `matches.before-printed-bets.jsonl`. On 2026-12-14, 83 rows got a corrected card name (Car0, Dj0, El D10S, Olga Cr had been read as Icaro, Jo, Elios, ROI; `local/vod-tools/lookalike_names.py`).
- `value_model.npz`: the live model (backup: `value_model.before-sapphire.npz`).
- `human_policy.json`: the human-style opponent model, bids refit on 3,204 moves (2026-12-13).
- `advisor-frames/`: every live Advisor frame with what it read (`readings.jsonl`).
- `session-report.md`: the match report, rewritten after each match.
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
- Fixed on 2026-12-13, from the user's own matches (the server was restarted at 07:15, with everything up to commit `1d3d7ab`):
  - win chance stuck at 0% or 100% when a side's strongest card left has no clan partner (the model got an input of -1,000,000; about 1 board in 9);
  - no advice when the opponent leads with Tør (the ø was dropped), or leads round 1 with a short-named card in a special frame;
  - a card title covered by a long club name or a pop-up: the card is now named from its power, damage, stars and ability text (`card_by_face`);
  - a played card whose ability text has blue clan symbols (Slatter) was taken for unplayed;
  - a missed opponent lead no longer silences the whole next round;
  - card data: Dunkelstern and Dark Kalaa changed in the live game (`LIVE_CHANGES` in `star_catalog.py`); Cooak, Taurite, Zet, Dark Solomon and Dark Carlos had wrong ability or bonus text. 83 cards seen live were compared with our data (`local/vod-tools/card_text_check.py`).
- Also fixed on 2026-12-13: 11 cards whose ability the Advisor silently ignored because of the official wording (Dark Fridlia, Dark Majestic, Dark Mandrak, Dark Radden, Wachtmann, Hypnos, Pepo Brahms, Cynosine, Zalindra, Senestra, Griffonmor Cr). 18 more recorded rounds replay, none broke. "Defeat: +1 Life Per Damage" rests on the official text only; no recorded round tests it yet.
  - Still ignored (fewer since 24 Dec, see below): "Versus" cards whose clan list isn't in our data (Jed LeRouge, Wendy, Gheistling, BeatsGPT), Hekate, Fractal, Kate (nothing to model) and Genesis. `tests/test_official_wording.py` lists them.
  - A Copy that copies another Copy is now followed, and two Damage Imposes swap: all 11 recorded rounds with one replay. For pairings still unproven (two Exchanges, Impose with Exchange) the planner estimates instead of giving no advice for the round (`_resolve_or_guess`).
  - The 285 rounds that still don't replay are mostly cards that changed after the video. `local/vod-tools/why_not.py "Card name"` shows the engine's result next to the screen's. All live rounds replay.
- Fixed on 2026-12-14, from the user's morning match (**the server the user runs was started 2026-12-13 08:28, so it has none of this, nor the faster `774dba9`, until it is restarted**):
  - The game now prints each bet on the played card ("x6 / ROUND 1") with a bar, yellow for who went first. The Advisor reads both (`printed_bet`, `printed_lead`), so live rows get exact bets for both players.
  - For a moment after our bet the banner still says YOUR TURN while the pillz are already paid. It was read as a new turn with 0 pillz (`_bet_just_placed`).
  - Synapsburg had no ability when it joined Vortex: typos in the official clan lists ("Sakrohm o Vortex"). It now counts in the advice for the user's GHEIST/Vortex deck.
  - "Recover 2 Pillz Out Of 3" counts Fury's 3 pillz too (a live round and three from videos; none disagree).
- The user restarted the server on 2026-12-15 15:30 with the 12-14 code. Before that, the old code skipped whole rounds on the new client's printed bets ("Resource or attack count is unreadable").
- Fixed on 2026-12-16: with one card left in round 4 the game opens the stake panel at once **whoever leads**. When the opponent leads, the Advisor now takes their raised last card (title read above the panel) and advises the bid (live: Dark Carlos led, no advice was given). Round 3 is recorded from that panel when exactly one play fits, marked `filled` (`_record_round3`). Round 4 itself was not recorded live until 2026-12-17 (below).
- Fixed on 2026-12-16 (flagged live): a played card counts as played when its label shows both the bar and a readable bet, even if its star test sees lit pixels. The gold statue behind the opponent's leftmost card in one arena, and the yellow ROUND banner, lit that test (Krudo&Kravian, round 3 without advice). On all saved frames the bar and bet together came only from played cards. `session-report` on the command line crashed (missing `import sys`, since 12-13); the server's own report was fine.
- Fixed on 2026-12-17, from the user's morning matches:
  - The user's Harrow Ld is level 3 (8/1 "Damage Impose"), the same numbers as level 4 ("Asymmetry: Damage Exchange"). Its stars sit on the art and are never counted. `StarCatalog.by_ability` now settles such levels by the words of the ability, also when the reader runs them together ("DamageImpose").
  - One impossible board (a misread life) raised an error that ended the run, and the next frame started a new match with no memory. Now the frame is skipped (`VisionSession.step` keeps the state).
  - A round was written up to three times when a frame failed right after it (the failed frame puts the earlier board back). Each round is now written once per match.
  - One unread bid is filled in when exactly one value replays the round (`bid_inferred`).
  - **Round 4 is now recorded live** (`_record_final`). No board follows it, so it is rebuilt from the last board and the HUD readings after it: only when exactly one choice of cards and bids gives a reading's lives and pillz and ends the match. The clash screen already shows the bids taken off the pillz but not the damage, so readings with the board's own lives are skipped. Marked `final`, like the video reader's.
  - The result screen was missed in 6 of 9 matches: a "Kate's Contract" pop-up covers VICTORY. "PLAY AGAIN" with "BATTLE LOG" now counts as the result screen, and the result comes from the last round's lives when the title isn't read.
- Fixed on 2026-12-21, from the user's EFC matches with "Shrink and Drain":
  - **Dark Estalt** prints 7/2 at 2★ and 7/4 at 3★ in the live game; the saved official pages have 6/3 and 6/5. Added to `LIVE_CHANGES` (`star_catalog.py`), so the old numbers still resolve for older rows. The other seven cards of the deck matched iClintz at every level.
  - **Round 4 from the result screen.** The HUD after the clash was not always caught (one frame of the clash, then the result screen). The result screen prints both final lives, ours on the top row win or lose; `CanvasReader.result_lives` reads each three times larger (at its own size a lone "0" was missed or read "1") and the digit reader must not disagree. Checked on six result screens of 19 and 21 Dec. `_record_final` uses them when no HUD reading fits, and HUD pillz still settle bids when they do. A bid several fits leave open is stored unread (`unread` in `MatchRecorder.round`: its bid and after-pillz are `None`, never inferred from the engine's own after-state). The result also comes from these lives when the title is hidden and round 4 can't be rebuilt.
  - **Their round-3 card from the reveal.** When we lead round 3 and they lead round 4, two round-4 boards could fit the HUD (Cesare or Mikki left), and the raised title above the stake panel was not read (flames). The round-3 reveal raises their card with its title in the same band, before any damage: `_note_round3_hud` reads it on frames whose lives are still the round-3 board's, and `_last_round_lead` uses it when exactly one unplayed card is named. On the replay, rounds 3 and 4 of that match were then recorded.
  - **Solved (23 Dec):** in the 17:04 loss the lead was read the wrong way from round 2 on, because the mouse over a column lifts its cards and Mimmo was taken for their lead. Three fixes in `CanvasReader.board`: a lifted card is ignored when the bars under last round's bets show they led it (checked on every board of the round); a lead over the first column is also read without the end of the guild name; the round-4 "OPPONENT'S TURN" board is read while they choose, since no YOUR TURN board follows it. The match now records rounds 2-4 and its result.
  - `Player.used` on live boards is now in the order played (it was left to right). "After:" abilities look at the last card played.
- EFC rules, week 149 (iClintz news, 21 Dec 2026): 25 stars, no 1★ card, one 5★ at most, and the top level of several cards banned. Gorgorax 5★, Jautya 4★ and (most likely) Madrat 4★ are top levels banned; one level down is allowed. iClintz card pages show "EFC Max Evo Ban"; Madrat's shows a 2023 "EFC Ban" with no unban instead.
- The Flag button/F8 did not reach the server on 2026-12-15 (no folder; a flag posted by hand saved fine). Cause not found yet.
- **Deck check:** `Deck-Check.ps1 [-Deck "X-0DUS 4, ..."]` (`deck_check.py`, about 35 minutes): strength of a deck against recorded opponents, its weakest cards, and swaps tested by playing matches. Writes `local/deck-check.md`.
- **Deck list:** `local/DECK-LIST.md`, the 98 decks of the streamers with names and playstyles.
- **Match report:** `Session-Report.ps1 -Hours 12` compares the Advisor's suggestion with what was played, round by round.
- The only live errors left are single frames caught mid-animation, which the Advisor skips.

**Model:**
- The live model beats the human-style bot about 78–80% of the time.
- Retraining has stopped improving it. Training only against the bot did worse (43% head-to-head). Mixing self-play with bot games tied (49%). Neither was used.
- New yardstick from real play, `python -m urban_rivals real-check` (about 30 minutes, desktop only):

  | | Advisor picked the same card | By chance |
  |---|---|---|
  | Round 1 | 41% | 25% |
  | Round 2 | 46% | 33% |
  | Round 3 | 62% | 50% |

  Measured 2026-12-13 on 6,048 moves (`local/real-check-dec13.json`). Players won 52.3% of rounds when they played its card and 47.5% when they didn't; the video player won 78.0% of matches where they mostly played its card (695) and 70.3% where they mostly didn't (407). Average bid gap 1.78 pillz (was 1.87).
  A few card rules were added after that run, so rerun it for the live model before comparing a new one.
- **Practice hands were unrealistic (found 2026-12-13).** Self-play always dealt two cards from each of two clans, at full stars, from 12 life. Only 15% of real hands have that shape, and most matches start at 14. `HandPool` in `selfplay.py` now deals real hands and variations of them, and keeps one match in five for testing only. So "retraining has stopped improving it" was only ever tested on the old hands.
- A new model should only go live if it does at least as well on this check as on the bot tests.

## Exact solving (2026-12-23)
- **Rounds 2, 3 and 4 are now solved to the end of the match** (`urban_rivals/exact.py`), not one round deep plus the value network. `engine.clash` prepares two cards once; all bids are then resolved together in numpy. `tests/test_exact.py` holds it to `engine.resolve` on random real cards.
- Why: on 290 real round-4 boards the old network was 16 points off on average, and it cost about 5 points of win chance per round-3 move.
- Results: **61.4% (+-3.9) against the old planner** (249 deals, both seats, round 1 still on the old network); 84.8% against the human-style opponent (the old planner scored 78.1% on other deals). Against what real opponents bid in the recorded matches, its top move is worth 5.0 (+-2.2) points more per round-2 move and about 5 (+-3) per round-3 move.
- `planner.HABIT_SHARE` (.5 since the afternoon of 23 Dec, .25 before): the opponent is taken to bid like a person (`human_policy.json`) that share of the time and perfectly otherwise (a restricted Nash response). Shares of 0-.5 score alike on real moves; above 0 also picks sensibly on lost boards, where perfect play calls every move equal.
  - Retested 23 Dec on 2,946 real rounds, both seats, against the real card and bid (points of win chance per round, against .25): .4 +0.24 (+-.14), **.5 +0.48 (+-.21)**, .65 +0.78 (+-.31), .8 +1.11 (+-.48). A perfect opponent who knows our mix would cost 0.7, 1.5, 3.2 and 7.2. Duels: .5 scored 48.0% (+-2.1, 796 deals) against .25 head-to-head, and 89.4% against the human-style opponent where .25 scored 86.6% (+-1.6 each, same 798 deals; that opponent bids by the same habit table, so this favours .5). **James chose .5 on 23 Dec**, knowing it does not win head-to-head. The round-1 network was trained at .25 and still is; only the round being played, and rounds 2-4 below it, use .5. `UR_AGENT_HABIT=.25` goes back.
  - A richer habit (bids by life, pillz, own card, the card they answer) predicts held-out bids better (+0.07 nats a bid) but wins nothing by it: +0.08 (+-.17). Don't build it.
- `UR_AGENT_SOLVER=network` brings the old planner back. In `selfplay.duel`, name the old one `network:local/value_model.npz`.
- Speed: round 2 about 0.7 s, round 3 under 0.1 s.
- **Round 1: `urban_rivals/round_two.py`.** Solving round 1 takes 20-30 s on every core, so a network learns the solved round-2 boards. `local/round-two/run_generate.py <hours> <workers>` (wrapped in yield_to_play) makes the data from the frozen code in `local/round-two/code`; then `python -m urban_rivals.round_two train`. The planner uses `local/round_two_model.npz` as soon as it exists, so **train to another file (`--out`) and duel it first** (`UR_AGENT_ROUND_TWO` picks the file).
- Round-1 network so far (23 Dec): the old value network is 12.9 points off on solved round-2 boards; the new one 8.7 / 7.7 / 6.6 / 5.8 with 400 / 800 / 2,000 / 4,400 hands. New hands teach most, so each hand is solved at 10 boards only (1,600 hands in 7 minutes). The 2,000-hand trial scored 53.1% (+-3.1, 398 deals) against the same solver without it. **`candidate-1.npz` (28,400 hands, 4.8 points off) scored 53.5% (+-2.1, 800 deals) and was installed on 23 Dec.** On five real or mirrored hands solved in full it was usually 1-5 points off per lead card. On made-up blank cards it is 12 off, so tests with such cards switch it off (`UR_AGENT_ROUND_TWO=none`). To go back, delete `local/round_two_model.npz`.
- **`candidate-2` lost, not installed (23 Dec, 19:42):** trained on all 159,200 hands (2.56 million boards), 4.35 points off on held-out hands, but 48.1% (+-1.5, 1,597 deals) against `candidate-1`. So fitting the solved boards better did not make it play better, and more of the same data is not the way forward. Judge a network by its duel, never by its error alone.
- **Checked on real matches (23 Dec):** over 1,138 recorded matches, the solver's round-1 win chance (with `candidate-1`) sorts winners from losers better than the old value network: AUC .668 against .577 (difference .05 to .14). By fifths of hands, worst to best, they won 58, 70, 72, 85 and 89%; by the old network 66, 76, 70, 82 and 80%.
  - Where it comes from (each hand also rated against 8 fixed hands; slopes with player effects, 1 = as strong as claimed): the opponent's hand .85 (+-.35), how the two hands meet .85 (+-.28), **our own hand only .37 (+-.34)**. Good draws from one deck: .36 (+-.46). So it rates matchups, not decks.
- `deck_check.rank(decks, foes)` compares whole decks with that measure (about 0.1 s a deal). `Deck-Check.ps1` searches swaps with it, on two separate sets of deals, before playing the best five. **Don't recommend decks from it yet:** its ranking of 91 listed decks (`local/round-two/rank-1.pkl`) has no link with their records (r = .03; quarters won 77, 73, 77, 76%). The old network is no better on our own hand (AUC .507).
- Paths given to Python inside a longer text (`round2=...`) must start with `C:/`: Git Bash doesn't convert `/c/...` there.
- **Everything together (solver plus `candidate-1`) scored 63.4% (+-3.4, 298 deals) against the old planner** that ran before 23 Dec.
- To duel one: `duel("round2=<file.npz>;local/value_model.npz", "round2=none;local/value_model.npz")`.
- Run long jobs from a frozen copy of the code: a comparison was spoiled by editing `planner.py` while its workers were loading it.

## Rules corrected (2026-12-23)
- **Unison counts an Oculus that joined the hand's clan.** 23 recorded rounds only fit this way (found live: Pinscherite); 2 rounds fit only the old way.
- **Plain "Recover X Pillz Out Of Y" pays on a win**, not on a defeat (five recorded wins with Porcusite and Kyrioz Ld paid, no loss did). "Defeat: Recover" is unchanged.
- **Scylla Cr 2 stars** now has Min 3 live (`LIVE_CHANGES`); in the older videos it was Min 2, so 13 older rows no longer replay with today's card.
- 253 of about 3,560 recorded rounds with both bids still don't replay. Changing one number on one card explains only Nephrades 3 (damage 4) and Chelonite 3 (+4 Life), both in older WMDSapphire videos; the rest looks like misreads.
- iClintz's robots.txt blocks AI crawlers: don't check cards there in bulk.
- `local/round-two` files made before 09:00 on 23 Dec (train-00001 to 00004, test-00000) used the old rules; the frozen code there has the new ones since.

## Rules checked against every card text and all recorded rounds (2026-12-24)
All 612 kinds of card text were compared with the engine; 33 suspected errors were then tested against the official words and the recorded rounds. Tests: `tests/test_rules_dec24.py`. Recorded rounds that replay: 3,174 before, 3,210 now (40 gained, 4 lost: three have wrong stored data, b9152303 round 4 is unexplained).
- **Order of Stops:** a bonus's "Stop Opp. Ability" comes before an ability's, an ability's "Stop Opp. Bonus" before a bonus's, and a stopped Stop does nothing. The earlier order was wrong in both cases (about 25 recorded rounds, two live).
- A Leader's Team effect survives a Stop. "Cancel Opp. Life/Pillz Modif." silences a new Poison, Heal, ... for one round instead of deleting it. Perfect also counts a pill that avoids a lost tie. The loser's end-of-round effects come first, whichever seat (a best guess; two rounds rule out winner first).
- On official words only, no recorded round: Perfection and Fatal Killshot kept their condition, two Leaders switch off hand-wide abilities too, Solomon wins on equal life, Memento (abilities only, also as second condition), Nemo Cr's Rebirth, Morphun, Eklore, Mr Big Duke, Administrator (his team's abilities count as none), a copied "Stop:" effect.
- **Night abilities:** a page shows only the half for the game's clock, which runs three times faster than ours (24 Dec: night from about 15:20 to 19:20 our time, then day for four hours, and so on). The 27 cards saved by day were read again at night: `NIGHT_HALVES` now has all 46 levels. None is missing.
- Not modelled: Fractal (Limitless), Hekate (Overdose), Genesis (a fifth round), and the clan lists of BeatsGPT 4, Wendy 2, Jed LeRouge 5, Gheistling 3. Unproven, left alone: two Exchanges, Impose against Exchange, the life after Reanimate, coming back from a knock-out by a life loss, an Oculus joining Leaders.
- **All 2,515 official pages were re-read on 24 Dec** (the user agreed, through their Chrome): 15 cards had changed since November (22 levels, in `LIVE_CHANGES`), no new cards.
- `ENGINE_REVISION` is v4. Boards solved under other rules (`local/round-two/*.pkl`) are refused for training; `candidate-1` still comes from the old rules and habit share .25. **`candidate-3` (rules v4, share .5, 28,800 hands, 4.3 points off on held-out hands) is no better and is not installed (24 Dec):** 49.7% (+-0.8) against `candidate-1` on 6,381 new deals, and 0.6 (+-0.7) points less against the human-style opponent (88.0 and 88.6%). Retraining at the right rules and share changes nothing you can measure; leave round 1 alone. `local/round-two/big_duel.py` is the test to reuse: rule fixed first, new deals, 2.5 hours.

## Round 1 solved exactly is worth little (2026-12-24)
On 150 real openings the exact solution beat the network's shown move by +0.49 (+-.20) points of win chance (leading +.70, answering +.31), for 80-100 processor-seconds leading and 25 answering. Not worth it live.

## Habits of real opponents (studied 2026-12-24; nothing changed in the Advisor)
- **EFC is the user's goal**, tournaments a distant second.
- **Real, but only in the user's own EFC matches:** opponents who play first bet 0 pillz in 50% (+-9) of 107 rounds 1-3 (about 46% with unread rounds counted), 28% (+-2) in the videos. Not a reading error (91 of 91 printed labels agree with the log), not the mix of rounds, not a few opponents or days, not the user's deck. The players at the user's rank or the last weeks are what is left; no data to prove it. When answering they bet 0 in 23%, like the videos.
- **Real everywhere:** when answering they save pillz on weak cards and hardly ever on 4-5 star cards (0 pillz: 2 stars 50%, 4+ stars 5%); 4+ pillz behind or 5+ life ahead means more 0 bids; Fury is rare early and about 30% in round 4.
- **Not shown:** the user's hunch of a Stop card with 0 pillz when our card has much to stop (30% against 27%); bluffing with strong cards on their own lead; reactions to our last bid; repeating their own bluff; clan habits (27 clans).
- **Using them does not win more.** Solver with a card-aware habit instead of the table, against the real card and bid, 3,393 rounds: +0.30 (+-0.48) points a round, an independent rebuild +0.25 (+-0.45), averaged over the mix +0.06 (+-0.16). Habit share .8 when we lead: +1.26 (+-1.02) with a clean table, but -4.8 against a perfect opponent. Keep the table and share .5.
- **Undecided for the user's own opponents:** +1.9 (+-1.7) on 218 live rounds, only +0.3 (+-1.6) with the lead card really played. Test again on NEW live matches only, one variant: card-aware in this round and later, share .5, scored with the real lead card, averaged over the mix (about 240 matches show a 1-point gain; 83 so far). Scripts and models: `local/habits-1224/`.
- **To test the rank explanation:** since 25 Dec the result row keeps the opponent's title and level off the result screen (`opponent_title`, `opponent_level`, e.g. Titan 157; never the name). 19 results of 24 Dec are filled in; the EFC opponents were level 89 to 1,082 (the user is 81). Training mode is always the same level-51 name.
- **Titles do not explain it so far:** in the 20 Mini Macho videos still on disk, titles read off 85 of 110 end screens, the opponents are as high as the user's, and the top ones (Legend, Eternal, Divinity, Absolute) bet 0 when leading in 20% (+-13) of 41 rounds, the others in 26% (+-12) of 47. What is left: the last weeks (new client or season), or how people play against a level-81 player. The user's own rows with a title are still too few (17 leads). Scripts: `local/habits-1224/vidrank.py`, `rankzero.py`.
- Seven live matches had a lead that did not alternate; one could be settled by the rules and was fixed (`lead_inferred`), six (15-17 Dec) fit both ways and stay as they are.

## First session on the new planner (2026-12-23, 15:21-16:31)
- 22 matches: 14 won, 6 lost, 2 results not read. Before that day's restart the live record was about even or below, but this is one session.
- **Reading fixes from its frames** (not live-tested yet; replaying the session's saved frames, 19 matches, gave advice in 62 rounds instead of 58, up to 14 s earlier, lost none, and recorded 44 rounds completely instead of 36):
  - The text reader's rotation check is off (`use_cls=False`): it read "RHIZOM NOEL" upside down.
  - Bets on played cards are read by comparing digit pictures (`bet_label.py`, `data/bet_digits.npz`): text OCR missed most at 1318 pixels wide. 403 of 527 held-out images read, none wrong. x9 (seen once, 16:11, read right by text OCR) and two-digit labels fall back to text OCR; when more frames with them turn up, add pictures.
  - A played card among coloured scenery, an Ld card in hand (white stars, pink icons) and a purple lead are no longer mistaken for each other's state.
  - The end of a club name is not taken for the first card's title ("ger" for Dobbs Ld) and may run into a lead's title ("TECR RUTUS").
  - Shiny cards (white stars with a blue rim) were counted with too few stars: 20 of 256 counts wrong before, 3 now.
  - The opponent's damage box sat too low and cut the digit: 18 of 56 unread on first boards, now none (`DAMAGE_RISE`). Both together had Kusm 6/3 replayed as 6/2.
  - Found by a review of these changes and fixed: a second frame of a round could stop the session (TypeError) while last round's winner was still in colour; joining mid-match beside a lead gave Gregor Ld the wrong level; a faint first title fell back to the club name.
  - A card of theirs under the mouse was taken for their lead: at 16:29 round 1 was advised as an answer though the first move was ours. A real lead shrinks their other cards; `_only_hovered` checks where those titles stand (321 live boards: 182 leads and 135 boards without one told apart, the other 4 were hovers).
  - The first board of a match reads its 16 numbers side by side: 15.6 s down to 4.3 s on a busy machine, same boards. Live it was 3-6 s; check `read` in `readings.jsonl`.
- **Cards:** ED-O 3 stars prints 7/4 (was 8/4); Sigma Cr 2 stars 8/1 with Poison 2, Min 4 (was 6/1, no ability); Gregor Ld 4 stars "Asymmetry: Cancel Opp. Power Mod." (was Protection: Power). The eight cards released since 12 Nov (Maelstrom, Dark Walker, Dr Quartz, Ray Gunn, Circana, Miss Ysmereth, Zarduxxt, Blair; numbers 2723-2731) were read from the official pages through the user's own Chrome, which needs their login, and are in `card_reference.json`. The pages of the seven cards known to have changed gave more changed levels (`LIVE_CHANGES`) and showed our Dark Kalaa was out of date. Then the pages of all 306 cards met live in December were re-read: 300 were as saved, 6 had changed (Oxen, Leone Cr, Shinobi, Allie, Talhia, Dark Carlos; also in `LIVE_CHANGES`). The other 2,200 or so pages are still from 12 and 22 Nov. The cards seen that day were compared with their printed numbers and ability texts; nothing else differs.
- **Log repaired:** 17 rows of that session in `matches.jsonl` (4 new) come from the final reader's replay, checked by eye against the printed bets; marked `rerecorded`. Backup: `matches.before-rerecord.jsonl`; script: `local/vod-tools/rerecord_1223.py`. Quick check for wrong rows: `we_led` must alternate from round to round (5 older matches still break this).
- `advisor-frames/` keeps 4,000 frames now (was 1,500, less than that session).
- **Open:** the 15:24 match was lost in round 3 right after the Advisor showed 100% (Felynn, 1 pillz, against Maurice with their pillz at 0). By our rules only a 0-pillz bid loses that round. Its frames were already deleted. If a round with a sure win is lost again, look at its frames.
- The user wants to hear about bugs in the game itself, to file a ticket.

### Evening match, 23 Dec 21:19 (one match, lost)

- The run restarted by itself between rounds 1 and 2 (22 s without frames, no click on Start, no server error; about 25 times since 10 Dec). The extension began a fresh run after any failed capture, so the server forgot the match: round 1 was not logged and the played cards got their top level. `worker.js` now keeps the run when nothing had reached the bridge and the pause is under a minute (`KEEP_RUN_MS`); a longer one still starts fresh, since the session only notices a new match when the round number drops. **Needs the extension reloaded.**
- Joining mid-match, a played card now takes the level whose power and damage it prints (`_played_level`).
- The match was put right in `matches.jsonl` (`local/vod-tools/rerecord_1223_night.py`).
- The advice was 0 pillz every round, all followed. In round 2 the pick (Jean 0) was the weakest of four equal moves against usual bids. **Tested, no change:** on 5,860 real decisions (1,350 matches) taking the likeliest move of the mix beat every other rule: random from the mix -0.75 (±0.46), best against the mix -1.07 (±0.75), best against usual bids -1.58 (±0.78) points per decision.
- A new board takes 2-4 s to read on an idle PC (9 s live in this match); it is not a warm-up cost.

### Evening match, 23 Dec 21:39 (one match, lost 2-3)

- The game window was resized in round 2 (1319, then 848, then 1767 wide). Cards scale with the window, but the browser client draws the HUD (life, pillz) at a fixed pixel size, so no life was read again and rounds 3 and 4 got no advice. The HUD's scale is now measured on both hearts and its corners are redrawn at reading size (`_hud_zoom`, `_hud_at_reading_size`).
- Meanwhile round 2's advice stayed on screen. Round 3 was a certain win (Jean, 0 pillz; checked by brute force against all 23 replies). Advice now carries its round: an older round's is taken down (`clear`), and after 3 unread boards of a round the HUD says so (`warning`). "Advisor paused" shows after 3 failed captures and goes when they work again. **Needs the server restarted and the extension reloaded.**
- `round_seen` is only set from a printed round number, never a guessed one; otherwise a hidden "ROUND n" takes good advice down.
- Rounds 2-4 were added to `matches.jsonl` from the replay (`local/vod-tools/rerecord_1223_big_window.py`).

### Faster first suggestion (23 Dec, late)

The user flagged 21:20:18 because the suggestion came slowly: the match's first two frames took 5.5 s and 9 s to read (first boards that day: median 4.6 s).

- Until a run had read its first board, each frame was searched twice for the older bottom-round layout (2 s idle, 4-5 s live). Not any more once both hearts of the current client are seen; menus are searched one frame in three.
- The cards are dealt seconds before the first YOUR TURN. After a "Waiting" answer the bridge reads them ahead (`look_ahead`), for the OCR's memory only, and stops when the next frame is waiting (at most two whole looks a match, or 8 s of cut-short ones).
- The live server uses 4 threads per text model and runs a notch above normal priority. Batch jobs and tests keep 2 threads.
- Measured on a real server on a spare port, opening of the 21:19 match, 10 of 12 processor threads kept busy: 12.2 s of reading before, 3.3 s now, same advice. **Confirmed live on 24 Dec:** the first advice of a match was read in 2.8 s (median; 1.5-4.8), against 4.6 s and 6-9 s the day before.
- A replay or bridge check of advice must run from the main folder (the networks are there): from `ur-dev` it falls back to simulations, slower and with other advice.

## Missed rounds (2026-12-24)
Of 48 gaps in the logged matches of 23 and 24 Dec, 45 are now read from the saved frames or were no fault. **Confirmed live on 24 Dec (15:30-15:35, two EFC matches):** all 8 rounds with both bids, both round-4 bids off the clash screen, night recognised, both draws recorded. Tests: `test_clash_strip.py`, `test_missed_rounds.py`.
- **24 Dec, 18:37 match (not seen live yet; tests: `test_idle_end_screen.py`):** a round after which the opponent left is recorded when the clash screen names both cards and the result screen's lives agree. An end screen that has not changed is answered without reading, with a full reading every 30 s (`bridge.still_ended`): one left open for 80 minutes had used three cores and pushed 2,472 frames into `advisor-frames`. That day's match frames are kept in `local/advisor-frames-kept-1224` (hard links).
- **The clash ("VS") screen shows both bids** as strips of capsules, one of them the free pill. `clash_strip.py` counts them; it settles round-4 bids and open round-3 ones (marked `clash_read`). It costs about 15 ms on frames without a board, up to 1.5 s around a clash in rounds 1-2: watch the first live matches for that.
- **The night clock was not read live** in 88 of 140 rounds (moon of 185 pixels, limit 180), so Night/Day cards were advised without it. Replays of the saved JPEGs hid this.
- "BATTLE LOG" beside a name starting with "In" spelled "login": the run stopped as if signed out, twice, losing round 4 and the result.
- Draws and matches the opponent left (`left`) now have a result row; their last round is read from the OPPONENT'S TURN board. Our lifted card no longer makes a false round 4. "OZZY" got no advice for 17 s (faint title).
- Bids found as the only fit are marked `bid_inferred`. Still open: their round-4 bid in 127b40 and fa4a76; a frame about half a second after "VS" would catch most such cases.
- `matches.jsonl` was completed from these replays (`local/vod-tools/rerecord_1224.py`, backup `matches.before-rerecord-1224.jsonl`): 21 rounds new, 22 filled in, the clock corrected on 66, two wrong bids. 3,249 rounds replay.

## Tells and win chances (studied 2026-12-25; no pick changed)
- **How long an opponent thinks says nothing about a 0 bet** (143 leads in 20 Mini Macho videos, p = .5 to .7). Don't add it.
- **A quick bet panel does, in the videos:** while the opponent has a card's bet panel open, the game shows a spinning pill in the top left corner. Last panel closed within about a second: a 0 bet in 10 of 13 leads (17 of 121 otherwise) and 32 of 36 answers (12 of 99). The panel opens at 0 pillz, so a 0 bet needs no clicks. Only 13 leads from one streamer's videos; not shown for the user's opponents.
- **First live look (25 Dec evening, 5 matches, 18 rounds):** the last opening was quick (one look) in 2 rounds, both a 0 bet and both their leads against the same opponent; none of the other 16 was a 0 bet. Promising, far too few to use. **Pairing:** a round is saved when the user's next turn appears, so their next lead's panel often opens before the row's `time`. An opening after the battle belongs to the next round; pairing by `time` alone gives wrong answers.
- **Live count to 26 Dec evening (52 EFC matches, `local/tell-1225/live.py <from> <to>`):** their leads: quick 7 of 7 were 0 bets, longer 20 of 68. Their answers: quick 5 of 7, longer 10 of 70. It keeps holding for leads, the useful case, but 7 quick leads are still few. Keep counting with the same rule; ask the user before any pick uses it.
- **What it would be worth** (`local/tell-1225/worth.py`, real boards and bids): +1.0 to +1.2 points of win chance a match in the videos, about +2.5 (+-1.5) in the user's own matches, at habit share .5. More at a higher share, but part of that is the share itself.
- **Logged since 25 Dec:** `worker.js` (`watchCorner`) looks at that corner between frames, about every 0.55 s (Chrome allows two captures a second), only while it is not the user's turn; the bridge writes `local/advisor-frames/corners.jsonl` (`yellow`, `purple`, the 64x64 picture). The pill gives yellow > .07 and purple > .05, on all 84 saved frames that show it and none of 172 others of the opponent's turn. Nothing uses it for advice.
- **The test, fixed now, before any live data:** the last opening of the opponent's turn seen in exactly one look, against two or more; is the bid 0? New live EFC rounds only. In the videos at this spacing: leads about 8 of 9 against 19 of 125, answers 24 of 26 against 18 of 107. Answers show first whether it holds in this client (about one in four is quick); leads, the useful case, are about 1 in 10. Then measure the picks, and ask the user before using it.
- **Shown win chances:** over the 38 EFC matches on the current planner (from 23 Dec 15:25) round 1 showed .71 and the real score was .64, within chance; rounds 2 and 3 about 15 points too high, partly our own mistakes and misread boards. No rule error found; no other habit share picks better live. Scripts: `local/drift-1225/` (its "since 23 Dec" starts at 15:55 and misses ten matches, eight of them won; `check/` has the right start).
- **Misread boards cost more than any model change could win.** The session report now lists every suggestion made on a board that differs from the recorded one (`_misread`): 26 of 155 on 23-24 Dec, most from faults fixed since.
- **25 Dec, 20 EFC matches: 14 won, 6 lost.** One match (10:05) had no advice in round 2 and only one round recorded: Dark Kerozinn's white stars and small blue icon, on a card shrunk beside a raised one, passed for a played card. Fixed in `grey_card` (over 4,000 saved frames only that card changes).
- **26 Dec, 20 EFC matches: 11 won, 5 lost, 3 drawn, 1 result not seen** (no frames from 06:12:49 to 06:14:10, then a new run; the user flagged it). 75 of 76 rounds got advice.
  - **A bug of the game:** the 06:15 match opened with "ROUND 2" on the splash and the banner while it was round 1 (14 life, 12 pillz each); their lead showed grey with "x0 ROUND 1". Rounds were numbered 2, 2, 3, 4. The reader refused the board, so no advice in round 1. `board` now takes it for round 1 when nothing was paid or lost and no card of ours is out. Report for the user to send, with pictures: `local/bug-report-1226/`.
  - **New card:** Molch Noel (Tolvack, released 25 Dec, official page 2730; 2732 does not exist yet) was unknown and played as a card without text; added.
  - The 06:15 match was put right in `matches.jsonl` from the replay (4 rows, `rerecorded`; backup `matches.before-1226.jsonl`).
  - Open, rare (2 of 416 live rounds): the first round-4 board read after our bet is paid shows our pillz too low, so 0% shows for a second and round 3 is stored with the wrong pillz after it (06:20 match; `replays` false).
- **26 Dec, third session (13:03-14:03), 18 EFC matches: 12 won, 5 lost, 1 drawn.**
  - **Last-round bets:** the solver called 5 + Fury and 7 + Fury equal (its opponent always goes all in), though 7 + Fury also beat a bet of 4. In 15 of 60 recorded last rounds another bet was at least as good against every reply and better against some; `best_last_bet` now takes it (the user's OK, 26 Dec). None of the 15 results would have changed. The win chance shown is still the solver's.
  - **Opponent notes (the user asked):** `players.py` keeps the opponent's name and club per match in `local/players.jsonl` (never in `matches.jsonl` or git) and the HUD shows what they did before: results, usual bet per card, usual bet in this round when leading or answering. A streamer's own video rounds count for their name. Read after the answer is sent, until two frames agree. For reading only: no pick uses it.
  - **27 Dec: the panel was too much to read (the user).** `overlay.js` now shows the card and bet in large type, then "Match 78% · Round: ...", then at most one opponent line (their habit for this turn; no tally, no video count). The bridge still sends every line. Keep the panel this short; ask before adding to it.
  - **27 Dec, afternoon session (flags 13:19, 13:39, 13:48):**
    - The game bug a third time (13:19, again right after an opponent-left win): the match opened on "ROUND 2", and in the real round 2 the bar hid the pillz C-Ortez had given back (7 shown, 11 real; the stake panel showed 11). The Advisor said 5 pillz at 35%; with 11 it says 6 at 94%. `_called_two` marks such a match, `_bar_lags` = (shown, real) puts our pillz right in round 2, only when every fit agrees; the row is marked `corrected`. Report: `local/bug-report-1227/`.
    - A green-lit capsule glows whole (14 x 15): no advice in round 3 (13:48). Size limits widened for green-lit icons only.
    - 13:09: the reference box cut our "14" to "1" on a run's first frame and it was believed all match. The Advisor's reader now looks for the icons first, always.
    - 13:39: board read right (6 life against 17, 23%); reason for the flag unknown.
    - 13:12: a minute of round 3 without advice. Their raised first card's title lay under a long player name; when their other three titles all stand lower, it is the first card (`opponent_lead`, `_title_reads`).
    - 13:12 also ended 9-9 with no result saved: "After 4 rounds" at equal lives is now a draw even when the last round was not rebuilt (not when they left).
    - Still open: 13:34, rounds 3 and 4 not recorded (0 pillz left, so no choice was missed).
    - The day, 38 EFC matches: 25 won (13 of them because they left), 10 lost, 3 drawn; Jungo-Vortex 22-8-3 of it, a new deck (XU52, Dr Sheleto, Moriadanov, Synapsburg, Dregn Cr, Pr Vronkxxt, X-0DUS, Scylla Cr) 3-2. `matches.jsonl` put right for four matches (backup `matches.before-1227.jsonl`).
    - **Quick panel, 27 Dec:** leads quick 2 of 6 were 0 bets, longer 10 of 48; answers quick 4 of 8, longer 9 of 40. All live days: leads quick 9 of 13, longer 30 of 116; answers quick 9 of 15, longer 19 of 110. Still a difference, much weaker than the first 7 of 7. Not for picks yet.
  - **28 Dec, morning, 13 EFC matches: 9 won (4 left, 1 ran out of time), 4 lost**, all with Mind Games (Dregn Cr 4, X-0DUS 4, Fhtagn Ld 2, Scylla Cr 2, XU52 5, Bristone Cr 3, Moriadanov 2, Synapsburg 3). Then 10 matches against the game's AI (7 won, 2 lost, 1 drawn) with a Hive deck, saved as EFC because the popup was left on it.
    - **The starting life tells the mode** (`MODE_BY_LIFE`): 14 EFC (1,354 of 1,354), 12 tournament (96 of 96), 15 against the AI (16 of 16). The Advisor now sets the mode from it in round 1, whatever the popup says. AI opponents are left out of the player notes.
    - `matches.jsonl` put right: 43 rows of those AI matches now say `training` (backup `matches.before-1228.jsonl`).
    - Flag 07:29 (0 bet on Sunwuk0ng against Vola Dolores): no fault. 8-8 at 0 bets each and the lower star wins; a planned loss, 77% for the match against 62% with 4. The match was won.
    - 07:25: the game itself logged the user out ("Your account is connected on another device"), so that match has two ids. The last AI match (07:33) has no rounds: round 2 was bet 3 s after it opened.
    - Quick panel, 28 Dec: leads quick 1 of 2 were 0 bets, longer 5 of 20; answers quick 2 of 2, longer 4 of 18. All live days: leads quick 10 of 15, longer 35 of 136; answers quick 11 of 17, longer 23 of 128.
  - **28 Dec, second EFC session, 12 matches with Swarm Drain (Ateløps-X 3 for Sight Ld): 8 won (2 left), 3 lost, 1 drawn.** One flag (08:22) and three more faults found in the log, all fixed:
    - **Flag 08:22, no advice in round 4:** their Dope lit their pillz blue; a blue-lit capsule is two deeper blues than its digits (`lit_blue`).
    - **"100%" in round 1 (08:04):** a foil Wez Cr (yellow stars on a yellow frame) taken at 1 star 2/1 instead of 2 stars 7/2. A card whose numbers contradict its level, or a 1-star card at 14 life each, is looked at again, twice at most (`doubted`, `_doubts`).
    - **A round 4 that never was (08:13, 08:16):** the stake panel of round 3 passed for round 4's, as a 0 bet each way fitted every number. The panel prints its round: `PANEL_ROUND`. Only those two rows of 240 live matches were wrong.
    - **Kontrø Ld 4 stars read as 3 (08:15):** 161 cards have two levels with the same numbers and another ability. `by_ability` now accepts a long word with one letter wrong ("Eombusti").
    - `matches.jsonl` put right for four matches from the replays (backup `matches.before-1228b.jsonl`).
    - The game now shows a **battle log line** at the bottom during a clash ("You bet 1 pillz, your opponent 1.", "Equal attacks: Nefr0ct0n takes the round.", "Consume: ... loses 1 pillz."). Not read yet; it would give both bets and every effect in words.
  - **28 Dec, third EFC session, 10 matches (10:26 to 11:14) with Swarm Drain: 6 won (2 left), 2 lost, 2 drawn.** The deck stands at 14-5-3. The server was still on 4e927f5 (it was not restarted after bbd8dac: the compiled files show it), so two rounds were saved wrong by faults already fixed: 10:26 round 1 without our bid (7), and 10:34 round 3 as Vespine against Gonzo (really Ateløps-X against Lou, a 0 bet; for two seconds round 3's own panel showed a round 4 suggestion). bbd8dac reads both right; `local/matches.jsonl` corrected (backup `local/matches.before-1228c.jsonl`, 2 rows).
    - In replays, saved pictures are compressed: the white stars of foil Ld cards (10:49, Bapho Ld) cannot be counted there with old or new code, while the live picture read at the first look. Not a fault.
    - Quick panel, all live days through 28 Dec: leads quick 11 of 16 were 0 bets, longer 44 of 168; answers quick 17 of 25, longer 31 of 153.
  - Fixed: a paid board that stood still for two frames was advised on and logged as the round's start (`_steady`); a draw was lost because the result screen's lives were still moving in (`RESULT_LOOKS`).
  - **Game bug, second time (13:28:39 match):** it too opened on "ROUND 2" with nothing played, straight after an opponent-left win (2 of about 20 such starts since 24 Dec). The new reader advised it correctly. After X-0DUS lost and recovered 2 pillz the top bar showed 10 all through the next round, the stake panel 12; the Advisor believed 10 (same bet either way, 31% shown instead of 47%). Not worked around. Report for the user to send: `local/bug-report-1226-second/`.
  - `matches.jsonl` put right (backup `matches.before-1226c.jsonl`): the draw and its last round added, three wrong pillz numbers corrected.
  - **The user's deck (65-34-9), card by card:** hands with Jean scored 56% (60 matches), without 74% (47); the solver, on the same hands, also rates Jean lowest (-7 points) and Forty2 highest. The gap is about two standard errors and the worst of eight, so partly luck. In the same 60 matches with Jean replaced (`local/deck-1226/swap.py`, run with PYTHONPATH=.): Fhtagn Ld 2 +4.4 points (+-2.2), Taka 2 +4.0 (+-1.3), Solykra 2 +2.8 (+-2.0), KinGreow 2 +2.6; for Dark Sylth nothing better in 7 tries. Suggested: Fhtagn Ld 2 for Jean (an opponent used it in EFC on 26 Dec). Solver points overstate a hand's real effect: check against the record after 40-50 matches.
- **26 Dec, second session, 9 EFC matches: 5 won, 4 lost.** No misread board. The flag (07:53) was no fault: "Est. Win: 78%" stood beside a 0 bet that could not win its round (8 against Magistrado's 7 + 17 life). The HUD now says "Win match", and "This round:" what the move does in this round where that is sure (`round_outlook`; display only).
  - **Pauses:** twice that day the game's window was out of view for over a minute (81 and 97 s) and the run started afresh: a result, a round and the running effects were lost. The extension now keeps the run for 5 minutes, and the session first compares the 8 titles with the hands it knows (`pictures_missed`, `_after_pause`): 6 or more is the same match, else a new one. A result screen after 100 s or more is not credited to the old match. **Needs the extension reloaded.**
  - A round recorded from their turn over the next board was written again by `_record_final` when they left there (2 of 9 matches). Fixed.
  - `matches.jsonl` put right: the 07:50 match joined again (round 3 added from the replay), two double rows dropped; backup `matches.before-1226b.jsonl`.
- **EFC points:** about +23 to +30 for a win, -22 to -26 for a loss, 0 for a draw (the user, and the end screens of 24 Dec). So a draw is worth half a win, as the solver has it.
- **18 Mini Macho matches (40 rows) were stored with the wrong player going first**, and three bids were wrong; corrected on 25 Dec with the user's OK (`lead_corrected`, `bid_corrected`; backup `local/matches.before-lead-1225.jsonl`). The bid table was not refitted for so few rows. Seen in the videos; other sources look clean (141 rounds fit only the stored order, 1 only the opposite). Script: `local/lead-1225/repair.py` (done; don't run it again, it would flip them back).

## Next steps
0. **New model, trained on realistic hands: finished 2026-12-13, tied, not live.** Over 3,993 fresh deals it scored 50.0% (+-1.0) against the live model; against human-style play it scored 76.6% and the live model 78.1% (+-1.4 each, 1,495 deals). `real-check` on the same 6,274 real moves was mixed: same card 51.9% vs 52.6% for the live model, average bid gap 1.80 vs 1.78, rounds won when its card was played 53.0% vs 52.3%. So realistic hands did not lift it either; don't repeat this run without changing the model or its inputs. Files in `local/realhands/` (`bigduel.log`, `real-check-live.json`, `real-check-new.json`).
   - **Heavy jobs pause while the user plays:** start them with `python local/vod-tools/yield_to_play.py <command>`. The training ran during live matches and readings came every 3-4 s instead of about 2 (12 matches, none with all four rounds recorded).
   - **Reading speed:** each line of `local/advisor-frames/readings.jsonl` now has `wait` (capture until the bridge has the frame) and `read` (bridge) in seconds. On a quiet machine the read is about 0.6 s; find out where the rest goes. Rounds the user leads and plays within 2-3 s are missed.
1. **Live matches.** Read `local/session-report.md` after the user plays; look first at rounds without advice and at win chances of 0% or 100%. Fix what it shows.
   - **Confirm the 12-21 fixes live** (after a server restart): round-4 rows with `unread`, and round 3/4 rows in matches where they lead round 4.
   - **Confirm the round-4 fixes live.** Check `local/session-report.md` for round-4 rows (`final`) and results. Play a match that the user leads in round 4, then check `local/advisor-frames/readings.jsonl` on the desktop for a "round 4" suggestion while the stake panel is open.
2. **Replay from the main folder only.** The trained model is `local/value_model.npz` in the folder the command runs from. `ur-dev` has no copy, so a replay or `real-check` run there quietly falls back to simulations and gives different advice (checked 2026-12-11: the live round-3 advice, Dr Sheleto with 1 pillz, was the model's; the 'different' replay was the simulation). The same board always gets the same advice.
3. **First frame of a match:** it still takes about 2 s, mostly reading each card's power and damage.
4. **Opponent model:** its bid side works (held-out log-likelihood −2.01 vs −2.59 for the default). Its card side doesn't, and more video moves won't fix it (checked 2026-12-12 on 4,247 rows):
   - A model on power, damage, stars, clan bonus, matchups, lead and round gained only +0.002 over random. That's noise.
   - "Plays like the Advisor, 20% of the time" gained +0.037, the best found. It needs a planner run per simulated move, too slow for rollouts.
   - So don't chase card prediction. After merging new video rows, refit the bids (`human-policy`) and check with `real-check`.
5. **Mini Macho: done (2026-12-12).** 334 rounds merged, bids refit, `real-check` unchanged within noise (picks matched 38.8 / 44.0 / 60.3% in rounds 1-3).
   - Bids come from the "xN" badge on a played card (N = bid + 1). Only badge misreads seen on video are corrected (`BADGE_MISREADS` in `recorder.py`).
6. **WMDSapphire: done (2026-12-13).** The merged rows were replaced with the re-read ones (1,547 rounds).
   - All 82 early knock-outs from the other videos were checked against the video: 79 right, 3 wrong (all Mini Macho, the wrong card was guessed), now fixed.
   - 14 rows had wrong running effects (Poison, Heal, Dope) after a bid was corrected. Fixed, and the recorder now takes them from the engine. `local/vod-tools/effects_audit.py` should list none.
   - **"The only value that fits the engine" is not proof.** Cards change after a video is made (Porcusite, Dookor, Yolow), and then the engine's only fit is a wrong one. Check against the video.
7. **Older videos show cards with other stats than today's catalog** (Dark Lumia is 8/2 in one, 7/4 now). Those rounds don't replay and are left out of `real-check`.
8. **Video reader:** French client videos aren't supported yet.

## Main files
- `urban_rivals/vision.py`:
  - `CanvasReader`: the board reader, including `grey_card` and the HUD reader `_located_resources`.
  - `VisionSession`: the per-frame logic, including the round-4 advice in `_last_round_lead`.
  - `_RememberedOCR`: the memory that stops unchanged parts of the screen being read twice.
- `urban_rivals/vod.py`: the video readers and `AdvisorReader`, the live reader for the newer layouts.
- `urban_rivals/bridge.py`: the local server the extension talks to. It saves every Advisor frame.
- `urban_rivals/planner.py`, `exact.py`, `round_two.py`: decision-making. `value_model.py`, `selfplay.py`: the older network (round 1 only when no round-1 network is installed) and duels.
- `urban_rivals/real_check.py`: the real-player check.
- `browser-extension/`: `worker.js`, `overlay.js`, `popup.js`.
