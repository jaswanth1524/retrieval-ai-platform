"""Pass 46: moving a server, backups and restarts (each test fails on the code before)."""

from __future__ import annotations

from tests.factories import make_test_settings

# ---- C1 and C7: moving a server -----------------------------------------------------------


# ---- C2: Qdrant not up yet at a restart ---------------------------------------------------


# ---- C3: a drill of a damaged backup ------------------------------------------------------


# ---- C4: a restart and a failed backup ----------------------------------------------------


# ---- C5 and C6 ----------------------------------------------------------------------------


def test_doctor_says_keys_can_be_guessed_only_when_nothing_limits_it() -> None:
    from api.doctor import diagnose

    def guessed(**limits: int) -> bool:
        settings = make_test_settings(api_key="k" * 40, **limits)
        return any(
            "guessed at full speed" in found.message
            for found in diagnose(settings, environ={}, ollama_models=lambda _: None)
        )

    assert not guessed()  # FAILED_KEY_ATTEMPTS_PER_MINUTE is on by default
    assert not guessed(failed_key_attempts_per_minute=0, rate_limit_per_minute=60)
    assert guessed(failed_key_attempts_per_minute=0)
