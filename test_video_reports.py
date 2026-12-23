import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import digest


class VideoReportDeliveryTest(unittest.TestCase):
    def test_release_after_daily_check_does_not_poll_or_repeat(self):
        plan = digest.load_plan()
        now = datetime(2026,12,23,11,tzinfo=ZoneInfo("Europe/Moscow"))
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)/"reports.jsonl"
            reports.write_text(json.dumps({"id":"abc","message":"verified","plan_version":plan["version"]}))
            with patch.object(digest,"STATE",Path(directory)/"state.json"), patch.object(digest,"VIDEO_REPORTS",reports), patch.object(digest,"recent_videos") as poll, patch.object(digest,"send") as send:
                state = digest.load_state()
                state.update(last_plan_check="2026-12-23",last_video_check="2026-12-23",plan_snapshot=digest.plan_snapshot(plan))
                digest.run_plan(state,plan,now)
                digest.run_plan(digest.load_state(),plan,now)
                poll.assert_not_called()
                send.assert_called_once()
                self.assertIn("verified",send.call_args.args[0])

    def test_sends_once_and_recovers_after_send_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports.jsonl"
            reports.write_text("\n".join(json.dumps({"id": key, "message": key})
                                         for key in ("first", "second")), encoding="utf-8")
            state_path = Path(directory) / "state.json"
            with patch.object(digest, "VIDEO_REPORTS", reports), patch.object(digest, "STATE", state_path):
                with patch.object(digest, "send", side_effect=[None, RuntimeError("network")]):
                    with self.assertRaises(RuntimeError):
                        digest.send_video_reports({"version": 2, "statuses": {}})
                self.assertEqual(digest.load_state()["video_report_ids"], ["first"])
                with patch.object(digest, "send") as send:
                    self.assertEqual(digest.send_video_reports(digest.load_state()), 1)
                    send.assert_called_once_with("second")
                    self.assertEqual(digest.send_video_reports(digest.load_state()), 0)

    def test_daily_ready_report_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            baseline = Path(directory) / "baseline.json"
            baseline.write_text(json.dumps({key: [] for key in digest.CHANNELS}))
            now = datetime(2026, 10, 5, 9, 15, tzinfo=ZoneInfo("Europe/Moscow"))
            video = {"id": "Co8EMfLkVoc", "channel": "Тест"}
            with patch.object(digest, "STATE", state_path), patch.object(digest, "VIDEO_BASELINE", baseline), patch.object(digest, "recent_videos", return_value=[video]), patch.object(digest, "send") as send, patch.object(digest, "analyze_video", side_effect=RuntimeError("API")):
                self.assertEqual(digest.check_new_videos(digest.load_state(), now), 0)
                state = digest.load_state()
                self.assertIn(video['id'], state['video_pending'])
                self.assertNotIn(video['id'], state.get('video_report_ids', []))
                self.assertEqual(digest.check_new_videos(state, now), 0)
            with patch.object(digest, "STATE", state_path), patch.object(digest, "VIDEO_BASELINE", baseline), patch.object(digest, "recent_videos", return_value=[video]), patch.object(digest, "send") as send, patch.object(digest, "analyze_video", return_value="Готовый проверенный отчёт"):
                self.assertEqual(digest.check_new_videos(digest.load_state(), now.replace(day=6)), 1)
                send.assert_called_once_with("Готовый проверенный отчёт")
                self.assertEqual(digest.load_state()['video_pending'], {})
                self.assertEqual(digest.check_new_videos(digest.load_state(), now.replace(day=7)), 0)

    def test_recovers_previous_link_notification(self):
        with tempfile.TemporaryDirectory() as directory:
            baseline = Path(directory) / 'baseline.json'
            baseline.write_text(json.dumps({key: [] for key in digest.CHANNELS}))
            state = {'version': 2, 'video_seen': {next(iter(digest.CHANNELS)): ['Co8EMfLkVoc']}}
            now = datetime(2026, 10, 5, 9, tzinfo=ZoneInfo('Europe/Moscow'))
            with patch.object(digest, 'STATE', Path(directory) / 'state.json'), patch.object(digest, 'VIDEO_BASELINE', baseline), patch.object(digest, 'recent_videos', return_value=[]), patch.object(digest, 'analyze_video', return_value='Отчёт'), patch.object(digest, 'send') as send:
                self.assertEqual(digest.check_new_videos(state, now), 1)
                send.assert_called_once_with('Отчёт')


if __name__ == "__main__":
    unittest.main()

class PlanOnlyVideoTest(unittest.TestCase):
    def setUp(self):
        no_archive = patch.object(digest, 'VIDEO_REPORTS', Path('/nonexistent-capital-fixture'))
        no_archive.start()
        self.addCleanup(no_archive.stop)

    def test_checked_reports_are_grouped_without_replay(self):
        from signals import load_plan
        with tempfile.TemporaryDirectory() as directory:
            baseline=Path(directory)/'baseline.json'
            baseline.write_text(json.dumps({k:[] for k in digest.CHANNELS}))
            now=datetime(2026,11,28,10,tzinfo=ZoneInfo('Europe/Moscow'))
            video={'id':'Co8EMfLkVoc','channel':'Тест'}
            with patch.object(digest,'STATE',Path(directory)/'state.json'),patch.object(digest,'VIDEO_BASELINE',baseline),patch.object(digest,'recent_videos',return_value=[video]),patch.object(digest,'analyze_video',return_value='full report'),patch.object(digest,'plan_proposal',return_value=None),patch.object(digest,'send') as send:
                state=digest.load_state()
                self.assertEqual(digest.check_new_videos(state,now,load_plan()),1)
                self.assertEqual(digest.check_new_videos(state,now.replace(day=29),load_plan()),0)
                send.assert_called_once()
                self.assertIn("full report",send.call_args.args[0])
                self.assertIn(video['id'],state['video_reviewed_ids'])
                self.assertEqual(state['video_pending'],{})

    def test_same_proposal_from_different_videos_is_sent_once(self):
        from signals import load_plan
        with tempfile.TemporaryDirectory() as directory:
            baseline=Path(directory)/'baseline.json';baseline.write_text(json.dumps({k:[] for k in digest.CHANNELS}))
            now=datetime(2026,11,28,10,tzinfo=ZoneInfo('Europe/Moscow'))
            videos=[{'id':'Co8EMfLkVoc','channel':'Тест'},{'id':'DgrMwgrgBLQ','channel':'Тест'}]
            with patch.object(digest,'STATE',Path(directory)/'state.json'),patch.object(digest,'VIDEO_BASELINE',baseline),patch.object(digest,'recent_videos',return_value=videos),patch.object(digest,'analyze_video',return_value='report'),patch.object(digest,'plan_proposal',return_value=('same-action','Было → предлагаю')),patch.object(digest,'send') as send:
                state=digest.load_state();digest.check_new_videos(state,now,load_plan())
                self.assertEqual(sum('Было → предлагаю' in c.args[0] for c in send.call_args_list),1)

class ArchiveTest(unittest.TestCase):
    def test_batch_ack_and_restored_public_video(self):
        plan = digest.load_plan()
        now = datetime(2026,12,23,11,tzinfo=ZoneInfo("Europe/Moscow"))
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)/"reports.jsonl"
            p.write_text(json.dumps(dict(id="batch",members=["a","b"],restricted=["c"],message="summary",plan_version=plan["version"])))
            with patch.object(digest,"STATE",p.with_name("state.json")), patch.object(digest,"VIDEO_REPORTS",p), patch.object(digest,"send") as send:
                state = digest.load_state()
                state.update(last_plan_check="2026-12-23",last_video_check="2026-12-23",video_release=plan["version"],plan_snapshot=digest.plan_snapshot(plan),video_pending={x:{"id":x} for x in "abc"},video_seen={"k-zyry":list("abc")})
                send.side_effect=RuntimeError()
                with self.assertRaises(RuntimeError):
                    digest.run_plan(state,plan,now)
                self.assertEqual(len(state["video_pending"]),3)
                send.reset_mock()
                send.side_effect=None
                digest.run_plan(state,plan,now)
                state=digest.load_state()
                digest.run_plan(state,plan,now)
                send.assert_called_once_with("summary")
                self.assertEqual(state["video_pending"],{})
                self.assertEqual(state["video_reviewed_ids"],["a","b"])
                with patch.object(digest,"recent_videos",return_value=[]), patch.object(digest,"analyze_video") as analyze:
                    digest.check_new_videos(state,now.replace(day=24),plan)
                    analyze.assert_not_called()
                with patch.object(digest,"recent_videos",return_value=[{"id":"c","channel":"channel"}]), patch.object(digest,"analyze_video",return_value="review") as analyze, patch.object(digest,"plan_proposal",return_value=None):
                    digest.check_new_videos(state,now.replace(day=25),plan)
                    analyze.assert_called_once()
