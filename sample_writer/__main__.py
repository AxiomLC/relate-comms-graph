"""build / append / capture / clean. See `config` for every knob."""
from __future__ import annotations

import argparse
import shutil
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from random import Random

from datetime import datetime

from . import config, plan as plan_module, schedule, world as world_module
from .uniquify import Filer
from .writers import MODULES


def _make_world(seed: int | None, say: Callable[[str], None]):
    world = world_module.build(seed)
    say(f"world      seed={world.seed} people={len(world.people)} "
        f"cross-platform={world.multi_platform_share():.0%}")
    return world


def build(seed: int | None = None, platforms: list[str] | None = None,
          clean: bool = True, huge: bool = False, filer: Filer | None = None,
          log: Callable[[str], None] | None = None,
          append: bool = False) -> list[str]:
    """Write the chosen platforms into `out/<platform>/`.

    `clean=True` (the default) wipes each chosen platform before writing — this replaces
    the set. `clean=False` keeps whatever is already there.
    """
    say = log or (lambda _line: None)
    started = time.perf_counter()
    filer = filer or Filer(False)

    # **`append` reuses the previous run's clock.** The seed comes from the saved
    # schedule, because that is the world `out/` already holds — extending a different
    # seed would put two worlds in one folder.
    #
    # `--seed` is therefore a GUARD, not a selector: passing one that disagrees with the
    # saved world is refused rather than ignored, so a typo cannot silently extend the
    # wrong world. Omitting it is the normal case.
    saved = schedule.load(config.OUT_DIR) if append else None
    if append:
        if saved is None:
            say("append     no .schedule.json beside out/ — nothing to extend.\n"
                "           run a plain build first (e.g. python -m sample_writer --seed 5)")
            return []
        saved_seed = int(saved.get("seed", config.SEED))
        if seed is not None and seed != saved_seed:
            say(f"append     REFUSED: out/ holds seed {saved_seed}, but --seed {seed} "
                "was given.\n"
                "           Append extends the world already in out/. To build a "
                "different world,\n"
                "           delete .schedule.json and run a plain build.")
            return []
        seed = saved_seed
        say(f"append     extending seed={seed} from {saved.get('end', '?')}")

    world = _make_world(seed, say)
    # **Where the new stretch begins.** Everything `append` adds — messages on existing
    # threads, and brand-new threads — is drawn between the previous run's END and this
    # run's END. Without it the additions landed anywhere in the world, so they were
    # older than the store's watermark and the delta dropped every one.
    if saved is not None:
        try:
            world.append_from = datetime.fromisoformat(str(saved.get("end")))
        except (TypeError, ValueError):
            world.append_from = None
    chosen = platforms or [p for p in config.PLATFORMS if p in MODULES]

    if clean:
        for name in chosen:
            kind = MODULES[name].KIND
            # **The roots this platform actually writes to, in both layouts.** A nested
            # platform owns `out/<kind>/`; a flat one owns one `out/<artifact>/` per
            # variant. `alternate_payload/` is shared, so its per-artifact folders are
            # removed by name — never the directory itself, which would wipe platforms
            # that were not chosen.
            targets: list[Path] = []
            if kind in config.NESTED_PLATFORMS:
                targets.append(config.OUT_DIR / kind)
            else:
                for artifact in config.ARTIFACTS[kind]:
                    if artifact not in config.ALTERNATE_VARIANTS.get(kind, ()):
                        targets.append(config.OUT_DIR / f"{kind}_{artifact}")
            for variant in config.ALTERNATE_VARIANTS.get(kind, ()):
                targets.append(
                    config.OUT_DIR / config.ALTERNATE_DIR / f"{kind}_{variant}"
                )
            for target in targets:
                if target.exists():
                    shutil.rmtree(target)

    written: list[str] = []
    plans = []
    for name in chosen:
        module = MODULES[name]
        rng = Random(f"{world.seed}:{name}:plan")
        plan_obj = plan_module.plan(world, name, rng, huge=huge, saved=saved)
        plans.append(plan_obj)

        threads = len(plan_obj.threads)
        messages = plan_module.total_messages([plan_obj])
        say(f"{name:<10} {threads:>3} threads {messages:>6} messages")

        # **Flat: the artifact name IS the folder name.** A writer always joins
        # `<root>/<artifact>`, so passing `out/` itself yields `out/linkedin_zip/`,
        # `out/messenger_zip/`, `out/sms_xml/`, `out/whatsapp_html/` — one folder per
        # payload, named exactly what is inside it. `NESTED_PLATFORMS` is the exception:
        # email, outlook and telegram keep a platform folder because they hold more than
        # one thing (a tree, a file, or two exports).
        nested = module.KIND in config.NESTED_PLATFORMS
        base = config.OUT_DIR / module.KIND if nested else config.OUT_DIR
        base.mkdir(parents=True, exist_ok=True)

        # Rarities go to `alternate_payload/`, flattened the same way. The split is
        # decided here, not in each writer: `config.ALTERNATE_VARIANTS` names the ones
        # that are not the shape a user actually receives.
        alternate = config.ALTERNATE_VARIANTS.get(module.KIND, ())
        alt_root = config.OUT_DIR / config.ALTERNATE_DIR
        produced = module.write(
            plan_obj, world,
            lambda variant: (alt_root if variant in alternate else base),
            filer,
        )
        written.extend(str(p) for p in produced)
        # Aggregate per artifact variant: a whatsapp dialect writes one file per chat,
        # which is 20+ lines of noise. One summary line per variant keeps the log usable.
        by_variant: dict[Path, list[Path]] = defaultdict(list)
        for p in produced:
            by_variant[p.parent if p.is_file() else p].append(p)
        for folder, paths in by_variant.items():
            rel = folder.relative_to(config.OUT_DIR)
            if len(paths) == 1:
                only = paths[0]
                if only.is_dir():
                    say(f"{'':<10} -> {rel}\\  ({len(list(only.rglob('*')))} files)")
                else:
                    say(f"{'':<10} -> {rel / only.name}")
            else:
                say(f"{'':<10} -> {rel}\\  ({len(paths)} files)")

    notes = plan_module.assert_contract(plans, huge=huge, world=world)
    for note in notes:
        say(f"{'':<10} - {note}")

    # The clock is written LAST, after the contract passed: a failed build must not
    # leave a schedule that a later `append` would extend from.
    clock = {t.key: t.times for plan_obj in plans for t in plan_obj.threads if t.times}
    target = schedule.save(config.OUT_DIR, seed=world.seed, start=world.start,
                           end=world.end, threads=clock)
    say(f"{'':<10} clock -> {target.name} ({len(clock)} threads)")

    elapsed = time.perf_counter() - started
    say(f"done       {len(written)} files, "
        f"{plan_module.total_messages(plans)} messages, {elapsed:.2f}s -> {config.OUT_DIR}")
    return written


def clean() -> None:
    if config.OUT_DIR.exists():
        for entry in config.OUT_DIR.iterdir():
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sample_writer")
    parser.add_argument("command", nargs="?", default="build",
                        choices=["build", "append", "clean", "capture", "knobs"])
    parser.add_argument("--seed", type=int, default=None,
                        help="world seed (default: config.SEED)")
    parser.add_argument("--default", action="store_true",
                        help="explicit: default seed, every platform, wipe->write")
    parser.add_argument("--platform", nargs="+", dest="platforms", default=None,
                        help="only these platforms (space-separated, e.g. --platform sms telegram)")
    parser.add_argument("--huge", action="store_true",
                        help="also emit the 1,600-message thread (UNDESIRABLES §9b)")
    parser.add_argument("--in", dest="in_dir", default=None)
    args = parser.parse_args(argv)

    if args.default:
        args.seed = None
        args.platforms = None

    if args.command == "clean":
        clean()
        print(f"cleaned {config.OUT_DIR}")
        return 0

    if args.command == "knobs":
        for name in dir(config):
            if name.isupper():
                print(f"{name:<28} {getattr(config, name)!r}")
        return 0

    if args.command == "capture":
        from . import capture
        print(capture.run(args.in_dir))
        return 0

    try:
        if args.command == "build":
            # build is the wipe->write command; the default of `clean=True` replaces
            # the chosen platforms as a set.
            build(seed=args.seed, platforms=args.platforms, huge=args.huge, log=print)
        elif args.command == "append":
            # Same world, later clock. Reuses the saved schedule so the old week is
            # byte-identical and only the new messages are new.
            build(seed=args.seed, platforms=args.platforms, huge=args.huge, log=print,
                  append=True)
    except AssertionError as error:
        # A missing mandated shape is a generator bug, not a user error. Say what and
        # where, without a traceback.
        print("\nCONTRACT FAILED — the output would not exercise these app switches:")
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
