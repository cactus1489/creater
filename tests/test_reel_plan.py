"""Script planning contracts, with no API calls or video generation."""

import copy
import json
from pathlib import Path
import tempfile
import unittest

from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan, validate_plan
from app.script_writer.providers import ScriptDraft


class PlanTests(unittest.TestCase):
    def test_builds_complete_korean_plan(self):
        plan = create_plan("아침 챙겨 먹기")
        self.assertEqual(plan["account"], "@in_._._sunny")
        self.assertEqual(plan["mode"], "mock")
        self.assertEqual(plan["language"], "ko")
        self.assertEqual(plan["template_key"], "breakfast")
        self.assertEqual(plan["duration_seconds"], 24)
        self.assertIn("아침 챙겨 먹기", plan["title"])
        self.assertEqual(plan["hook"], plan["scenes"][0]["subtitle"])
        self.assertEqual(plan["full_script"], "\n".join(s["narration"] for s in plan["scenes"]))
        self.assertTrue(plan["caption"])
        self.assertTrue(all(tag.startswith("#") for tag in plan["hashtags"]))
        for scene in plan["scenes"]:
            self.assertTrue(scene["video_description"])
            self.assertTrue(scene["video_prompt"])
            self.assertEqual(scene["subtitle"], scene["narration"])

    def test_all_supported_durations_have_continuous_five_scene_timeline(self):
        for duration in range(20, 31):
            with self.subTest(duration=duration):
                scenes = create_plan("작은 습관", duration)["scenes"]
                self.assertEqual([s["role"] for s in scenes],
                                 ["hook", "empathy", "information", "practice", "cta"])
                self.assertEqual((scenes[0]["start_seconds"], scenes[0]["end_seconds"]), (0, 3))
                self.assertEqual(scenes[-1]["end_seconds"], duration)
                for previous, current in zip(scenes, scenes[1:]):
                    self.assertEqual(previous["end_seconds"], current["start_seconds"])
                self.assertTrue(all(s["duration_seconds"] > 0 for s in scenes))
                self.assertEqual(sum(s["duration_seconds"] for s in scenes), duration)

    def test_rejects_invalid_topic_and_duration(self):
        for topic in ("", "  \n ", "가" * 41, "습관\x00", None, 123):
            with self.subTest(topic=topic), self.assertRaises(ValueError):
                create_plan(topic)
        for duration in (19, 31, 24.5, "24", True):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                create_plan("작은 습관", duration)

    def test_normalizes_whitespace(self):
        plan = create_plan("  아침\n 챙겨\t먹기  ")
        self.assertEqual(plan["topic"], "아침 챙겨 먹기")

    def test_topics_select_relevant_templates_and_fallback(self):
        for topic, template, word in (("아침 식사", "breakfast", "아침"),
                                      ("퇴근 후 산책", "movement", "움직"),
                                      ("물 마시기", "water", "컵"),
                                      ("수면 습관", "sleep", "잠"),
                                      ("주말 정리", "general", "한 가지")):
            with self.subTest(topic=topic):
                plan = create_plan(topic)
                self.assertEqual(plan["template_key"], template)
                self.assertIn(word, plan["full_script"])

    def test_provider_can_be_replaced_without_changing_planner(self):
        class CustomProvider:
            name = "custom_mock"
            mode = "mock"

            def generate(self, topic):
                return ScriptDraft("custom", topic, ("후킹", "공감", "정보", "실천", "저장해요"),
                                   ("장면",) * 5, "테스트 캡션", ("#습관",))

        plan = create_plan("테스트", provider=CustomProvider())
        self.assertEqual(plan["provider"], "custom_mock")
        self.assertEqual(plan["hook"], "후킹")

    def test_water_particles_do_not_select_breakfast(self):
        for topic in ("물을 자주 마시는 습관", "아침에 물을 마시는 습관", "물도 챙겨 마시기"):
            with self.subTest(topic=topic):
                plan = create_plan(topic)
                self.assertEqual(plan["template_key"], "water")
                self.assertIn("컵", plan["full_script"])
        self.assertEqual(create_plan("선물 정리")["template_key"], "general")

    def test_fallback_includes_topic_in_spoken_script_and_visual(self):
        first = create_plan("책상 정리")
        second = create_plan("간식 기록하기")
        for plan in (first, second):
            self.assertEqual(plan["template_key"], "general")
            self.assertIn(plan["topic"], plan["full_script"])
            self.assertTrue(any(plan["topic"] in s["video_description"] for s in plan["scenes"]))
        self.assertNotEqual(first["full_script"], second["full_script"])

    def test_api_provider_is_refused_before_invocation(self):
        class ApiProvider:
            name = "future_api"
            mode = "api"

            def generate(self, topic):
                raise AssertionError("외부 Provider를 호출하면 안 됩니다")

        with self.assertRaises(ValueError):
            create_plan("테스트", provider=ApiProvider())

    def test_rejects_broken_scene_data_before_saving(self):
        base = create_plan("아침")
        for field, value in (("end_seconds", 5), ("subtitle", ""), ("video_prompt", "")):
            plan = copy.deepcopy(base)
            plan["scenes"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_plan(plan)

    def test_rejects_inconsistent_full_script(self):
        plan = create_plan("아침")
        plan["full_script"] = "다른 대본"
        with self.assertRaises(ValueError):
            validate_plan(plan)


class SaveTests(unittest.TestCase):
    def test_json_roundtrip_and_existing_file_protection(self):
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            output = Path(directory) / "한글 경로" / "script.json"
            plan = create_plan("아침 챙겨 먹기")
            self.assertEqual(save_plan(plan, output), output.resolve())
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), plan)
            self.assertIn("아침", output.read_text(encoding="utf-8"))
            before = output.read_bytes()
            with self.assertRaises(FileExistsError):
                save_plan(create_plan("산책"), output)
            self.assertEqual(output.read_bytes(), before)

    def test_refuses_paths_outside_jobs_or_non_json(self):
        for output in (JOBS_ROOT.parent / "output/test_reel.mp4", JOBS_ROOT / "script.mp4"):
            with self.subTest(output=output), self.assertRaises(ValueError):
                save_plan(create_plan("습관"), output)

    def test_invalid_plan_is_not_written(self):
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            output = Path(directory) / "script.json"
            plan = create_plan("습관")
            plan["scenes"][0]["start_seconds"] = 1
            with self.assertRaises(ValueError):
                save_plan(plan, output)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
