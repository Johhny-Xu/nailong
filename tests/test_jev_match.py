import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tournament'))
import jev_controller as control
import orchestrator as arena
import recording
import replay


class JevMatchTests(unittest.TestCase):
    def test_lost_leave_ack_is_verified_without_resending_the_transition(self):
        def response(value):
            context=MagicMock();context.__enter__.return_value.read.return_value=json.dumps(value).encode()
            return context
        with patch.object(arena,'stop_match'), patch.object(arena.urllib.request,'urlopen',side_effect=[OSError('connection closed'),response({'scene':'MainMenu'}),response({'sessionActive':False,'timeScale':1,'placementTimer':True})]) as request:
            result=arena.leave_match()
        self.assertTrue(result['ok']);self.assertTrue(result['verified'])
        self.assertEqual(request.call_count,3)
        self.assertEqual(request.call_args_list[0].args[0].method,'POST')
        self.assertTrue(all(isinstance(call.args[0],str) for call in request.call_args_list[1:]))

    def test_unconfirmed_leave_is_not_reported_as_success(self):
        context=MagicMock();context.__enter__.return_value.read.return_value=b'{"scene":"Farm"}'
        with patch.object(arena,'stop_match'), patch.object(arena.urllib.request,'urlopen',side_effect=[OSError('closed'),context]) as request, patch.object(arena.time,'monotonic',side_effect=[0,1,6]), patch.object(arena.time,'sleep'):
            self.assertFalse(arena.leave_match()['ok'])
        self.assertEqual(request.call_count,2)
    def test_normal_start_stays_scripted_and_replay_restores_recorded_motor(self):
        for source, expected in ((None,'script'),({'config':{'controller':{'motor':'jev_skills','allowUncertain':True}}},'jev_skills')):
            with self.subTest(expected=expected), patch.multiple(arena,RUNNING=False,STATE={},TAPE=None,REPLAY_SOURCE=None,RECORD_VIDEO=False,MATCH_MOTOR='script',MATCH_ALLOW_UNCERTAIN=False,STOP=threading.Event(),PAUSE=threading.Event(),RESTART=threading.Event()), patch.object(arena.threading,'Thread') as thread, patch.object(arena.jev_controller,'LocalGame') as live:
                self.assertTrue(arena.start_match(source=source)['ok'])
                self.assertEqual(arena.MATCH_MOTOR,expected)
                live.assert_not_called();thread.return_value.start.assert_called_once()

    def test_restart_keeps_the_explicit_experimental_mode(self):
        with patch.multiple(arena,RUNNING=False,MATCH_MOTOR='jev_skills',MATCH_ALLOW_UNCERTAIN=True,RECORD_VIDEO=True), patch.object(arena,'start_match',return_value={'ok':True}) as start:
            arena.restart_match()
        start.assert_called_once_with(motor='jev_skills',allow_uncertain=True,record_video=True)

    def test_route_validation_keeps_party_message_and_requires_real_waypoints(self):
        checked=arena.validate_jev_route({'plan':'提前跳','waypoints':[[2,3]],'emoji':'smile'}, {'x':5,'y':4})
        self.assertTrue(checked)
        self.assertEqual(checked.value['waypoints'],[[2,3],[5,4]])
        self.assertEqual(checked.value['emoji'],'smile')
        self.assertFalse(arena.validate_jev_route({'steps':[{'t':0,'right':1}]},{'x':5,'y':4}))

    def test_live_attempt_records_actual_inputs_and_separate_jev_usage(self):
        result={'ok':True,'attempt':1,'result':'goal','control':{'steps':[{'t':0,'right':1},{'t':.2333,'jump':1}]}}
        client=Mock(return_value={'session':'old','finished':True})
        selector=Mock();selector.choose_options.return_value={'action':'right_takeoff','latencyMs':550,'usage':{'input_tokens':100,'output_tokens':10}}
        def run(game, model, settings, player, mp, plan, **options):
            choice=model.choose_options({}, {}, '', lambda:None)
            options['record']({'kind':'decision','choice':choice})
            return result
        with tempfile.TemporaryDirectory() as root:
            tape=replay.Tape(Path(root,'replay.json'),{},arena.public_data)
            recorder=Mock();recorder.stamp.return_value=2
            with patch.multiple(arena,CFG={'controller':{'apiKey':'private-test-key'}},STATE={'round':2},LOG_DIR=root,TAPE=tape,RECORDER=recorder,MATCH_ALLOW_UNCERTAIN=False), patch.object(arena.jev_controller,'LocalGame',return_value=client), patch.object(arena.jev_controller,'JevSelector',return_value=selector), patch.object(arena.jev_skills,'run_attempt',side_effect=run) as native, patch.object(arena,'set_player'):
                actual,body,rows,error=arena.run_jev_attempt({'player':3},1,{}, {},8)
                usage=dict(arena.STATE['controllerUsage'])
            self.assertIsNone(error);self.assertEqual(actual,result)
            self.assertEqual(body['steps'][1]['t'],.2333)
            self.assertEqual(native.call_count,1)
            recorder.waited.assert_called_once_with(2,kind='control')
            self.assertEqual(usage,{'calls':1,'prompt':100,'completion':10,'ms':550})
            self.assertEqual(tape.data['events'][0]['kind'],'controller_inputs')
            self.assertNotIn('private-test-key',Path(root,'controller.jsonl').read_text(encoding='utf-8'))

    def test_replay_uses_recorded_input_without_calling_jev(self):
        body={'player':2,'timeout':8,'steps':[{'t':0,'left':1}]}
        source={'events':[{'kind':'controller_inputs','key':[1,2,1],'value':{'body':body,'error':None}}]}
        with tempfile.TemporaryDirectory() as root:
            tape=replay.Tape(Path(root,'replay.json'),{},lambda x:x,source)
            with patch.multiple(arena,TAPE=tape,STATE={'round':1}), patch.object(arena,'game',return_value={'ok':True,'result':'goal'}) as game, patch.object(arena.jev_controller,'JevSelector') as model:
                result,saved,_,error=arena.run_jev_attempt({'player':2},1,{}, {},8)
            model.assert_not_called();self.assertEqual(saved,body)
            game.assert_called_once_with('/attempt',method='POST',body=body,timeout=45)
            self.assertEqual(result['result'],'goal')

    def test_controller_failure_keeps_consumed_native_attempt_without_fallback(self):
        cancelled={'ok':True,'result':'timeout','attempt':1,'cause':'实验控制已取消','control':{'steps':[]}}
        client=Mock(side_effect=[{'session':'old'},{'session':'new','player':1,'finished':True,'result':cancelled}])
        with patch.multiple(arena,CFG={'controller':{'apiKey':'test'}},STATE={'round':1},LOG_DIR=None,TAPE=None,RECORDER=None), patch.object(arena.jev_controller,'LocalGame',return_value=client), patch.object(arena.jev_controller,'JevSelector'), patch.object(arena.jev_skills,'run_attempt',side_effect=control.ControlError('network','连接失败')) as native, patch.object(arena,'gate'), patch.object(arena,'game') as ordinary:
            result,body,_,error=arena.run_jev_attempt({'player':1},1,{}, {},8)
        ordinary.assert_not_called();self.assertEqual(native.call_count,1)
        self.assertEqual(result['attempt'],1);self.assertEqual(body['steps'],[])
        self.assertEqual(error['kind'],'network')

    def test_pause_resume_reaches_native_control_and_failure_does_not_claim_success(self):
        flag=threading.Event()
        with patch.multiple(arena,RUNNING=True,MATCH_MOTOR='jev_skills',PAUSE=flag), patch.object(arena,'pause_jev_control') as native:
            self.assertTrue(arena.pause_match()['paused']);native.assert_called_with(True)
            self.assertFalse(arena.pause_match()['paused']);native.assert_called_with(False)
            native.side_effect=control.ControlError('game','拒绝暂停')
            self.assertFalse(arena.pause_match()['ok']);self.assertFalse(flag.is_set())

    def test_new_short_wait_removal_preserves_action_gaps_and_chat(self):
        waits=[[1,1.6],[1.8,2.4],[3,3.6]]
        self.assertEqual(recording.removal_ranges(waits,[],5),[])
        trimmed=recording.removal_ranges(waits,[[3,4]],5,lead=.03,tail=.03,minimum=.06)
        self.assertEqual(len(trimmed),2)
        self.assertTrue(all(a>=1 and b<=2.4 and (b<=1.6 or a>=1.8) for a,b in trimmed))

    def test_public_tape_controller_settings_never_include_key_or_private_url(self):
        public=replay.public_config({'controller':{'apiKey':'secret','baseUrl':'private','motor':'jev_skills','allowUncertain':True}})
        self.assertEqual(public['controller'],{'motor':'jev_skills','allowUncertain':True})
        self.assertNotIn('secret',json.dumps(public));self.assertNotIn('private',json.dumps(public))


if __name__=='__main__':unittest.main()
