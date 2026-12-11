import json
import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone

from operationkit.limits import (
    Decision,
    Observation,
    Policy,
    decide,
    parse_anthropic_oauth_usage,
    parse_openai_codex_usage,
)

NOW = datetime(2026, 12, 11, 8, tzinfo=UTC)
SOON = NOW + timedelta(minutes=10)
LATER = NOW + timedelta(hours=1)
PRIMARY = ("first", "anthropic")
FALLBACK = ("second", "openai-codex")


def reading(window, used, *, provider="anthropic", reset=SOON, at=NOW, status="ok"):
    return Observation(provider, window, used, reset, at, status, "test")


class UsageParserTest(unittest.TestCase):
    def test_anthropic_sample_and_record(self):
        payload = {
            "five_hour": {"utilization": 63.0, "utilization_precise": 62.4,
                          "resets_at": "2026-12-11T10:50:00.298333+02:00"},
            "seven_day": {"utilization": 26.0, "resets_at": "2026-12-16T07:00:00.298351Z",
                          "locked_reason": None},
        }
        five_hour, seven_day = parse_anthropic_oauth_usage(payload, NOW.astimezone(timezone(timedelta(hours=2))))
        self.assertEqual(json.loads(json.dumps(five_hour.to_record(), allow_nan=False)), {
            "provider": "anthropic", "window": "five_hour", "used_percent": 63.0,
            "resets_at": "2026-12-11T08:50:00.298333+00:00", "observed_at": NOW.isoformat(),
            "status": "ok", "source": "oauth/usage",
        })
        self.assertIs(five_hour.resets_at.tzinfo, UTC)
        self.assertIs(five_hour.observed_at.tzinfo, UTC)
        self.assertEqual(seven_day, Observation("anthropic", "seven_day", 26.0,
                                                datetime(2026, 12, 16, 7, 0, 0, 298351, tzinfo=UTC),
                                                NOW, "ok", "oauth/usage"))
        with self.assertRaises(FrozenInstanceError):
            five_hour.status = "unknown"

    def test_codex_sample_extracted_and_wrapped(self):
        payload = {
            "primary_window": {"used_percent": 54, "limit_window_seconds": 18000,
                               "reset_after_seconds": 1650, "reset_at": 1796979151},
            "secondary_window": {"used_percent": 21, "limit_window_seconds": 604800,
                                 "reset_after_seconds": 509014, "reset_at": 1797486514},
        }
        expected = [
            Observation("openai-codex", name, percent, datetime.fromtimestamp(epoch, UTC), NOW, "ok", "wham/usage")
            for name, percent, epoch in (("primary_window", 54.0, 1796979151),
                                         ("secondary_window", 21.0, 1797486514))
        ]
        self.assertEqual(parse_openai_codex_usage(payload, NOW), expected)
        self.assertEqual(parse_openai_codex_usage({"rate_limit": payload}, NOW), expected)
        self.assertIsInstance(parse_openai_codex_usage(payload, NOW)[0].used_percent, float)

    def test_codex_relative_reset(self):
        primary, secondary = parse_openai_codex_usage({
            "primary_window": {"used_percent": 0, "reset_after_seconds": 600},
        }, NOW)
        self.assertEqual((primary.status, primary.used_percent, primary.resets_at), ("ok", 0.0, SOON))
        self.assertEqual((secondary.status, secondary.used_percent, secondary.resets_at), ("unknown", None, None))

    def test_absent_or_non_object_payloads(self):
        for parse in (parse_anthropic_oauth_usage, parse_openai_codex_usage):
            for payload in (None, "not decoded JSON", [], {}, {"error": "not available"}):
                with self.subTest(parser=parse.__name__, payload=payload):
                    observations = parse(payload, NOW)
                    self.assertEqual([obs.status for obs in observations], ["unknown", "unknown"])
                    self.assertTrue(all(obs.used_percent is None and obs.resets_at is None for obs in observations))

    def test_malformed_window_data_is_unknown_without_poisoning_other_window(self):
        good = {"utilization": 2, "resets_at": SOON.isoformat()}
        for malformed in (None, [], {"utilization": True}, {"utilization": "10"}, {"utilization": -1},
                          {"utilization": 101}, {"utilization": float("inf")}, {"utilization": float("nan")},
                          {"utilization": 1, "resets_at": "not a date"},
                          {"utilization": 1, "resets_at": "2026-12-11T09:00:00"}):
            with self.subTest(window=malformed):
                first, second = parse_anthropic_oauth_usage({"five_hour": malformed, "seven_day": good}, NOW)
                self.assertEqual(first.status, "unknown")
                self.assertEqual(second.status, "ok")
                json.dumps(first.to_record(), allow_nan=False)

    def test_malformed_codex_reset_is_unknown(self):
        for reset in ({"reset_at": True}, {"reset_at": "1796979151", "reset_after_seconds": 600},
                      {"reset_at": 10**400}, {"reset_after_seconds": -1}, {"reset_after_seconds": float("inf")}):
            with self.subTest(reset=reset):
                primary, _ = parse_openai_codex_usage({"primary_window": {"used_percent": 99, **reset}}, NOW)
                self.assertEqual((primary.status, primary.used_percent, primary.resets_at), ("unknown", 99.0, None))


class LimitGateTest(unittest.TestCase):
    def test_allow_first_eligible_candidate_in_order(self):
        observations = [reading("five_hour", 99.9), reading("primary_window", 1, provider=FALLBACK[1])]
        self.assertEqual(decide(Policy(), observations, [PRIMARY, FALLBACK], NOW),
                         Decision("allow", "first", None, ()))

    def test_ceiling_is_exclusive_and_applies_to_configured_provider_window_only(self):
        policy = Policy(max_used_percent={"anthropic": {"five_hour": 80}}, default_ceiling=90)
        observations = [reading("five_hour", 80), reading("seven_day", 89),
                        reading("primary_window", 80, provider=FALLBACK[1])]
        decision = decide(policy, observations, [PRIMARY, FALLBACK], NOW)
        self.assertEqual((decision.kind, decision.executor_id, decision.wait_until), ("reroute", "second", None))
        self.assertIn("five_hour", decision.reasons[0])
        observations[0] = replace(observations[0], used_percent=79.99)
        self.assertEqual(decide(policy, observations, [PRIMARY, FALLBACK], NOW).kind, "allow")
        observations[1] = replace(observations[1], used_percent=90)
        self.assertEqual(decide(policy, observations, [PRIMARY], NOW).kind, "wait")
        self.assertEqual(decide(Policy(), [reading("five_hour", 100)], [PRIMARY], NOW).kind, "wait")

    def test_wait_when_all_blockers_have_resets(self):
        observations = [reading("five_hour", 100, reset=SOON), reading("seven_day", 100, reset=LATER),
                        reading("primary_window", 100, provider=FALLBACK[1], reset=SOON + timedelta(minutes=1))]
        decision = decide(Policy(), observations, [PRIMARY, FALLBACK], NOW)
        self.assertEqual((decision.kind, decision.executor_id, decision.wait_until),
                         ("wait", None, SOON + timedelta(minutes=1)))
        self.assertEqual(decide(Policy(), observations, [PRIMARY], NOW).wait_until, LATER)
        self.assertEqual(json.loads(json.dumps(decision.to_record())), {
            "kind": "wait", "executor_id": None, "wait_until": decision.wait_until.isoformat(),
            "reasons": list(decision.reasons),
        })
        with self.assertRaises(FrozenInstanceError):
            decision.wait_until = SOON

    def test_unknown_when_a_blocker_cannot_be_predicted(self):
        for reading_without_reset in (
            reading("five_hour", 100, reset=None), reading("five_hour", 100, reset=NOW),
            reading("five_hour", 100, reset=NOW - timedelta(seconds=1)),
            reading("five_hour", None, status="unknown"),
        ):
            with self.subTest(observation=reading_without_reset):
                observations = [reading_without_reset, reading("primary_window", 100, provider=FALLBACK[1])]
                decision = decide(Policy(), observations, [PRIMARY, FALLBACK], NOW)
                self.assertEqual((decision.kind, decision.executor_id, decision.wait_until), ("unknown", None, None))
                self.assertTrue(decision.reasons)
        self.assertEqual(decide(Policy(), [], [], NOW).kind, "unknown")

    def test_unknown_can_reroute_or_be_explicitly_allowed(self):
        observations = [reading("five_hour", None, status="unknown"),
                        reading("primary_window", 0, provider=FALLBACK[1])]
        self.assertEqual(decide(Policy(), observations, [PRIMARY, FALLBACK], NOW).kind, "reroute")
        self.assertEqual(decide(Policy(unknown="allow"), observations, [PRIMARY, FALLBACK], NOW).kind, "allow")
        self.assertEqual(decide(Policy(), [], [PRIMARY], NOW).kind, "unknown")
        self.assertEqual(decide(Policy(unknown="allow"), [], [PRIMARY], NOW).kind, "allow")
        policy = Policy(max_used_percent={"anthropic": {"seven_day": 80}})
        self.assertEqual(decide(policy, [reading("five_hour", 1)], [PRIMARY], NOW).kind, "unknown")

    def test_stale_at_more_than_max_age_and_future_are_unknown(self):
        policy = Policy(max_age=timedelta(seconds=30))
        fresh = NOW - policy.max_age
        for used, at, expected in ((1, fresh, "allow"), (100, fresh, "wait"),
                                   (1, fresh - timedelta(microseconds=1), "unknown"),
                                   (100, fresh - timedelta(seconds=1), "unknown"),
                                   (1, NOW + timedelta(seconds=1), "unknown")):
            with self.subTest(used=used, observed_at=at):
                self.assertEqual(decide(policy, [reading("five_hour", used, at=at)], [PRIMARY], NOW).kind, expected)

    def test_newest_reading_wins_in_either_order_or_conflicts_are_unknown(self):
        old = reading("five_hour", 0, at=NOW - timedelta(seconds=10))
        new = reading("five_hour", None, status="unknown")
        for observations in ([new, old], [old, new], [replace(old, observed_at=NOW), new]):
            self.assertEqual(decide(Policy(), observations, [PRIMARY], NOW).kind, "unknown")
        self.assertEqual(decide(Policy(), [new, replace(old, used_percent=100), old], [PRIMARY], NOW).kind, "unknown")

    def test_untrusted_policy_values_cannot_disable_gate(self):
        for kwargs in ({"unknown": "typo"}, {"default_ceiling": float("nan")}, {"max_age": -timedelta(seconds=1)},
                       {"max_used_percent": {"anthropic": {"seven_day": 101}}}):
            with self.subTest(policy=kwargs), self.assertRaises(ValueError):
                Policy(**kwargs)


if __name__ == "__main__":
    unittest.main()
