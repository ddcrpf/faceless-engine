"""The creator's brief, the approval policy, and the units, through tick().

Everything here drives `pipeline.tick()` rather than calling a worker, so
registration, claiming, and the transition guards are exercised alongside the
behaviour under test.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from tests.brief_production_helpers import (
    amend_draft,
    clear_backoff,
    force_state,
    spend,
    start_draft,
    state_of,
    video_row,
)

pytest_plugins = (
    "tests.brief_start_fixtures",
    "tests.brief_production_fixtures",
)


def drive(ticks=1):
    from engine import pipeline
    from engine.renderers import ken_burns  # noqa: F401
    from engine.workers import (  # noqa: F401
        factcheck,
        rendering,
        script,
        visualizing,
        voicing,
    )

    for _ in range(ticks):
        pipeline.tick(limit=1, ticker_id="task8")


def last_prompt(fake_llm) -> str:
    return fake_llm.calls[-1]["prompt"]


# --------------------------------------------------------------------------
# The brief reaches the writer, and never replaces it
# --------------------------------------------------------------------------


def test_the_writer_receives_the_creator_brief_as_a_delimited_block(
    started_production, paid_transports, fake_llm
):
    from engine.briefs.writer_context import BRIEF_END, BRIEF_START

    db, video_id, _ = started_production
    drive(2)

    prompt = fake_llm.calls[0]["prompt"]
    assert BRIEF_START in prompt and BRIEF_END in prompt
    assert prompt.index(BRIEF_START) < prompt.index(BRIEF_END)
    assert "भारत की पहली रेल का सफर" in prompt
    assert "यात्रियों की नज़र से" in prompt


def test_a_supplied_script_is_source_material_and_not_an_approved_script(
    brief_draft, paid_transports, fake_llm
):
    from engine import schema
    from engine.states import State

    db, draft_id = brief_draft
    with db.tx() as conn:
        brief = conn.execute(
            select(schema.production_drafts.c.brief).where(
                schema.production_drafts.c.id == draft_id
            )
        ).scalar_one()
    amend_draft(
        db, draft_id, brief={**brief, "existing_script": "पहली रेल १८५३ में चली।"}
    )
    video_id = start_draft(db, draft_id)

    drive(2)

    assert "पहली रेल १८५३ में चली।" in fake_llm.calls[0]["prompt"]
    with db.tx() as conn:
        versions = conn.execute(
            select(schema.script_versions.c.source, schema.script_versions.c.body).where(
                schema.script_versions.c.video_id == video_id
            )
        ).all()
    # The supplied text is not what was stored, and the state machine went on
    # to the independent check rather than around it.
    assert [row.source for row in versions] == ["ai_draft"]
    assert versions[0].body != "पहली रेल १८५३ में चली।"
    assert state_of(db, video_id) == State.FACT_CHECKING.value

    drive(1)
    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value


def test_the_revision_pass_also_carries_the_brief(
    started_production, paid_transports, fake_llm
):
    from engine import pipeline
    from engine.briefs.writer_context import BRIEF_START

    db, video_id, _ = started_production
    drive(3)
    pipeline.gate_action(video_id, "revise", note="और स्पष्ट करें")
    fake_llm.calls.clear()
    drive(1)

    assert BRIEF_START in fake_llm.calls[0]["prompt"]
    assert "मुख्य विचार" in fake_llm.calls[0]["prompt"]


# --------------------------------------------------------------------------
# Approval policy
# --------------------------------------------------------------------------


def test_human_policy_parks_at_script_review(
    started_production, paid_transports, fake_llm
):
    from engine.states import State

    db, video_id, _ = started_production
    drive(4)

    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value


def test_an_automatic_policy_advances_only_on_a_clean_independent_check(
    brief_draft, paid_transports, fake_llm
):
    import json

    from engine import schema
    from engine.states import State

    db, draft_id = brief_draft
    amend_draft(db, draft_id, approval_override={"script": "conditional"})
    video_id = start_draft(db, draft_id)

    fake_llm.responses["fact-checking"] = json.dumps(
        {"claims": [{"claim": "पहली रेल १८५३ में चली।", "verdict": "supported",
                     "confidence": 0.9, "evidence": "e", "sources": ["s"]}]}
    )
    drive(3)

    assert state_of(db, video_id) == State.SCRIPT_APPROVED.value
    with db.tx() as conn:
        events = conn.execute(
            select(schema.audit_events.c.kind, schema.audit_events.c.detail).where(
                schema.audit_events.c.target_id == video_id
            )
        ).all()
        reviews = conn.execute(
            select(schema.review_events.c.gate, schema.review_events.c.note).where(
                schema.review_events.c.video_id == video_id
            )
        ).all()
    assert "production.auto_approved" in {row.kind for row in events}
    assert ("gate2_script", "automatic_approval") in {
        (row.gate, row.note) for row in reviews
    }


def test_a_blocking_verdict_parks_even_under_an_automatic_policy(
    brief_draft, paid_transports, fake_llm
):
    from engine.states import State

    db, draft_id = brief_draft
    amend_draft(db, draft_id, approval_override={"script": "trusted"})
    video_id = start_draft(db, draft_id)

    # The default fake fact-check returns one unsupported claim.
    drive(3)

    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value


def test_an_empty_check_is_not_affirmative_evidence(
    brief_draft, paid_transports, fake_llm
):
    import json

    from engine.states import State

    db, draft_id = brief_draft
    amend_draft(db, draft_id, approval_override={"script": "trusted"})
    video_id = start_draft(db, draft_id)

    fake_llm.responses["fact-checking"] = json.dumps({"claims": []})
    drive(3)

    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value


def test_a_checkpoint_without_a_judge_stays_human_under_every_policy():
    from engine import approval_policy

    assert "script" in approval_policy.IMPLEMENTED_JUDGES
    assert "voice" not in approval_policy.IMPLEMENTED_JUDGES
    assert "render" not in approval_policy.IMPLEMENTED_JUDGES


def test_voice_review_parks_even_under_a_trusted_policy(
    brief_draft, paid_transports, fake_llm
):
    from engine import pipeline
    from engine.states import State

    db, draft_id = brief_draft
    amend_draft(
        db, draft_id, approval_override={"script": "trusted", "voice": "trusted"}
    )
    video_id = start_draft(db, draft_id)

    drive(3)
    pipeline.gate_action(video_id, "approve")
    drive(2)

    assert state_of(db, video_id) == State.VOICE_REVIEW.value


def test_a_cost_hold_overrides_an_automatic_policy(
    brief_draft, paid_transports, fake_llm
):
    import json

    from engine import approval_policy, schema
    from engine.states import State

    db, draft_id = brief_draft
    amend_draft(db, draft_id, approval_override={"script": "trusted"})
    video_id = start_draft(db, draft_id)
    fake_llm.responses["fact-checking"] = json.dumps(
        {"claims": [{"claim": "c", "verdict": "supported", "confidence": 0.9,
                     "evidence": "e", "sources": ["s"]}]}
    )
    drive(3)
    assert state_of(db, video_id) == State.SCRIPT_APPROVED.value

    # Same evidence, same policy, but the channel may no longer spend.
    force_state(db, video_id, State.SCRIPT_REVIEW.value)
    with db.tx() as conn:
        conn.execute(
            schema.budget_overruns.insert().values(
                channel_id="channel-project-1", kind="monthly",
                limit_cents=50_000, spent_cents=50_001,
            )
        )
        advanced = approval_policy.maybe_auto_advance(
            conn, video_id, "script", {"claims_checked": 1, "blocking_claims": 0}
        )
    assert advanced is False
    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value


@pytest.mark.parametrize(
    ("column", "value"),
    [
        (
            "rights_snapshot",
            {"references": [{"id": "r", "rights_review_required": True}]},
        ),
        ("destination_snapshot", {"platform": "youtube", "account_id": None}),
    ],
)
def test_rights_and_account_holds_override_an_automatic_policy(
    brief_draft, paid_transports, fake_llm, column, value
):
    import json

    from engine import approval_policy, schema
    from engine.states import State

    db, draft_id = brief_draft
    amend_draft(db, draft_id, approval_override={"script": "trusted"})
    video_id = start_draft(db, draft_id)
    fake_llm.responses["fact-checking"] = json.dumps(
        {"claims": [{"claim": "c", "verdict": "supported", "confidence": 0.9,
                     "evidence": "e", "sources": ["s"]}]}
    )
    with db.tx() as conn:
        conn.execute(
            schema.production_starts.update()
            .where(schema.production_starts.c.video_id == video_id)
            .values(**{column: value})
        )

    drive(3)

    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value
    with db.tx() as conn:
        assert (
            approval_policy.maybe_auto_advance(
                conn, video_id, "script",
                {"claims_checked": 1, "blocking_claims": 0},
            )
            is False
        )


def test_a_production_without_a_captured_policy_is_entirely_human(
    tmp_db, channel, fake_llm
):
    from engine import approval_policy, pipeline, schema
    from engine.states import State
    from engine.workers import factcheck, script, topics  # noqa: F401

    channel_id = channel[0]
    topics.propose_batch(channel_id, n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(
            select(schema.videos.c.id).order_by(schema.videos.c.created_at).limit(1)
        ).scalar_one()
    pipeline.gate_action(video_id, "approve")
    for _ in range(3):
        pipeline.tick(limit=1)

    with tmp_db.tx() as conn:
        assert approval_policy.effective_policy(conn, video_id) == {}
    assert state_of(tmp_db, video_id) == State.SCRIPT_REVIEW.value


# --------------------------------------------------------------------------
# The enforced units
# --------------------------------------------------------------------------


def test_a_script_longer_than_the_enforced_ceiling_holds_before_narration(
    started_production, paid_transports, fake_llm
):
    from engine import production_authorization as authz
    from engine import production_units, schema
    from engine.states import State

    db, video_id, _ = started_production
    from engine import profiles

    ceiling = production_units.enforced_script_characters(profiles.resolve(video_id).raw)
    with db.tx() as conn:
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id, n=1, source="human_edit",
                body="क" * (ceiling + 1), word_count=1, est_duration_s=1.0,
            )
        )
    force_state(db, video_id, State.VOICING.value)
    drive(1)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.UNIT_CEILING
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_a_narration_longer_than_the_enforced_ceiling_holds_before_planning(
    started_production, paid_transports, fake_llm
):
    from engine import production_authorization as authz
    from engine import production_units, schema
    from engine.states import State

    db, video_id, _ = started_production
    over = production_units.NARRATION_MAX_SECONDS + 1
    with db.tx() as conn:
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id, n=1, source="ai_draft", body="कहानी",
                word_count=1, est_duration_s=1.0,
            )
        )
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id, kind="voice", uri="s3://fake/voice.mp3",
                provider="elevenlabs", model_id="m", provider_ref="v",
                duration_s=over, bytes=1, cost_cents=0.0,
                params={"word_timestamps": [
                    {"word": "कहानी", "start_s": 0.0, "end_s": over}
                ]},
            )
        )
    force_state(db, video_id, State.VISUALIZING.value)
    drive(1)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.UNIT_CEILING
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_the_enforced_image_count_never_exceeds_the_shot_ceiling():
    from engine import production_units

    dense = {"visual": {"shots_per_minute": 600.0}}
    assert production_units.enforced_image_count(dense) == production_units.MAX_SHOTS


# --------------------------------------------------------------------------
# The transport refuses the request that would cross a ceiling
# --------------------------------------------------------------------------


def _fake_anthropic(calls, *, usage_input=10, usage_output=5, stop="end_turn"):
    from types import SimpleNamespace

    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(*, model, max_tokens, messages, system=None, tools=None,
                       thinking=None, output_config=None, cache_control=None,
                       extra_body=None):
                calls.append(messages)
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text="{}")],
                    stop_reason=stop,
                    usage=SimpleNamespace(
                        input_tokens=usage_input, output_tokens=usage_output
                    ),
                )

    return FakeClient()


def test_an_oversized_request_is_refused_before_it_is_sent(monkeypatch):
    from unittest.mock import patch

    from engine import llm as llm_mod
    from engine import spend

    monkeypatch.setenv(spend.ENV_VAR, "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
    calls: list = []
    with patch("anthropic.Anthropic", return_value=_fake_anthropic(calls)):
        with pytest.raises(llm_mod.InputCeilingExceeded):
            llm_mod.AnthropicLLM().complete("क" * 5_000, max_input_bytes=1_000)
    assert calls == []


def test_a_retrieval_loop_stops_before_it_crosses_its_spend_ceiling(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import patch

    from engine import llm as llm_mod
    from engine import spend

    monkeypatch.setenv(spend.ENV_VAR, "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")

    calls: list = []

    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(*, model, max_tokens, messages, system=None, tools=None,
                       thinking=None, output_config=None, cache_control=None,
                       extra_body=None):
                calls.append(messages)
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text="x" * 4_000)],
                    stop_reason="pause_turn",
                    usage=SimpleNamespace(input_tokens=1_000, output_tokens=1_000),
                )

    ceiling = 25.0
    with patch("anthropic.Anthropic", return_value=FakeClient()):
        with pytest.raises(llm_mod.SpendCeilingReached) as exc:
            llm_mod.AnthropicLLM().complete(
                "check this", max_tokens=16_000, max_spend_cents=ceiling
            )

    assert 0 < len(calls) < llm_mod.AnthropicLLM.MAX_CONTINUATIONS
    assert exc.value.completion.cost_cents <= ceiling


def test_the_call_ceiling_prices_input_by_bytes_and_output_at_max_tokens():
    from engine import llm as llm_mod

    price = llm_mod.MODEL_PRICES["claude-sonnet-4-6"]
    expected = (
        1_000 * price["in"] * llm_mod.CACHE_WRITE_MULTIPLIER + 100 * price["out"]
    ) / 1_000_000 + 2 * llm_mod.WEB_SEARCH_CENTS
    assert llm_mod.call_ceiling_cents(
        "claude-sonnet-4-6", input_bytes=1_000, max_tokens=100, searches=2
    ) == pytest.approx(expected)


# --------------------------------------------------------------------------
# Retries reuse durable work and never widen the authorization
# --------------------------------------------------------------------------


def test_a_failed_image_pass_reuses_the_images_it_already_bought(
    started_production, monkeypatch, fake_llm
):
    import json
    from unittest.mock import patch

    from engine import pipeline, schema
    from engine.renderers import ken_burns  # noqa: F401
    from engine.states import State
    from engine.workers import rendering, visualizing  # noqa: F401

    db, video_id, _ = started_production
    monkeypatch.setenv("REPLICATE_API_KEY", "fake")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "fake")
    monkeypatch.setenv("ENGINE_LIVE", "1")
    fake_llm.responses["planning shots"] = json.dumps(
        {"shots": [{"intent": "a", "visual_prompt": "a"},
                   {"intent": "b", "visual_prompt": "b"}]}
    )

    with db.tx() as conn:
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id, n=1, source="ai_draft", body="कहानी एक दो",
                word_count=3, est_duration_s=3.0,
            )
        )
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id, kind="voice", uri="s3://fake/voice.mp3",
                provider="elevenlabs", model_id="m", provider_ref="v",
                duration_s=22.0, bytes=1, cost_cents=0.0,
                params={"word_timestamps": [
                    {"word": "कहानी", "start_s": 0.0, "end_s": 8.0},
                    {"word": "एक", "start_s": 8.0, "end_s": 15.0},
                    {"word": "दो", "start_s": 15.0, "end_s": 22.0},
                ]},
            )
        )
    force_state(db, video_id, State.VISUALIZING.value)

    generated: list[int] = []

    def flaky(prompt, negative, seed):
        generated.append(seed)
        if len(generated) == 2:
            raise RuntimeError("replicate refused")
        return b"image-bytes"

    with (
        patch("engine.workers.visualizing._generate_image", side_effect=flaky),
        patch("engine.workers.visualizing.renew_lease", lambda conn, claim: None),
    ):
        pipeline.tick(limit=1, ticker_id="task8")
        first_pass = len(generated)
        attempts_after_failure = video_row(db, video_id).attempts
        clear_backoff(db, video_id)
        pipeline.tick(limit=1, ticker_id="task8")

    with db.tx() as conn:
        images = conn.execute(
            select(func.count()).select_from(schema.assets).where(
                schema.assets.c.video_id == video_id, schema.assets.c.kind == "image"
            )
        ).scalar_one()
    # The failed pass kept its first image; the retry bought only what was left.
    assert first_pass == 2
    assert attempts_after_failure == 1
    assert len(generated) == 4
    assert images == 3
    assert state_of(db, video_id) == State.RENDERING.value


def test_a_retry_never_widens_what_the_video_may_spend(
    started_production, paid_transports
):
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, channel_id = started_production
    with db.tx() as conn:
        before = authz.video_ceiling_cents(
            conn, channel_id=channel_id,
            captured_cents=video_row(db, video_id).authorized_cost_cents,
        )
    spend(db, channel_id=channel_id, video_id=video_id, cents=1.0)

    for _ in range(5):
        drive(1)

    with db.tx() as conn:
        after = authz.video_ceiling_cents(
            conn, channel_id=channel_id,
            captured_cents=video_row(db, video_id).authorized_cost_cents,
        )
        captured = conn.execute(
            select(schema.production_starts.c.max_authorized_cost_cents).where(
                schema.production_starts.c.video_id == video_id
            )
        ).scalar_one()
    assert after == before
    assert video_row(db, video_id).authorized_cost_cents == captured
