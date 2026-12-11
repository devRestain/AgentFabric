import json
import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone

from operationkit.canonical import canonical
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
            "status": "ok", "source": "oauth/usage", "limit_reached": False,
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
        primary, = parse_openai_codex_usage({
            "primary_window": {"used_percent": 0, "reset_after_seconds": 600},
        }, NOW)
        self.assertEqual((primary.status, primary.used_percent, primary.resets_at), ("ok", 0.0, SOON))

    def test_absent_or_non_object_payloads(self):
        for parse in (parse_anthropic_oauth_usage, parse_openai_codex_usage):
            for payload in (None, "not decoded JSON", [], {}, {"error": "not available"}):
                with self.subTest(parser=parse.__name__, payload=payload):
                    observations = parse(payload, NOW)
                    self.assertEqual([obs.status for obs in observations], ["unknown", "unknown"])
                    self.assertTrue(all(obs.used_percent is None and obs.resets_at is None for obs in observations))

    def test_malformed_present_window_stays_unknown(self):
        good = {"utilization": 2, "resets_at": SOON.isoformat()}
        for malformed in ([], {"utilization": True}, {"utilization": "10"}, {"utilization": -1},
                          {"utilization": float("inf")}, {"utilization": float("nan")}):
            with self.subTest(window=malformed):
                observations = parse_anthropic_oauth_usage({"five_hour": malformed, "seven_day": good}, NOW)
                self.assertEqual([obs.status for obs in observations], ["unknown", "ok"])
                self.assertEqual(decide(Policy(), observations, [PRIMARY], NOW).kind, "unknown")
                json.dumps(observations[0].to_record(), allow_nan=False)

    def test_readable_anthropic_percentage_does_not_need_a_reset(self):
        for reset in (None, "not a date", "2026-12-11T09:00:00"):
            with self.subTest(reset=reset):
                observations = parse_anthropic_oauth_usage({"five_hour": {"utilization": 0, "resets_at": reset}}, NOW)
                first, = observations
                self.assertEqual((first.status, first.used_percent, first.resets_at), ("ok", 0.0, None))
                self.assertEqual(decide(Policy(), observations, [PRIMARY], NOW).kind, "allow")

    def test_readable_codex_percentage_with_bad_reset(self):
        for reset in ({"reset_at": True}, {"reset_at": "1796979151", "reset_after_seconds": 600},
                      {"reset_at": 10**400}, {"reset_after_seconds": -1}, {"reset_after_seconds": float("inf")}):
            with self.subTest(reset=reset):
                primary, = parse_openai_codex_usage({"primary_window": {"used_percent": 99, **reset}}, NOW)
                self.assertEqual((primary.status, primary.used_percent, primary.resets_at), ("ok", 99.0, None))

    def test_extra_windows_can_exhaust_above_one_hundred(self):
        for parse, payload, candidate, expected_reset in (
            (parse_anthropic_oauth_usage, {
                "five_hour": {"utilization": 1},
                "seven_day_model": {"utilization": 101, "resets_at": LATER.isoformat()},
            }, PRIMARY, LATER),
            (parse_openai_codex_usage, {"rate_limit": {
                "primary_window": {"used_percent": 1},
                "weekly_model": {"used_percent": 101, "reset_after_seconds": 600},
            }}, FALLBACK, SOON),
        ):
            with self.subTest(parser=parse.__name__):
                observations = parse(payload, NOW)
                extra = observations[1]
                self.assertEqual((extra.status, extra.used_percent, extra.resets_at), ("ok", 101.0, expected_reset))
                decision = decide(Policy(), observations, [candidate], NOW)
                self.assertEqual((decision.kind, decision.wait_until), ("wait", expected_reset))
                self.assertIn(extra.window, decision.reasons[0])

    def test_extra_windows_require_reset_key_and_non_null_percentage(self):
        for parse, name, percent, reset, candidate in (
            (parse_anthropic_oauth_usage, "five_hour", "utilization", "resets_at", PRIMARY),
            (parse_openai_codex_usage, "primary_window", "used_percent", "reset_at", FALLBACK),
        ):
            with self.subTest(parser=parse.__name__):
                observations = parse({
                    name: {percent: 1},
                    "extra_usage": {percent: 100},
                    "null_percentage": {percent: None, reset: None},
                    "reset_only": {reset: None},
                    "extra_window": {percent: 0, reset: None},
                }, NOW)
                self.assertEqual([obs.window for obs in observations], [name, "extra_window"])
                self.assertEqual(decide(Policy(), observations, [candidate], NOW).kind, "allow")

    def test_null_windows_are_absent_unless_nothing_is_readable(self):
        data = {"primary_window": {"used_percent": 0}, "secondary_window": None}
        observations = parse_openai_codex_usage(data, NOW)
        self.assertEqual([obs.window for obs in observations], ["primary_window"])
        self.assertEqual(decide(Policy(), observations, [FALLBACK], NOW).kind, "allow")
        data["primary_window"] = None
        observations = parse_openai_codex_usage(data, NOW)
        self.assertTrue(observations and all(obs.status == "unknown" for obs in observations))
        self.assertEqual(decide(Policy(), observations, [FALLBACK], NOW).kind, "unknown")

    def test_provider_limit_flags_block_low_percentages(self):
        for flag in ({"allowed": False}, {"limit_reached": True}):
            window = {"used_percent": 1, "reset_after_seconds": 600}
            for payload in ({**flag, "primary_window": window},
                            {"rate_limit": {**flag, "primary_window": window}},
                            {**flag, "rate_limit": {"primary_window": window}},
                            {"primary_window": {**window, **flag}}):
                with self.subTest(payload=payload):
                    observations = parse_openai_codex_usage(payload, NOW)
                    self.assertEqual(observations[0].used_percent, 1.0)
                    decision = decide(Policy(), observations, [FALLBACK], NOW)
                    self.assertEqual((decision.kind, decision.wait_until), ("wait", SOON))
                    self.assertTrue(any(obs.limit_reached for obs in decision.observations))
        observations = parse_openai_codex_usage({"rate_limit": {"allowed": False, "reset_after_seconds": 600}}, NOW)
        self.assertEqual(decide(Policy(), observations, [FALLBACK], NOW).wait_until, SOON)
        observations = parse_openai_codex_usage({"rate_limit": {
            "allowed": False,
            "primary_window": {"used_percent": 100, "reset_after_seconds": 600},
            "secondary_window": {"used_percent": 1, "reset_after_seconds": 3600},
        }}, NOW)
        self.assertEqual(decide(Policy(), observations, [FALLBACK], NOW).wait_until, SOON)
        observations = parse_openai_codex_usage({"rate_limit": {"allowed": False}}, NOW)
        decision = decide(Policy(), observations, [FALLBACK], NOW)
        self.assertEqual(decision.kind, "unknown")
        self.assertIn("provider reported limit reached", decision.reasons[0])


class LimitGateTest(unittest.TestCase):
    def test_allow_first_eligible_candidate_in_order(self):
        observations = [reading("five_hour", 99.9), reading("primary_window", 1, provider=FALLBACK[1])]
        self.assertEqual(decide(Policy(), observations, [PRIMARY, FALLBACK], NOW),
                         Decision("allow", "first", None, (), NOW, (observations[0],)))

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
        with self.assertRaises(FrozenInstanceError):
            decision.wait_until = SOON

    def test_wait_for_known_reset_despite_unknown_candidates_or_windows(self):
        unknown = reading("primary_window", None, status="unknown", provider=FALLBACK[1])
        blocked = reading("five_hour", 100)
        for observations, candidates in (([blocked, unknown], [PRIMARY, FALLBACK]),
                                         ([blocked, unknown], [FALLBACK, PRIMARY]),
                                         ([blocked], [PRIMARY, FALLBACK]),
                                         ([blocked, reading("seven_day", None, status="unknown")], [PRIMARY])):
            with self.subTest(observations=observations, candidates=candidates):
                decision = decide(Policy(), observations, candidates, NOW)
                self.assertEqual((decision.kind, decision.executor_id, decision.wait_until), ("wait", None, SOON))

    def test_unknown_when_no_blocker_has_a_usable_reset(self):
        for reading_without_reset in (
            reading("five_hour", 100, reset=None), reading("five_hour", 100, reset=NOW),
            reading("five_hour", 100, reset=NOW - timedelta(seconds=1)),
            reading("five_hour", None, status="unknown"),
        ):
            with self.subTest(observation=reading_without_reset):
                observations = [reading_without_reset, reading("primary_window", 100, reset=None, provider=FALLBACK[1])]
                decision = decide(Policy(), observations, [PRIMARY, FALLBACK], NOW)
                self.assertEqual((decision.kind, decision.executor_id, decision.wait_until), ("unknown", None, None))
                self.assertTrue(decision.reasons)
        self.assertEqual(decide(Policy(), [], [], NOW).kind, "unknown")

    def test_unknown_cannot_be_allowed(self):
        observations = [reading("five_hour", None, status="unknown"),
                        reading("primary_window", 0, provider=FALLBACK[1])]
        self.assertEqual(decide(Policy(), observations, [PRIMARY, FALLBACK], NOW).kind, "reroute")
        self.assertEqual(decide(Policy(), [], [PRIMARY], NOW).kind, "unknown")
        with self.assertRaises(TypeError):
            Policy(unknown="allow")
        policy = Policy(max_used_percent={"anthropic": {"seven_day": 80}})
        self.assertEqual(decide(policy, [reading("five_hour", 1)], [PRIMARY], NOW).kind, "unknown")

    def test_declared_unmetered_needs_no_observation_and_can_be_a_fallback(self):
        candidate = ("unmetered-executor", "unmetered-provider")
        policy = Policy(unmetered={candidate[1]})
        self.assertEqual(decide(Policy(), [], [candidate], NOW).kind, "unknown")
        decision = decide(policy, [], [candidate], NOW)
        self.assertEqual((decision.kind, decision.executor_id, decision.observations), ("allow", candidate[0], ()))
        self.assertIn("declared unmetered", decision.reasons[0])
        unknown = reading("five_hour", None, status="unknown")
        ignored = reading("weekly", 100, provider=candidate[1])
        decision = decide(policy, [unknown, ignored], [PRIMARY, candidate], NOW)
        self.assertEqual((decision.kind, decision.executor_id, decision.observations),
                         ("reroute", candidate[0], (unknown,)))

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

    def test_new_provider_read_replaces_windows_absent_from_it(self):
        new = parse_openai_codex_usage({"primary_window": {"used_percent": 1}}, NOW)
        policy = Policy(max_used_percent={FALLBACK[1]: {"secondary_window": 90}})
        for age in (timedelta(seconds=1), timedelta(minutes=6)):
            old = parse_openai_codex_usage({
                "allowed": False,
                "primary_window": {"used_percent": 1},
                "secondary_window": {"used_percent": 100, "reset_after_seconds": 3600},
            }, NOW - age)
            for observations in (old + new, new + old):
                with self.subTest(age=age, newest_first=observations[0] == new[0]):
                    decision = decide(Policy(), iter(observations), [FALLBACK], NOW)
                    self.assertEqual((decision.kind, decision.observations), ("allow", tuple(new)))
                    decision = decide(policy, observations, [FALLBACK], NOW)
                    self.assertEqual((decision.kind, decision.observations), ("unknown", tuple(new)))
                    self.assertIn("secondary_window: unknown observation", decision.reasons[0])

    def test_untrusted_policy_values_cannot_disable_gate(self):
        for kwargs in ({"unmetered": "anthropic"}, {"default_ceiling": float("nan")},
                       {"max_age": -timedelta(seconds=1)}, {"max_used_percent": {"anthropic": {"seven_day": 101}}}):
            with self.subTest(policy=kwargs), self.assertRaises(ValueError):
                Policy(**kwargs)


class LimitRecordTest(unittest.TestCase):
    def assert_round_trip(self, value):
        record = value.to_record()
        restored = type(value).from_record(json.loads(json.dumps(record, allow_nan=False)))
        self.assertEqual(restored, value)
        self.assertEqual(canonical(restored.to_record()), canonical(record))
        return record

    def test_observation_records_round_trip(self):
        for observation in (reading("five_hour", 101), reading("seven_day", None, reset=None, status="unknown"),
                            replace(reading("primary_window", 0), limit_reached=True)):
            with self.subTest(observation=observation):
                self.assert_round_trip(observation)

    def test_policy_record_round_trip_with_exact_age_and_sorted_providers(self):
        policy = Policy(max_used_percent={"anthropic": {"seven_day": 90, "five_hour": 80.5}}, default_ceiling=99,
                        unmetered={"z", "a"}, max_age=timedelta(days=999_999_999, microseconds=1))
        self.assertEqual(self.assert_round_trip(policy), {
            "max_used_percent": {"anthropic": {"five_hour": 80.5, "seven_day": 90.0}},
            "default_ceiling": 99.0, "unmetered": ["a", "z"],
            "max_age_microseconds": 999_999_999 * 86_400_000_000 + 1,
        })

    def test_decision_records_include_time_and_relevant_readings(self):
        now = NOW.astimezone(timezone(timedelta(hours=2)))
        old = reading("five_hour", 1, at=NOW - timedelta(seconds=1))
        blocked = reading("five_hour", 101)
        fallback = reading("primary_window", 0, provider=FALLBACK[1])
        unused = reading("weekly", 100, provider="unused-provider")
        candidates = [PRIMARY, FALLBACK, ("unused", unused.provider)]
        for observations, expected_kind, expected_evidence in (
            ([old, fallback, unused], "allow", {old}),
            ([old, blocked, fallback, unused], "reroute", {blocked, fallback}),
            ([old, blocked, unused], "wait", {blocked, unused}),
            ([old, blocked, replace(blocked, limit_reached=True)], "unknown",
             {blocked, replace(blocked, limit_reached=True)}),
        ):
            with self.subTest(kind=expected_kind):
                decision = decide(Policy(), observations, candidates, now)
                record = self.assert_round_trip(decision)
                self.assertEqual(record["kind"], expected_kind)
                self.assertEqual(record["decided_at"], NOW.isoformat())
                self.assertEqual({Observation.from_record(obs) for obs in record["observations"]}, expected_evidence)
                self.assertEqual(canonical(record),
                                 canonical(decide(Policy(), reversed(observations), candidates, now).to_record()))


if __name__ == "__main__":
    unittest.main()
