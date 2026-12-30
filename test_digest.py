import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import digest


BASE = {"btc": 86000, "eth": 2700, "usd": 83, "usd_date": "27/09/2026",
        "jpy": 157, "ndx": 26000, "ndx_drawdown": -3}


class DigestTest(unittest.TestCase):
    def setUp(self):
        legacy = patch.object(digest, 'load_plan', return_value=None)
        legacy.start()
        self.addCleanup(legacy.stop)
        formatter = patch.object(digest, 'format_event', return_value='Approved action')
        formatter.start()
        self.addCleanup(formatter.stop)
        for name in ('check_new_videos', 'send_video_reports'):
            mock = patch.object(digest, name, return_value=0)
            mock.start()
            self.addCleanup(mock.stop)

    def test_first_run_silent_then_one_event(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest, "STATE", Path(directory) / "state.json"):
                with patch.object(digest, "send") as send:
                    with patch.object(digest, "fetch_quotes", return_value=BASE):
                        digest.main()
                        digest.main()
                    send.assert_not_called()
                    with patch.object(digest, "fetch_quotes", return_value=dict(BASE, usd=84.2)):
                        digest.main()
                        digest.main()
                    self.assertEqual(send.call_count, 1)
                    with patch.object(digest, "fetch_quotes", return_value=BASE):
                        digest.main()
                    self.assertEqual(send.call_count, 2)

    def test_observation_without_action_is_silent_and_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest, "STATE", Path(directory) / "state.json"), patch.object(digest, "send") as send, patch.object(digest, "format_event", return_value=None):
                with patch.object(digest, "fetch_quotes", return_value=BASE):
                    digest.main()
                with patch.object(digest, "fetch_quotes", return_value=dict(BASE, usd=84.2)):
                    digest.main()
                    digest.main()
                send.assert_not_called()
                self.assertEqual(digest.load_state()["statuses"]["usd_high"], "active")

    def test_disconnect_is_retried(self):
        import http.client
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"ok"
        with patch.object(digest.urllib.request, "urlopen", side_effect=[http.client.RemoteDisconnected(), response]) as request, patch.object(digest.time, "sleep"):
            self.assertEqual(digest.http_get("https://example.org"), b"ok")
            self.assertEqual(request.call_count, 2)

    def test_only_persistent_failure_alerts_once(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest, "STATE", Path(directory) / "state.json"), patch.object(digest, "TOKEN", "test"), patch.object(digest, "CHAT_ID", "test"), patch.object(digest, "send") as send:
                digest.record_failure()
                digest.record_failure()
                send.assert_not_called()
                digest.record_failure()
                digest.record_failure()
                self.assertEqual(send.call_count, 1)
                with patch.object(digest, "fetch_quotes", return_value=BASE):
                    digest.main()
                self.assertEqual(digest.load_state()["consecutive_failures"], 0)

    def test_failed_send_preserves_old_state_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest, "STATE", Path(directory) / "state.json"):
                with patch.object(digest, "fetch_quotes", return_value=BASE):
                    with patch.object(digest, "send"):
                        digest.main()
                with patch.object(digest, "fetch_quotes", return_value=dict(BASE, usd=84.2)):
                    with patch.object(digest, "send", side_effect=RuntimeError("telegram")):
                        with self.assertRaises(RuntimeError):
                            digest.main()
                    self.assertEqual(digest.load_state()["statuses"]["usd_high"], "inactive")



class PlanDigestTest(unittest.TestCase):
    def setUp(self):
        from signals import load_plan
        from zoneinfo import ZoneInfo
        from datetime import datetime
        self.plan=load_plan()
        self.now=datetime(2026,11,28,10,tzinfo=ZoneInfo('Europe/Moscow'))

    def test_daily_check_and_plan_diff_are_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest,'STATE',Path(directory)/'state.json'), patch.object(digest,'send') as send, patch.object(digest,'fetch_plan_quotes',return_value={}), patch.object(digest,'check_new_videos') as videos:
                state=digest.load_state()
                digest.run_plan(state,self.plan,self.now)
                digest.run_plan(state,self.plan,self.now)
                self.assertEqual(send.call_count,1)
                self.assertEqual(videos.call_count,1)
                self.assertIn('обновлён план',send.call_args.args[0])

    def test_failed_plan_delivery_is_retried_without_losing_diff(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest,'STATE',Path(directory)/'state.json'),patch.object(digest,'send',side_effect=RuntimeError('network')):
                state=digest.load_state()
                with self.assertRaises(RuntimeError):digest.run_plan(state,self.plan,self.now)
                self.assertNotIn('plan_snapshot',state)
                self.assertNotIn('last_plan_check',state)

    def test_deadline_once_and_no_legacy_report_dispatch(self):
        from signals import plan_snapshot
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest,'STATE',Path(directory)/'state.json'),patch.object(digest,'send') as send,patch.object(digest,'fetch_plan_quotes',return_value={}),patch.object(digest,'check_new_videos'),patch.object(digest,'send_video_reports',side_effect=AssertionError('must not replay')):
                state={'version':2,'plan_snapshot':plan_snapshot(self.plan)}
                digest.run_plan(state,self.plan,self.now.replace(month=12,day=4))
                digest.run_plan(state,self.plan,self.now.replace(month=12,day=5))
                send.assert_not_called()
                self.plan["review_by"] = "2027-03-20"
                state["plan_snapshot"] = plan_snapshot(self.plan)
                digest.run_plan(state,self.plan,self.now.replace(year=2027,month=3,day=4))
                digest.run_plan(state,self.plan,self.now.replace(year=2027,month=3,day=5))
                self.assertEqual(send.call_count,1)
                self.assertIn('2 782 322 ₽',send.call_args.args[0])

    def test_mobile_reminders_once_and_no_links(self):
        plan = self.plan
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(digest,'STATE',Path(directory)/'state.json'), patch.object(digest,'send') as send, patch.object(digest,'check_new_videos'), patch.object(digest,'fetch_plan_quotes',return_value={}):
                state=digest.load_state()
                for y,m,d in [(2026,12,27),(2026,12,29),(2026,12,30),(2027,1,15),(2027,1,16),(2027,3,4),(2027,3,5)]:
                    digest.run_plan(state,plan,self.now.replace(year=y,month=m,day=d))
                messages=[c.args[0] for c in send.call_args_list]
                self.assertEqual(len(messages),5)
                for msg in messages:
                    self.assertNotIn('http',msg)
                    self.assertLess(len(msg),300)
                for msg,expected in zip(messages,['обновлён план','НДФЛ','ИИС-3','Пересмотр','2 782 322 ₽']):
                    self.assertIn(expected,msg)


class PaperAgentTest(unittest.TestCase):
    def setUp(self):
        import capital_short as sim
        mock_data = patch.object(sim,"spike_data",return_value={})
        self.data = mock_data.start()
        self.addCleanup(mock_data.stop)
        self.s = sim
        self.d = sim.START
        self.m = unittest.mock.Mock()
        self.m.oi_change.return_value = 0.
        self.m.funding.return_value = (-.001, False)
        self.m.bars.side_effect = self.bars

    def bars(self, symbol, interval, start, end):
        step = self.s.HOUR if interval == '1h' else self.s.DAY
        return [dict(open=100, close=90 if symbol!='ETH-USDT' and k == end-step else 100,
                     low=99, high=101, volume=20000) for k in range(start,end,step)]

    def test_fee_window_and_missing(self):
        import json
        s=self.s
        series=[[(self.d-i*s.DAY)//1000,1e6 if i<2 else 70 if i<9 else 100] for i in range(37)]
        self.m.get.return_value=json.dumps(dict(totalDataChart=series))
        self.assertAlmostEqual(s.fee_change(self.m,"ARB",self.d),-.30)
        self.m.get.return_value=json.dumps(dict(totalDataChart=series[:-1]))
        self.assertRaises(KeyError,s.fee_change,self.m,"ARB",self.d)
        self.m.get.side_effect=TimeoutError()
        self.assertEqual(s.daily_fees({},self.m,self.d),{})

    def test_d_is_subset_and_not_additive(self):
        s=self.s
        now=self.d+8*s.HOUR
        state=dict(started=1,days={},d_fees={str(self.d):{"AAVE":-.3,"ACE":-.20}})
        bars=[(100,101,99,100,1000)]*302
        bars[299]=(120,121,119,120,120000)
        bars[300]=(118,119,116,117,1000)
        self.data.return_value={sym:bars for sym in s.SPIKE_SYMBOLS}
        notes=[]
        s.spikes(state,self.m,now,notes)
        trades=state["days"]["28.12"]["trades"]
        self.assertEqual([t["symbol"] for t in trades if t["d_match"]],["AAVE-USDT"])
        self.assertEqual(sum("C+D" in line for line in notes),1)
        self.assertEqual(sum(t["amount"] for t in trades),s.CAP)
        for t in trades:
            t["net"]=1.
        result=s.summary(state["days"])
        self.assertIn("D · внутри C · 1 из 2",result)
        self.assertIn("После расходов: +6.00",result)
        self.m.get.assert_not_called()

    def test_f_partial_and_tail_after_week(self):
        s = self.s
        day = s.END-s.DAY
        state = dict(started=1,days={})
        notes = []
        rows = [dict(open=100,high=101,close=100)]*199+[dict(open=101,high=102,close=96)]
        self.assertIsNone(s.f_signal(rows[:59]))
        self.m.bars.side_effect = None
        self.m.bars.return_value = rows
        s.f_tick(state,self.m,day,notes)
        pos = state["days"]["03.01"]["trades"][0]
        self.assertEqual(pos["amount"],50)
        s.f_tick(state,self.m,day,notes)
        self.assertEqual(len(notes),1)
        self.m.bars.return_value = [dict(open=100,high=101,low=89)]*24
        self.assertIn("F открыта",s.tick(state,self.m,s.END))
        self.assertEqual(len(pos["parts"]),1)
        self.assertIsNone(s.tick(state,self.m,s.END))
        self.m.bars.return_value = [dict(open=88,high=91,low=69)]
        self.assertIn("Все части закрыты",s.tick(state,self.m,s.END+s.HOUR))
        self.assertEqual(len(pos["parts"]),3)
        self.assertAlmostEqual(pos["net"],50*(.2-.001-.0015*1.8))
        self.assertTrue(state["done"])

    def test_f_stop_after_partial_and_shared_budget(self):
        s = self.s
        state = dict(started=1,days={"28.12":dict(trades=[dict(rule="E",symbol="X",amount=50)])})
        s.f_tick(state,self.m,self.d,[])
        self.m.bars.assert_not_called()
        p = dict(rule="F",symbol="ETH-USDT",price=100,start=self.d,amount=50,parts=[],cursor=self.d)
        state["days"]["28.12"]["trades"] = [p]
        self.m.bars.side_effect = None
        self.m.bars.return_value = [dict(open=100,high=102,low=90),dict(open=99,high=105,low=68)]
        s.f_tick(state,self.m,self.d+2*s.HOUR,[])
        self.assertEqual([x["exit"] for x in p["parts"]],[90,104])
        self.assertAlmostEqual(sum(x["amount"] for x in p["parts"]),50)

    def test_e_shared_cap_exit_and_summary(self):
        s = self.s
        now = self.d + s.HOUR
        state = dict(started=1, days={})
        bars = [(100,101,99,100,1000)]*302
        bars[299:301] = [(120,121,119,120,120000),(118,119,116,117,1000)]
        self.data.return_value = {sym:bars for sym in s.SPIKE_SYMBOLS}
        self.m.oi_change.return_value = -.04
        notes = []
        s.spikes(state,self.m,now,notes)
        trades = state["days"]["28.12"]["trades"]
        self.assertEqual([x["amount"] for x in trades], [50,15,15])
        self.assertEqual(len(set(x["symbol"] for x in trades)), 3)
        self.assertEqual(trades[0]["rule"],"E")
        s.spikes(state,self.m,now,notes)
        self.assertEqual(len(trades),3)
        bars[301] = (100,102,89,91,1000)
        bars.append((91,))
        self.data.return_value = {sym:bars[1:] for sym in s.SPIKE_SYMBOLS}
        s.spikes(state,self.m,now+s.STEP,notes)
        self.assertAlmostEqual(trades[0]["net"],50*(.1-.001-.0015-.0002*.9))
        self.assertIn("E · +4.87 USDT · закрыто 1",s.summary(state["days"]))

    def test_e_time_alignment(self):
        s = self.s
        t = self.d
        rows = [dict(symbol="BTCUSDT", timestamp=t-i*s.STEP, sumOpenInterest=v)
                for i,v in [(13,100),(1,95),(0,150)]]
        m = s.Market(lambda *args,**kwargs: s.json.dumps(rows))
        self.assertAlmostEqual(m.oi_change("BTC-USDT",t),-.05)
        rows.pop(1)
        with self.assertRaises(KeyError):
            m.oi_change("BTC-USDT",t)

    def test_spike_unlimited_daily_shared_cap(self):
        s=self.s
        now=self.d+10*s.HOUR
        state=dict(started=1,days={"28.12":dict(trades=[dict(rule="A",price=100,symbol="AB")])})
        bars=[(100,101,99,100,1000)]*302
        bars[299]=(120,121,119,120,120000)
        bars[300]=(118,119,116,117,1000)
        self.assertIsNone(s.spike_signal(bars[:300]+[(120,121,119,120,1000)],301))
        self.data.return_value={sym:bars for sym in s.SPIKE_SYMBOLS}
        notes=[]
        s.spikes(state,self.m,now,notes)
        self.assertEqual(len(notes),5)
        s.spikes(state,self.m,now,notes)
        self.assertEqual(len(notes),5)
        bars[301]=(100,120,70,100,1000)
        bars.append((100,))
        s.spikes(state,self.m,now+s.STEP,notes)
        trades=state["days"]["28.12"]["trades"]
        self.assertEqual(len(trades),11)
        self.assertTrue(all(x["reason"]=="стоп" for x in trades[1:6]))
        self.assertEqual(sum("net" not in x for x in trades),6)

    def test_midnight_spike_survives_daily_open(self):
        s=self.s
        state=dict(started=1,days={})
        bars=[(100,101,99,100,1000)]*302
        bars[299]=(120,121,119,120,120000)
        bars[300]=(118,119,116,117,1000)
        self.data.return_value={sym:bars for sym in s.SPIKE_SYMBOLS}
        s.tick(state,self.m,self.d)
        self.data.return_value={}
        with patch.object(s,"leaders",return_value=[[(.1,"AB")],0]):
            s.tick(state,self.m,self.d+4*s.HOUR)
        self.assertEqual(len(state["days"]["28.12"]["trades"]),6)
        self.assertTrue(all(t["rule"]=="C" for t in state["days"]["28.12"]["trades"]))

    def test_limit_no_lookahead_and_finish(self):
        s=self.s
        book={}
        self.assertIn('СИМУЛЯЦИЯ',s.tick(book,self.m,self.d-1))
        picks=[(.2,'A-USDT'),(.1,'B-USDT'),(.05,'C-USDT')]
        with patch.object(s,'leaders',return_value=(picks,0)):
            self.m.bars.side_effect=lambda *a: [dict(row,close=99) for row in self.bars(*a)] if a[1]=='1h' else self.bars(*a)
            now=self.d+4*s.HOUR
            self.assertIn('90/90',s.tick(book,self.m,now))
            self.assertIsNone(s.tick(book,self.m,now))
            self.assertEqual(len(book['days']['28.12']['trades']),6)
            self.assertIn('конец суток',s.tick(book,self.m,self.d+s.DAY))
            self.assertIn('Итог',s.tick(book,self.m,s.END))
            self.assertIsNone(s.tick(book,self.m,s.END+s.DAY))

    def test_stop_first_and_fees(self):
        self.m.bars.side_effect=None
        self.m.bars.return_value=[dict(open=100,low=80,high=120)]
        trade=dict(price=100,symbol='A-USDT',rule='A',amount=15)
        self.s.settle(self.m,self.d,trade,self.d+5*self.s.HOUR)
        self.assertEqual(trade['reason'],'стоп')
        self.assertAlmostEqual(trade['net'],15*(-.15-.001-.0015*2.15))

    def test_off_and_missing_data(self):
        with patch.object(self.s,'regime',return_value=(False,'BTC')):
            self.assertFalse(self.s.open_day(self.m,self.d)['trades'])
        with self.assertRaises(KeyError):
            self.s.Market(lambda *a,**k:'{"code":0,"data":[]}').bars('BTC-USDT','1d',0,self.s.DAY)
        self.assertIsNone(self.s.tick({},self.m,self.s.END))

    def test_retry_telegram_without_reopening(self):
        state={}
        with patch('digest.save_state'), patch('digest.send',side_effect=[RuntimeError(),None]) as send, patch.object(self.s,'tick',return_value='demo') as tick:
            digest.paper_run(state)
            digest.paper_run(state)
            self.assertEqual(tick.call_count,1)
            self.assertEqual(send.call_count,2)
            self.assertNotIn('pending',state['paper_20261228'])

    def test_loss_gate_and_no_late_entry(self):
        day=self.d+self.s.DAY
        state=dict(started=1,days={"28.12":dict(trades=[dict(net=-25,rule='A')])})
        with patch.object(self.s,'leaders') as leaders:
            msg=self.s.tick(state,self.m,day+4*self.s.HOUR)
            self.assertIn("лимит потерь",msg)
            self.s.tick(state,self.m,day+self.s.DAY+5*self.s.HOUR)
            self.assertTrue(state['days']['30.12']['gap'])
            leaders.assert_not_called()

    def test_real_clock_replay(self):
        state={}
        with patch.object(self.s,'leaders',return_value=([(.08,"ABC-USDT")],0)):
            self.s.tick(state,self.m,self.d-1)
            for i in range(169):
                self.s.tick(state,self.m,self.d+i*self.s.HOUR)
        self.assertTrue(state["done"])
        self.assertEqual(len(state["days"]),7)
        for rec in state["days"].values():
            self.assertEqual(len(rec["trades"]),1)
            self.assertIn("net",rec["trades"][0])
            self.assertTrue(rec["skipped"])


if __name__ == "__main__":
    unittest.main()


class MobileNotificationTest(unittest.TestCase):
    def test_preview_once_and_cards(self):
        state = {}
        def ok(method, fields, photo=None, **kw):
            self.assertIn("ТЕСТ", fields.get("caption",fields.get("text")))
            if method == "sendPhoto":
                self.assertTrue(photo.startswith(b"\x89PNG"))
                self.assertIn("СИМУЛЯЦИЯ",fields["caption"])
                self.assertIn("cap:open",fields["reply_markup"])
            return dict(photo=bool(photo),message_id=1)
        with patch.object(digest, "telegram", side_effect=ok) as api, patch.object(
                digest, "save_state"), patch.object(digest,"CHAT_ID","1"), patch.dict(
                digest.os.environ, CAPITAL_PREVIEW_UNTIL=str(int(digest.time.time()+300))), patch.object(digest.time,"sleep"):
            self.assertTrue(digest.preview_notifications(state))
            self.assertFalse(digest.preview_notifications(state))
            self.assertNotIn("paper_20261228",state)
            self.assertEqual([x.args[0] for x in api.call_args_list],
                             ["sendMessage","sendPhoto","sendPhoto","sendMessage"])

    def test_html_and_access(self):
        self.assertIn("&lt;tag&gt; &amp;", digest.telegram_text("Видео\n<tag> & текст"))
        query = {"id":"q", "data":"cap:stats","from":{"id":2},"message":{"chat":{"id":1}}}
        with patch.object(digest,"CHAT_ID","1"), patch.object(digest,"telegram") as api, patch.object(
                digest,"load_state",return_value={}):
            digest.handle_button(query)
            api.assert_not_called()
            query["from"]["id"]=1
            digest.handle_button(query)
            self.assertEqual(api.call_count,2)
            self.assertIn("Закрыто",api.call_args.args[1]["text"])

    def test_partial_delivery_resumes(self):
        state = {}
        with patch("digest.save_state"), patch("digest.send",side_effect=[1,RuntimeError(),2]) as send, patch(
                "capital_short.tick",return_value="first\fsecond") as tick, patch.object(digest.time,"sleep"):
            digest.paper_run(state)
            digest.paper_run(state)
            self.assertEqual(tick.call_count,1)
            self.assertEqual([x.args[0] for x in send.call_args_list],["first","second","second"])
