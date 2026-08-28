import datetime as dt

from engine import preflight, schema
from engine.phases import PHASES, phase_of
from engine.states import State


def test_every_state_belongs_to_exactly_one_phase():
    seen = [s for p in PHASES for s in p["states"]]
    assert sorted(seen) == sorted(s.value for s in State)
    assert len(seen) == len(set(seen)), "a state appears in two phases"


def test_phase_of_known_state():
    assert phase_of(State.VISUALIZING.value) == "production"


def test_instagram_preflight_blocks_a_missing_credential(tmp_db, channel):
    """A channel cannot publish when no encrypted Instagram credential exists."""
    problems = []
    preflight.check_publishing(problems, "ch1", ["instagram"])

    assert problems == [
        preflight.Problem(
            "error", "instagram",
            "channel has no connected Instagram credential",
            "instagram.not_connected",
        )
    ]


def test_instagram_preflight_blocks_an_unverified_credential(tmp_db, channel):
    """A stored token must not make an unverified account publishable."""
    with tmp_db.tx() as conn:
        conn.execute(schema.channel_credentials.insert().values(
            channel_id="ch1",
            platform="instagram",
            ciphertext=b"sealed",
            nonce=b"nonce",
            key_version="v1",
            status="connected",
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30),
        ))

    problems = []
    preflight.check_publishing(problems, "ch1", ["instagram"])

    assert problems == [
        preflight.Problem(
            "error", "instagram",
            "channel Instagram identity is not verified",
            "instagram.not_verified",
        )
    ]


def test_instagram_preflight_warns_when_the_token_expires_within_a_week(tmp_db, channel):
    """An imminent token expiry needs action before it becomes a failed publish."""
    with tmp_db.tx() as conn:
        conn.execute(schema.channel_credentials.insert().values(
            channel_id="ch1",
            platform="instagram",
            ciphertext=b"sealed",
            nonce=b"nonce",
            key_version="v1",
            status="connected",
            verified_at=dt.datetime.now(dt.timezone.utc),
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=6),
        ))

    problems = []
    preflight.check_publishing(problems, "ch1", ["instagram"])

    assert problems == [
        preflight.Problem(
            "warning", "instagram",
            "channel Instagram token expires within 7 days",
            "instagram.expiring",
        )
    ]
