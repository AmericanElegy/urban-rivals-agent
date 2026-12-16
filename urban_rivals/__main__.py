import argparse
import json
import random
import sys
import time
from pathlib import Path
from dataclasses import asdict
from .engine import resolve, legal_moves
from .io import load_state
from .solver import advise


def sample(advice, rng):
    return rng.choices(advice.moves, weights=advice.probabilities, k=1)[0]


def main():
    parser = argparse.ArgumentParser(description="Urban Rivals local strategy agent")
    parser.add_argument("command", choices=("advise", "simulate", "serve", "inspect", "replay", "verify-match", "verify-log", "coverage", "reference",
                                                 "selfplay", "train-value", "arena", "improve", "vod", "vod-stats", "human-policy", "session-report", "real-check", "deck-check"))
    parser.add_argument("state", nargs="?", help="State JSON, canvas PNG, or manifest for the selected command")
    parser.add_argument("--side", type=int, choices=(0, 1), default=0)
    parser.add_argument("--observed-card", type=int)
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--games", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--execute", action="store_true", help="Allow extension clicks; serve defaults to inspect only")
    parser.add_argument("--reuse-pairing-token", action="store_true", help="Reuse the existing local token for a diagnostic server restart")
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--output", default="local", help="Local canvas/receipt directory")
    parser.add_argument("--epochs", type=int, default=8, help="train-value: passes over the data")
    parser.add_argument("--deals", type=int, default=400, help="deck-check: matches played per deck")
    parser.add_argument("--hours", type=float, default=12.0, help="session-report: how far back to look")
    parser.add_argument("--generations", type=int, default=3, help="improve: model-plays-model rounds")
    parser.add_argument("--opponent", choices=("self", "human"), default="self",
                        help="improve: who the live model plays (itself or the human-style policy)")
    parser.add_argument("--shards", type=int, default=5, help="improve: files per generation")
    parser.add_argument("--keep", type=int, default=1, help="improve: earlier generations' games kept for training")
    parser.add_argument("--workers", type=int, help="selfplay: CPU processes (default: all but one)")
    parser.add_argument("--out", default=str(Path("local") / "matches.jsonl"), help="vod: rows are appended here")
    parser.add_argument("--fps", type=float, default=2.0, help="vod: frames read per second of video")
    parser.add_argument("--debug-dir", help="vod: save the board read for each recorded round here")
    parser.add_argument("--mode", default="vod", help="vod: game mode written on each row (e.g. efc)")
    parser.add_argument("--start", type=float, default=0.0, help="vod: first second of video to read")
    parser.add_argument("--end", type=float, help="vod: last second of video to read")
    parser.add_argument("--client", default="auto", choices=("auto", "world", "modern"), help="vod: which web client the video shows")
    args = parser.parse_args()
    try:
        if args.command=="human-policy":
            # python -m urban_rivals human-policy [rows.jsonl]: fit the rollout
            # policy to real opponents; saved only if it predicts held-out
            # matches better than the default rollouts (use: UR_AGENT_ROLLOUT=human).
            from . import human_policy
            from .recorder import load_rounds
            rows=load_rounds(args.state or Path("local") / "matches.jsonl")
            result=human_policy.compare(rows)
            human,base=result["human"],result["rollout"]
            print(f"held out {result['test_matches']} of {result['train_matches']+result['test_matches']} matches, "
                  f"{human['moves']} moves ({human['card_moves']} with known card choice)")
            print(f"  mean log-likelihood  card: human {human['card']:.3f}  rollouts {base['card']:.3f}")
            print(f"                       bid:  human {human['bid']:.3f}  rollouts {base['bid']:.3f}")
            if human["bid"]>base["bid"]:
                model=human_policy.fit(rows)
                part="cards and bids"
                if not human["card"]>base["card"]:
                    # Keep what wins: fitted bids, default (uniform) card choice.
                    model=human_policy.bids_only(model)
                    part="bids only; cards as the default rollouts"
                human_policy.save(model)
                print(f"saved {human_policy.DEFAULT_PATH} ({part}, fitted on {model['rows']} moves); "
                      "set UR_AGENT_ROLLOUT=human to use it")
            else:
                print("not saved: it does not predict real bids better than the default rollouts")
            return
        if args.command=="real-check":
            # python -m urban_rivals real-check [rows.jsonl]: the Advisor's picks
            # against real players' moves in the videos (UR_AGENT_VALUE_MODEL picks the model).
            from .real_check import check, load
            rows,results=load(args.state or Path("local") / "matches.jsonl")
            print(json.dumps(check(rows,results),indent=2))
            return
        if args.command=="vod-stats":
            # python -m urban_rivals vod-stats [rows.jsonl]: how real players bid.
            from .human_stats import report
            from .recorder import load_rounds
            print(report(load_rounds(args.state or Path("local") / "matches.jsonl")))
            return
        if args.command=="vod":
            # python -m urban_rivals vod <video> [--out local/matches.jsonl] [--fps 2] [--debug-dir local/vod-debug]
            # Reads a recorded match video; never clicks and never goes online.
            if args.state is None:
                raise ValueError("vod requires a video file")
            if not Path(args.state).is_file():
                raise ValueError(f"no such video: {args.state}")
            if args.fps<=0:
                raise ValueError("--fps must be positive")
            from .vod import scan, table
            rows=scan(args.state,args.out,args.fps,args.debug_dir,args.mode,args.start,args.end,client=args.client)
            print(table(rows))
            print(f"{sum(r['type']=='round' for r in rows)} rounds, "
                  f"{sum(r['type']=='result' for r in rows)} results appended to {args.out}")
            return
        if args.command=="selfplay":
            # python -m urban_rivals selfplay --games 200000
            from .selfplay import generate
            out=Path(args.output)/"selfplay.npz"; out.parent.mkdir(parents=True,exist_ok=True)
            print(json.dumps(generate(args.games,str(out),args.workers,args.seed),indent=2))
            return
        if args.command=="train-value":
            # python -m urban_rivals train-value   (uses the NVIDIA GPU when PyTorch sees it)
            from .train_value import train
            data=args.state or str(Path(args.output)/"selfplay.npz")
            # Trains a candidate; `arena` promotes it only if it holds up in play.
            print(json.dumps(train(data,str(Path(args.output)/"value_model-candidate.npz"),args.epochs),indent=2))
            return
        if args.command=="improve":
            # python -m urban_rivals improve --games 25000 --generations 3 [--opponent human]
            # The live model plays itself; a model trained on those games
            # replaces it only if it wins head-to-head.
            from .selfplay import improve
            history=improve(args.generations,args.games,args.shards,workers=args.workers,epochs=args.epochs,
                            folder=args.output,seed=args.seed,log=lambda m: print(m,flush=True),
                            keep=args.keep,opponent=args.opponent)
            print(json.dumps(history,indent=2))
            return
        if args.command=="arena":
            # python -m urban_rivals arena --games 50  (trained model vs rollouts, both seats)
            from .selfplay import arena
            print(json.dumps(arena(args.games,args.seed),indent=2))
            return
        if args.command=="reference":
            if not args.state:raise ValueError("reference requires a card name")
            from .reference_database import lookup_reference
            print(json.dumps(lookup_reference(args.state),indent=2))
            return
        if args.command=="coverage":
            from .coverage import catalog_coverage
            result=catalog_coverage()
            report=Path(args.output)/"catalog-coverage.json"
            report.parent.mkdir(parents=True,exist_ok=True)
            report.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
            print(json.dumps({k:v for k,v in result.items() if k not in {
                "clans","rejected_cards","rejection_reasons","gap_category_examples"}},indent=2))
            print(f"Full report: {report}")
            return
        if args.command=="verify-log":
            if args.state is None:
                raise ValueError("verify-log requires a battle-log manifest JSON")
            from .replay import verify_battle_log
            result=verify_battle_log(args.state)
            print(json.dumps(result,indent=2))
            if not result["passed"]:
                parser.exit(1)
            return
        if args.command=="verify-match":
            if args.state is None:
                raise ValueError("verify-match requires a recorded-match manifest JSON")
            from .replay import verify_match
            result=verify_match(args.state,output_path=str(Path(args.output)/"match-verification.json"))
            print(json.dumps({"passed":result["passed"],"rounds":[{k:c[k] for k in ("id","passed","seconds","error") if k in c} for c in result["cases"]],"report":str(Path(args.output)/"match-verification.json")},indent=2))
            if not result["passed"]:
                parser.exit(1)
            return
        if args.command=="replay":
            if args.state is None:
                raise ValueError("replay requires a labeled manifest JSON")
            from .replay import replay
            result=replay(args.state,output_path=str(Path(args.output)/"ocr-replay-report.json"))
            print(json.dumps({"passed":result["passed"],"groups":result["groups"],"missing":result["missing"]},indent=2))
            if not result["passed"]:
                parser.exit(1)
            return
        if args.command == "inspect":
            if args.state is None:
                raise ValueError("inspect requires a saved canvas PNG")
            from .vision import CanvasReader
            from PIL import Image
            report=CanvasReader().diagnostics(Image.open(args.state).convert("RGB").resize((1318,744)))
            print(json.dumps(report,indent=2,ensure_ascii=True))
            return
        if args.command == "deck-check":
            # python -m urban_rivals deck-check ["X-0DUS 4, Dr Sheleto 2, ..."]: the deck (by default
            # the one last played live) against recorded opponents, and swaps worth making.
            from .deck_check import check
            path = Path("local") / "matches.jsonl"
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            report = check(rows, args.state, args.deals, args.workers)
            out = Path("local") / "deck-check.md"
            out.write_text(report, encoding="utf-8")
            print(report + f"\nSaved to {out}")
            return
        if args.command == "session-report":
            from .session_report import write
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="replace")
            print(write(args.output, args.hours))
            return
        if args.command == "serve":
            from .bridge import serve
            serve(port=args.port,execute=args.execute,output=args.output,reuse_token=args.reuse_pairing_token)
            return
        if args.state is None:
            raise ValueError("advise/simulate require a JSON state file")
        if args.iterations < 1 or args.games < 1:
            raise ValueError("Iterations and games must be positive")
        state = load_state(args.state)
        rng = random.Random(args.seed)
        start = time.perf_counter()
        if args.command == "advise":
            advice = advise(state, args.side, args.observed_card, args.iterations)
            choices = sorted(zip(advice.moves, advice.probabilities), key=lambda x: -x[1])
            print(json.dumps({"horizon": "one round; heuristic continuation",
                              "value": advice.value, "equilibrium_gap": advice.gap,
                              "sampled_move": asdict(sample(advice, rng)),
                              "strategy": [{**asdict(m), "name": state.players[args.side].hand[m.card].name,
                                            "probability": p} for m, p in choices if p > .001],
                              "seconds": time.perf_counter() - start}, indent=2))
        else:
            outcomes = [0, 0, 0]
            for game in range(args.games):
                current = state
                while not current.terminal:
                    leader = current.leader
                    # Agent controls side 0; legal random opponent is a smoke-test baseline.
                    if leader == 0:
                        a = sample(advise(current, 0, iterations=args.iterations), rng)
                        b = rng.choice(legal_moves(current, 1))
                    else:
                        b = rng.choice(legal_moves(current, 1))
                        a = sample(advise(current, 0, b.card, args.iterations), rng)
                    before = current
                    current = resolve(current, a, b)
                    print(json.dumps({"game": game + 1, "round": before.round,
                                      "moves": [asdict(a), asdict(b)],
                                      "life": [p.life for p in current.players],
                                      "pillz": [p.pillz for p in current.players]}))
                a, b = current.players
                outcomes[0 if a.life > b.life else 1 if a.life < b.life else 2] += 1
            print(json.dumps({"wins": outcomes[0], "losses": outcomes[1], "draws": outcomes[2],
                              "seconds": time.perf_counter() - start,
                              "opponent": "uniform legal random; not a strength benchmark"}))
    except (ValueError, KeyError, TypeError, OSError, ImportError) as error:
        parser.exit(2, f"Cannot run: {error}\n")


if __name__ == "__main__":
    main()
