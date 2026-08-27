"""CLI.

Every state now has a registered worker, including the paid ones -- voicing,
visualizing and publishing all run under `tick`. (An earlier version of this
docstring said they did not, which made `tick` look safe to run casually. It is
not.) Nothing spends money unless ENGINE_LIVE is set; see engine/spend.py.

`advance` still exists for driving a video by hand when you want to.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from sqlalchemy import desc, select

from engine import db, pipeline, profiles, schema
from engine import llm as llm_mod
from engine import niche as niche_mod
from engine.profiles.importer import import_yaml_as_workspace
from engine.renderers import ken_burns  # noqa: F401
from engine.states import GATES, State

# Importing the worker modules is what registers them with the tick loop.
from engine.workers import (  # noqa: F401
    factcheck,
    publishing,
    rendering,
    script,
    topics,
    visualizing,
    voicing,
)


def _maybe_dry_run(args) -> bool:
    """--dry-run: canned LLM responses, and no paid provider may be reached.

    The flag used to only swap the LLM while claiming "no spend" -- a video in
    voicing/visualizing/publishing still made real, billable calls. Clearing
    ENGINE_LIVE is what actually makes that true; see engine/spend.py.
    """
    if getattr(args, "dry_run", False):
        from engine import fixtures, spend
        spend.set_live(False)
        llm_mod.set_default(fixtures.llm())
        return True
    return False


def cmd_init(args) -> int:
    db.create_all()
    cfg_raw = niche_mod.load(args.niche)
    project_id = f"project-{args.channel}"
    with db.tx() as conn:
        exists = conn.execute(
            select(schema.channels.c.id).where(schema.channels.c.id == args.channel)
        ).first()
        if not exists:
            conn.execute(schema.projects.insert().values(
                id=project_id, display_name=cfg_raw["display_name"],
                platform="youtube", timezone="UTC", status="active",
            ))
            conn.execute(
                schema.channels.insert().values(
                    id=args.channel, display_name=cfg_raw["display_name"],
                    niche_key=cfg_raw.key, platform_accounts={},
                    project_id=project_id,
                    # claim() filters on status=='ready'. Without this the channel is
                    # created as 'draft' and tick() silently claims nothing.
                    status="ready",
                )
            )
        # See importer.import_yaml_as_workspace: the workspace profile is
        # global, so initialising a second channel must not re-point the first.
        import_yaml_as_workspace(conn, args.niche, only_if_absent=True)
        version_id = profiles.pin(conn, args.channel)
    cfg = profiles.resolve_for_channel(args.channel)
    print(f"db ready at {db.url()}")
    print(f"channel {args.channel!r} -> project {cfg.project_id} "
          f"(config v{version_id}, hash {cfg.content_hash})")
    return 0


def cmd_propose(args) -> int:
    dry = _maybe_dry_run(args)
    embed = None
    if dry:
        from engine import fixtures
        embed = fixtures.embed
    elif args.no_dedupe:
        embed = None
    batch = topics.propose_batch(args.channel, n=args.n, embed=embed)
    print(f"batch {batch} queued at gate1" + ("  [dry-run, no spend]" if dry else ""))
    return 0


def cmd_tick(args) -> int:
    dry = _maybe_dry_run(args)
    n = pipeline.tick(limit=args.limit, ticker_id=f"cli-{os.getpid()}")
    print(f"advanced {n}" + ("  [dry-run]" if dry else ""))
    return 0


def cmd_seed_examples(args) -> int:
    """Load placeholder few-shot examples so a dry run isn't generating from an
    empty pool. Replace these with your own writing -- see DESIGN.md §5."""
    from engine import fixtures
    ex = schema.script_examples
    with db.tx() as conn:
        row = conn.execute(
            select(schema.channels.c.project_id).where(
                schema.channels.c.id == args.channel
            )
        ).first()
        if not row or not row[0]:
            print(f"channel {args.channel!r} is not bound to a project")
            return 1
        project_id = str(row[0])
        existing = conn.execute(
            select(ex.c.id).where(ex.c.project_id == project_id, ex.c.source == "seed")
        ).all()
        if existing and not args.force:
            print(f"{len(existing)} seed examples already present; --force to re-add")
            return 0
        for form_key, body in fixtures.PLACEHOLDER_EXAMPLES:
            conn.execute(ex.insert().values(
                project_id=project_id, form_key=form_key, body=body,
                source="seed", weight=1.0,
            ))
    print(f"seeded {len(fixtures.PLACEHOLDER_EXAMPLES)} PLACEHOLDER examples for {project_id}")
    print("  these are filler. replace them with your own scripts before you ship.")
    return 0


def cmd_demo(args) -> int:
    """Zero-cost end-to-end: init, seed, propose, and walk one video to Gate 2.
    Then `make ui` and everything is populated."""
    args.dry_run = True
    _maybe_dry_run(args)
    from engine import fixtures

    cmd_init(args)
    cmd_seed_examples(argparse.Namespace(channel=args.channel, force=False))
    topics.propose_batch(args.channel, n=6, embed=fixtures.embed)

    v = schema.videos
    with db.tx() as conn:
        ids = [r[0] for r in conn.execute(
            select(v.c.id).where(v.c.state == State.TOPIC_PROPOSED.value)
            .order_by(v.c.created_at).limit(2)
        ).all()]
    for vid in ids:                      # push two through Gate 1 automatically
        pipeline.gate_action(vid, "approve", seconds=8, note="[demo]")
    for _ in range(6):
        if pipeline.tick(limit=10, ticker_id=f"cli-{os.getpid()}") == 0:
            break

    print()
    cmd_board(args)
    print("\nnow run:  make ui        (then open http://localhost:8000)")
    counts = pipeline.board()
    print(
        f"Gate 1 has {counts[State.TOPIC_PROPOSED.value]} topics waiting, "
        f"Gate 2 has {counts[State.SCRIPT_REVIEW.value]} scripts with fact-checks."
    )
    return 0


def cmd_board(args) -> int:
    counts = pipeline.board()
    width = max(len(k) for k in counts)
    for state in State:
        c = counts[state.value]
        gate = "  <-- YOU" if state in GATES and c else ""
        if c or state in GATES:
            print(f"{state.value:<{width}}  {c:>3}{gate}")
    return 0


def cmd_gate(args) -> int:
    new = pipeline.gate_action(
        args.video, args.action, note=args.note, seconds=args.seconds
    )
    if args.action == "approve" and new is State.SCRIPT_APPROVED:
        promoted = script.promote_to_examples(args.video)
        if promoted:
            print(f"promoted edited script to example pool (id {promoted})")
    print(f"{args.video} -> {new.value}")
    return 0


def cmd_advance(args) -> int:
    """Manual transition, for the steps that have no worker yet."""
    with db.tx() as conn:
        pipeline.transition(conn, args.video, State(args.to))
    print(f"{args.video} -> {args.to}")
    return 0


def cmd_show(args) -> int:
    v, sv, t = schema.videos, schema.script_versions, schema.topics
    with db.tx() as conn:
        row = conn.execute(
            select(v, t.c.title, t.c.angle)
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(v.c.id == args.video)
        ).one()
        versions = conn.execute(
            select(sv.c.n, sv.c.source, sv.c.word_count, sv.c.body)
            .where(sv.c.video_id == args.video).order_by(desc(sv.c.n))
        ).all()
    print(json.dumps({
        "id": row.id, "state": row.state, "form": row.form_key,
        "title": row.title, "angle": row.angle,
        "cost_cents": row.cost_cents, "attempts": row.attempts,
        "last_error": row.last_error,
    }, indent=2, default=str))
    for ver in versions:
        print(f"\n--- v{ver.n} ({ver.source}, {ver.word_count}w) ---\n{ver.body}")
    return 0


def cmd_retry(args) -> int:
    with db.tx() as conn:
        pipeline.retry(conn, args.video)
    print(f"{args.video} retrying")
    return 0


def cmd_budget_ack(args) -> int:
    from engine import budget_ops

    with db.tx() as conn:
        count = budget_ops.acknowledge(conn, args.channel, user_id=None)
    print(f"acknowledged {count} overrun(s) on {args.channel}")
    return 0


def cmd_validate(args) -> int:
    try:
        cfg = niche_mod.load(args.niche)
    except niche_mod.ConfigError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    print(f"{cfg.key} ok  hash={cfg.content_hash}  forms={len(cfg.forms)}  "
          f"renderer={cfg.renderer()}")
    return 0


def cmd_preflight(args) -> int:
    """Everything that must be true before a channel can run, checked at once.

    Exit 0 = safe to run live. Exit 1 = at least one blocking problem.
    """
    from engine import preflight

    problems = preflight.run(args.channel)
    for prob in problems:
        print(prob, file=sys.stderr if prob.severity == "error" else sys.stdout)

    blocking = preflight.errors(problems)
    if blocking:
        print(f"\n{len(blocking)} blocking problem(s); not safe to run live.", file=sys.stderr)
        return 1
    warnings = len(problems)
    suffix = f" ({warnings} warning(s))" if warnings else ""
    print(f"\npreflight passed for {args.channel}{suffix}")
    return 0


def cmd_credentials_import_youtube(args) -> int:
    from engine.credentials import CredentialService

    names = ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")
    if any(not os.environ.get(name) for name in names):
        print("youtube credential environment is incomplete", file=sys.stderr)
        return 1
    CredentialService().put_youtube(
        channel_id=args.channel,
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        project_id=args.project_id,
        account_id=args.account_id,
        account_handle=args.account_handle,
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube.readonly",
        ],
    )
    print(
        f"stored youtube credential for channel={args.channel} "
        f"project={args.project_id} account={args.account_id}"
    )
    return 0


def cmd_credentials_import_instagram(args) -> int:
    """One-time import of a long-lived Instagram token into the credential store.

    The token is the only secret and comes from the environment. The account id
    and handle are public identifiers and come from the command line, mirroring
    `credentials-import-youtube`. Delete IG_TOKEN from the deployment once this
    has run: AGENTS.md decision 11 keeps runtime credentials channel-scoped and
    encrypted, never global environment variables.
    """
    import datetime as dt

    from engine.credentials import CredentialService

    token = os.environ.get("IG_TOKEN", "")
    if not token:
        print("IG_TOKEN is not set", file=sys.stderr)
        return 1

    expires_at = None
    if args.expires_at:
        try:
            expires_at = dt.datetime.fromisoformat(args.expires_at)
        except ValueError:
            print("--expires-at must be an ISO 8601 timestamp", file=sys.stderr)
            return 1

    CredentialService().put_instagram(
        channel_id=args.channel,
        access_token=token,
        account_id=args.account_id,
        account_handle=args.account_handle,
        expires_at=expires_at,
    )
    print(
        f"stored instagram credential for channel={args.channel} "
        f"account={args.account_id}"
    )
    if expires_at is None:
        print(
            "  no expiry recorded: preflight cannot warn before this token dies. "
            "Re-run with --expires-at once the expiry is known."
        )
    return 0


def cmd_credentials_rotate(args) -> int:
    from engine.credentials import CredentialService

    service = CredentialService()
    count = service.rotate_all()
    print(f"rotated {count} credential row(s) to {service.cipher.active_version}")
    return 0


def cmd_private_beta_bootstrap_user(args) -> int:
    """Operator-only. There is no HTTP surface for creating a private-beta user."""
    from engine.projects import bootstrap_user

    user = bootstrap_user(email=args.email, display_name=args.display_name)
    print(f"private-beta user {user['email']} id={user['id']}")
    return 0


def cmd_private_beta_assign_legacy_projects(args) -> int:
    from engine.projects import ProjectValidationError, assign_legacy_projects

    try:
        assigned = assign_legacy_projects(email=args.email)
    except ProjectValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for project_id in assigned:
        print(f"  project {project_id}")
    print(f"assigned {args.email.strip().lower()} to {len(assigned)} legacy project(s)")
    return 0


def cmd_profiles_import_yaml(args) -> int:
    """One-time migration: lift a niche YAML into the workspace profile."""
    from engine.db import tx
    from engine.profiles.importer import import_yaml_as_workspace

    with tx() as conn:
        version_id = import_yaml_as_workspace(conn, args.niche_key)
    print(f"workspace profile active at version id {version_id}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="engine")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create tables + register a channel")
    s.add_argument("--channel", required=True)
    s.add_argument("--niche", required=True)
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("propose", help="generate a Gate 1 topic batch")
    s.add_argument("--channel", required=True)
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--dry-run", action="store_true",
                   help="canned responses; no API key, no spend")
    s.add_argument("--no-dedupe", action="store_true",
                   help="skip embedding dedupe (dedupe needs an embeddings provider)")
    s.set_defaults(fn=cmd_propose)

    s = sub.add_parser("tick", help="advance pipeline once (run from cron)")
    s.add_argument("--limit", type=int, default=5)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_tick)

    s = sub.add_parser("seed-examples", help="load PLACEHOLDER few-shot examples")
    s.add_argument("--channel", required=True)
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_seed_examples)

    s = sub.add_parser("demo", help="zero-cost end-to-end walkthrough to Gate 2")
    s.add_argument("--channel", default="hist-en")
    s.add_argument("--niche", default="history-animation")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser(
        "profiles-import-yaml",
        help="one-time: import a niche YAML as the workspace profile",
    )
    s.add_argument("niche_key")
    s.set_defaults(fn=cmd_profiles_import_yaml)

    s = sub.add_parser("board", help="kanban counts")
    s.set_defaults(fn=cmd_board)

    s = sub.add_parser("gate", help="record a human decision")
    s.add_argument("video")
    s.add_argument("action", choices=["approve", "reject", "revise", "kill"])
    s.add_argument("--note")
    s.add_argument("--seconds", type=int)
    s.set_defaults(fn=cmd_gate)

    s = sub.add_parser("advance", help="manual transition (steps without workers)")
    s.add_argument("video")
    s.add_argument("to")
    s.set_defaults(fn=cmd_advance)

    s = sub.add_parser("show", help="dump a video and its script versions")
    s.add_argument("video")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("retry", help="push a failed video back to work")
    s.add_argument("video")
    s.set_defaults(fn=cmd_retry)

    s = sub.add_parser("budget-ack", help="acknowledge a channel's budget overrun(s)")
    s.add_argument("--channel", required=True)
    s.set_defaults(fn=cmd_budget_ack)

    s = sub.add_parser("preflight", help="check a channel can run before spending")
    s.add_argument("--channel", required=True)
    s.set_defaults(fn=cmd_preflight)

    s = sub.add_parser("validate", help="check a niche config")
    s.add_argument("niche")
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser(
        "credentials-import-youtube",
        help="import one channel's YouTube OAuth credential from environment",
    )
    s.add_argument("--channel", required=True)
    s.add_argument("--project-id", required=True)
    s.add_argument("--account-id", required=True)
    s.add_argument("--account-handle", default="")
    s.set_defaults(fn=cmd_credentials_import_youtube)

    s = sub.add_parser(
        "credentials-import-instagram",
        help="import one channel's long-lived Instagram token from IG_TOKEN",
    )
    s.add_argument("--channel", required=True)
    s.add_argument("--account-id", required=True, help="numeric Instagram user id")
    s.add_argument("--account-handle", default="")
    s.add_argument("--expires-at", help="ISO 8601 token expiry, e.g. 2026-10-22T00:00:00+00:00")
    s.set_defaults(fn=cmd_credentials_import_instagram)

    s = sub.add_parser("credentials-rotate", help="reencrypt credentials with active key")
    s.set_defaults(fn=cmd_credentials_rotate)

    s = sub.add_parser(
        "private-beta-bootstrap-user",
        help="create one invitation-allowlisted private-beta user",
    )
    s.add_argument("--email", required=True)
    s.add_argument("--display-name", required=True)
    s.set_defaults(fn=cmd_private_beta_bootstrap_user)

    s = sub.add_parser(
        "private-beta-assign-legacy-projects",
        help="give a bootstrapped user membership of every channel-bridged project",
    )
    s.add_argument("--email", required=True)
    s.set_defaults(fn=cmd_private_beta_assign_legacy_projects)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
