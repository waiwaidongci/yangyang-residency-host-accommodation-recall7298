"""Check that one physical entrance yields one candidate and one held claim."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import host_recall
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError

START = 1796680600
END = 1797026200
KNOWN = 1796680000
REPORTED = 1796672800


def room(identity, door, *, beds=2, access="verified", first=17, last=21, address=None, zone="canal"):
    row = {"id": identity, "zone": zone, "beds": beds, "access": access,
           "routes": {"weaving": 9, "letterpress": 13}, "quiet": True,
           "checkin_first": first, "checkin_last": last, "reported_at": REPORTED}
    row.update({"door": door} if door is not None else {})
    row.update({"address": address} if address is not None else {})
    return row


QUERY = {"studios": ["weaving", "letterpress"], "party": 2, "step_free": True,
         "maximum_minutes": 18, "arrival_hour": 19, "quiet_required": True,
         "preferred_zone": "canal"}


class DoorWorkbench(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "doors.sqlite3", configure, ACTIONS, REPLAY_ACTIONS)

    def call(self, action, data, request_id=None):
        return self.app.dispatch(action, data, request_id)

    def publish(self, label, rows, expected=0):
        self.call("stage-host-rooms", {"feed": label, "rows": rows})
        self.call("publish-host-catchment", {"feed": label, "expected_version": expected, "reason": "控制测试目录"})

    def plan(self, identity, label, **changes):
        data = {"plan_id": identity, "known_at": KNOWN, "start_at": START, "end_at": END} | QUERY | changes
        return self.call("recall-residency-hosts", data)[0]

    def open(self, plan, handoff, option, actor="op-lin", at=KNOWN + 10):
        return self.call("open-residency-arrival", {"plan_id": plan, "option_id": option, "handoff": handoff,
                                                    "actor": actor, "at": at})[0]

    def review(self, handoff, sequence, action, actor="op-mira", at=KNOWN + 20):
        return self.call("review-residency-arrival", {"handoff": handoff, "expected_sequence": sequence,
                                                      "action": action, "actor": actor, "at": at,
                                                      "note": "复核"})[0]


class DoorRecallTests(DoorWorkbench):
    def test_two_catalogue_numbers_for_one_door_produce_one_candidate(self):
        self.publish("riverside", [room("riverside-court", "riverside-11", beds=3),
                                   room("riverside-annex", "riverside-11", beds=3)])
        result = self.plan("riverside", "riverside")
        self.assertEqual([option["id"] for option in result["options"]], ["riverside-annex"])
        option = result["options"][0]
        self.assertEqual(option["evidence"]["door"], "door-riverside-11")
        self.assertEqual(option["evidence"]["door_label"], "riverside-11")
        self.assertEqual(option["evidence"]["source_ids"], ["riverside-annex", "riverside-court"])
        self.assertEqual(option["claims"], [{"subject": "door-riverside-11", "start_at": START, "end_at": END}])

    def test_entrance_change_report_resolves_one_door_for_both_rows(self):
        self.publish("riverside", [room("riverside-court", "riverside-11", beds=3),
                                   room("riverside-annex", "riverside-11", beds=3)])
        self.call("record-host-confirmation", {"fact_id": "door-1", "subject": "riverside-annex",
                                               "recorded_at": KNOWN + 6, "effective_at": KNOWN + 6,
                                               "state": {"open": True, "beds": 1, "access": "stairs"},
                                               "expected_event": 0})
        shown = self.call("inspect-entrance-changes", {"known_at": KNOWN + 30, "start_at": START})[0]
        self.assertEqual(len(shown["changed_hosts"]), 1)
        changes = shown["changed_hosts"][0]
        self.assertEqual(changes["event"], 1)
        self.assertEqual(changes["source_ids"], ["riverside-annex", "riverside-court"])
        self.assertEqual((changes["published"], changes["current"], changes["beds"]),
                         ("verified", "stairs", 1))

    def test_conflicting_entries_never_combine_into_better_conditions(self):
        self.publish("riverside", [room("riverside-court", "riverside-11", beds=3, access="verified",
                                        first=17, last=21),
                                   room("riverside-annex", "riverside-11", beds=2, access="unverified",
                                        first=18, last=20)])
        result = self.plan("riverside", "riverside")
        self.assertEqual(result["status"], "no_match")
        self.assertEqual(result["omissions"], {"riverside-annex": "step_free_unconfirmed"})

    def test_merged_room_uses_the_least_favourable_capacity_and_hours(self):
        self.publish("riverside", [room("riverside-court", "riverside-11", beds=3, first=17, last=21),
                                   room("riverside-annex", "riverside-11", beds=2, first=18, last=20)])
        result = self.plan("riverside", "riverside", step_free=False)
        evidence = result["options"][0]["evidence"]
        self.assertEqual(evidence["unused_beds"], 0)
        self.assertEqual(evidence["arrival_hour"], 19)

    def test_merge_keeps_quiet_and_hours_conservative_across_rows(self):
        rows = [room("a", "riverside-11", first=17, last=21),
                room("b", "riverside-11", first=18, last=20)]
        merged = host_recall.group([host_recall.normalize(row) for row in rows])[0]
        self.assertEqual((merged["checkin_first"], merged["checkin_last"]), (18, 20))
        rows[1]["quiet"] = False
        merged = host_recall.group([host_recall.normalize(row) for row in rows])[0]
        self.assertFalse(merged["quiet"])

    def test_door_fields_are_accepted_aliases_but_unknown_fields_are_rejected(self):
        for name in ("door", "doorplate_id", "house_number", "property_id", "address"):
            with self.subTest(name=name):
                host_recall.normalize(room("a", None) | {name: "12 Mill Lane"})
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            host_recall.normalize(room("a", "riverside-11") | {"unit": "3"})

    def test_stairs_entry_dominates_the_shared_door(self):
        self.publish("riverside", [room("riverside-court", "riverside-11", access="verified"),
                                   room("riverside-annex", "riverside-11", access="stairs")])
        result = self.plan("riverside", "riverside")
        self.assertEqual(result["omissions"]["riverside-annex"], "step_free_unconfirmed")

    def test_identical_addresses_identify_one_property_without_a_door_number(self):
        rows = [room("riverside-court", None, address="12 Mill Lane."),
                room("riverside-annex", None, address=" 12   MILL lane ")]
        self.publish("riverside", rows)
        result = self.plan("riverside", "riverside")
        self.assertEqual(len(result["options"]), 1)
        self.assertEqual(sorted(result["options"][0]["evidence"]["addresses"]),
                         sorted(["12 Mill Lane.", "12   MILL lane"]))

    def test_partition_stays_stable_for_rows_already_naming_the_door(self):
        rows = [host_recall.normalize(room("riverside-court", "riverside-11")),
                host_recall.normalize(room("riverside-annex", "riverside-11"))]
        once = host_recall.group(rows)
        twice = host_recall.group(once)
        self.assertEqual(once, twice)

    def test_door_key_cannot_collide_with_an_unrelated_catalogue_number(self):
        self.publish("mixed", [room("riverside-court", "riverside-11"),
                               room("riverside-11", None), room("riverside-shed", None, beds=3)])
        result = self.plan("mixed", "mixed")
        self.assertEqual(len(result["options"]), 3)
        self.assertEqual(len({option["claims"][0]["subject"] for option in result["options"]}), 3)

    def test_distinct_doors_remain_separate_candidates(self):
        self.publish("riverside", [room("riverside-court", "riverside-11"),
                                   room("riverside-shed", "riverside-12", beds=3)])
        result = self.plan("riverside", "riverside")
        self.assertEqual(sorted(option["id"] for option in result["options"]), ["riverside-court", "riverside-shed"])
        self.assertEqual({option["claims"][0]["subject"] for option in result["options"]},
                         {"door-riverside-11", "door-riverside-12"})


    def test_door_inventory_lists_one_entry_per_physical_entrance(self):
        self.publish("riverside", [room("riverside-court", "riverside-11", beds=3),
                                   room("riverside-annex", "riverside-11", beds=3, access="stairs"),
                                   room("riverside-shed", "riverside-12")])
        shown = self.call("inspect-host-doors", {"known_at": KNOWN, "start_at": START})[0]
        self.assertEqual([item["door"] for item in shown["doors"]], ["door-riverside-11", "door-riverside-12"])
        merged = shown["doors"][0]
        self.assertEqual(merged["source_ids"], ["riverside-annex", "riverside-court"])
        self.assertEqual(merged["access"], "stairs")
        self.assertEqual(merged["beds"], 3)
        self.assertEqual(merged["zone"], "canal")


class DoorClaimTests(DoorWorkbench):
    def test_approval_holds_the_door_once_even_from_two_plans(self):
        rows = [room("riverside-court", "riverside-11", beds=3),
                room("riverside-annex", "riverside-11", beds=3)]
        self.publish("riverside", rows)
        first = self.plan("first", "riverside")
        second = self.plan("second", "riverside")
        self.open("first", "first-review", "riverside-annex")
        self.review("first-review", 1, "approve")
        self.open("second", "second-review", "riverside-annex", actor="op-sol")
        with self.assertRaises(ServiceError) as failure:
            self.review("second-review", 1, "approve")
        self.assertEqual(failure.exception.code, "capacity_taken")
        claimed = self.call("inspect-claimed-slots", {"start_at": START, "end_at": END})[0]
        self.assertEqual(claimed, {"start_at": START, "end_at": END,
                                   "claims": [{"subject": "door-riverside-11", "start_at": START,
                                               "end_at": END}]})

    def test_group_keeps_merged_rows_stable_when_feeding_a_merged_row_back(self):
        rows = [host_recall.normalize(room("riverside-court", "riverside-11", beds=3)),
                host_recall.normalize(room("riverside-annex", "riverside-11", beds=3))]
        once = host_recall.group(rows)
        twice = host_recall.group(once)
        self.assertEqual(once, twice)
        self.assertEqual(once[0]["source_ids"], ["riverside-annex", "riverside-court"])

    def test_retrying_one_request_adds_no_room_or_claim(self):
        rows = [room("riverside-court", "riverside-11", beds=3),
                room("riverside-annex", "riverside-11", beds=3)]
        self.publish("riverside", rows)
        request = {"plan_id": "riverside", "known_at": KNOWN, "start_at": START, "end_at": END} | QUERY
        first = self.plan("riverside", "riverside")
        again = self.plan("riverside", "riverside")
        self.assertEqual(again, first)
        self.assertEqual(len(first["options"]), 1)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM business_plans").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM work_claims").fetchone()[0], 0)
        self.open("riverside", "door-review", "riverside-annex")
        self.review("door-review", 1, "approve")
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work_claims").fetchone()[0], 1)


class DoorScenarioTests(DoorWorkbench):
    def test_documented_duplicate_door_scenario_replays(self):
        from service.scenario import load_steps, play
        steps = load_steps(Path(__file__).resolve().parents[1] / "fixtures/door-duplicate.json")
        result = play(self.app, steps)
        self.assertEqual(result["passed"], len(steps))


class DoorRecoveryTests(DoorWorkbench):
    def test_switching_the_directory_keeps_the_old_plan_and_its_sources_readable(self):
        rows = [room("riverside-court", "riverside-11", beds=3),
                room("riverside-annex", "riverside-11", beds=3)]
        self.publish("morning", rows)
        saved = self.plan("riverside", "morning")
        later = [room("riverside-annex", "riverside-11", beds=2, access="stairs")]
        self.publish("evening", later, expected=1)
        shown = self.call("inspect-proposal", {"plan_id": "riverside"})[0]
        self.assertEqual(shown["version"], 1)
        self.assertEqual(shown["feed"], "morning")
        self.assertEqual(shown["options"], saved["options"])
        self.assertEqual(shown["live_version"], 2)

    def test_new_plan_against_the_late_directory_cannot_approve_the_same_door(self):
        rows = [room("riverside-court", "riverside-11", beds=3),
                room("riverside-annex", "riverside-11", beds=3)]
        self.publish("morning", rows)
        saved = self.plan("riverside", "morning")
        self.open("riverside", "riverside-review", "riverside-annex")
        self.review("riverside-review", 1, "approve")
        later = [room("riverside-annex", "riverside-11", beds=2, access="stairs")]
        self.publish("evening", later, expected=1)
        blocked = self.plan("evening-plan", "evening", step_free=False)
        self.assertEqual(blocked["status"], "no_match")
        self.assertEqual(blocked["omissions"]["riverside-annex"], "host_room_committed")
        self.assertEqual(saved["status"], "recommendations")
