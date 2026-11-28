import copy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tournament"))
import jev_controller as control
import orchestrator as arena


def answer(action="right_jump", confidence=1):
    probabilities={name:float(name==action) for name in control.ACTIONS}
    return {"model":"jev-test", "answers":{"next_action":{"type":"choice","choice":action,"confidence":confidence,"probabilities":probabilities}}, "usage":{"input_tokens":45,"output_tokens":4}}


class JevControllerTests(unittest.TestCase):
    def test_replanning_receives_measured_previous_failure_and_keeps_timeout_option(self):
        import brain
        result={'attempt':1,'result':'stuck','cause':'not moving','end':[2,1],
                'samples':[[0,0,1,0,0],[1,2,1,0,0]],'control':{'steps':[{'t':0,'right':1}]}}
        rows=[{'kind':'decision','state':{'runner':{'position':[2,1],'onGround':True}},'choice':{'action':'right_sprint'}}]
        feedback=control.attempt_feedback(result,rows,{'waypoints':[[3,1]]})
        with patch.object(brain,'converse',return_value={'text':'{"plan":"提前跳","waypoints":[[2,3],[5,4]]}'}) as model:
            control.plan_with_model({'apiKey':'test','provider':'openai'},{'goal':{'x':5,'y':4}},1,last_attempt=feedback,timeout=None)
        payload=json.loads(model.call_args.args[2])
        self.assertEqual(payload['lastAttempt']['cause'],'not moving')
        self.assertEqual(payload['lastAttempt']['actualSteps'],[{'t':0,'right':1}])
        self.assertIsNone(model.call_args.kwargs['timeout'])

    def test_contestant_plans_waypoints_from_image_without_exposing_key(self):
        import brain
        spec={'apiKey':'private-planner-key','provider':'openai','model':'test'}
        with patch.object(brain,'converse',return_value={'text':'{"plan":"先上平台，再接近旗子","waypoints":[[2,3],[5,4]]}','prompt':12,'completion':8,'ms':100}) as model:
            plan,usage=control.plan_with_model(spec,{'goal':{'x':5,'y':4}},1,[0,0],image_png=b'PNG')
        self.assertEqual(plan['waypoints'],[[2,3],[5,4]])
        self.assertEqual(model.call_args.kwargs['image_png'],b'PNG')
        self.assertNotIn('private-planner-key',model.call_args.args[2])
        self.assertEqual(usage['ms'],100)

    def test_empty_planner_reply_does_not_silently_become_goal_only_route(self):
        import brain
        with patch.object(brain,'converse',return_value={'text':'{}'}):
            with self.assertRaises(control.ControlError):control.plan_with_model({'apiKey':'test','provider':'openai'},{'goal':{'x':5,'y':4}},1)

    def test_local_bypass_only_environment_keeps_enabled_windows_proxy(self):
        with patch.object(control.urllib.request,'getproxies',return_value={'no':'localhost,127.0.0.1'}), patch.object(control.urllib.request,'getproxies_registry',create=True,return_value={'http':'http://127.0.0.1:10808','https':'http://127.0.0.1:10808'}):
            proxies=control.system_proxies()
        self.assertEqual(proxies['https'],'http://127.0.0.1:10808')
        self.assertEqual(proxies['no'],'localhost,127.0.0.1')

    def test_explicit_proxy_environment_is_not_overwritten(self):
        with patch.object(control.urllib.request,'getproxies',return_value={'https':'http://explicit.invalid:8080','no':'localhost'}), patch.object(control.urllib.request,'getproxies_registry',create=True) as registry:
            proxies=control.system_proxies()
        registry.assert_not_called()
        self.assertEqual(proxies['https'],'http://explicit.invalid:8080')

    def test_invalid_or_unknown_choice_is_rejected(self):
        for obj in (answer("teleport"), answer(confidence=float('nan')), [], {"answers":{}}):
            with self.subTest(obj=obj), self.assertRaises(control.ControlError):control.parse_choice(obj)
        bad=answer();bad['answers']['next_action']['probabilities']['jump']=1
        with self.assertRaises(control.ControlError):control.parse_choice(bad)

    def test_config_validates_limits_and_never_prints_key_in_repr(self):
        settings=control.Settings.from_config({"controller":{"apiKey":"private-key"}})
        self.assertNotIn('private-key',repr(settings))
        for row in ({"stepSeconds":3},{"requestTimeoutSec":20},{"minConfidence":float('nan')},{"baseUrl":"http://remote.invalid"}):
            with self.subTest(row=row),self.assertRaises(control.ControlError):control.Settings.from_config({"controller":row})
        with self.assertRaises(control.ControlError):control.JevSelector(control.Settings())

    def test_controller_secret_is_masked_on_existing_public_boundaries(self):
        cfg={"contestants":[],"controller":{"apiKey":"new-jev-secret"}}
        with patch.object(arena,"CFG",cfg):
            self.assertNotIn('new-jev-secret',json.dumps(arena.masked_config()))
            self.assertEqual(arena.public_text('hello new-jev-secret'),'hello ••••')
            self.assertNotIn('new-jev-secret',json.dumps(arena.public_data(cfg)))

    def test_relative_geometry_is_computed_and_trigger_is_not_a_platform(self):
        mp={"terrain":[{"x":4,"y":0,"w":8,"h":2,"isTrigger":False,"collisionTags":"Solid"},
                       {"x":1,"y":1,"w":2,"h":2,"isTrigger":True,"collisionTags":"Solid"}]}
        route=control.RouteProgress(control.route_plan({"waypoints":[[2,2],[10,5]]},[10,5]))
        state=control.compact_state({"position":[1,2],"velocity":[3,0]},mp,route)
        self.assertEqual(state['target'],[10,5])
        self.assertEqual(state['targetRelation']['dx'],9)
        self.assertEqual(len(state['nearbySolidTerrain']),1)
        self.assertEqual(state['nearbySolidTerrain'][0]['topFromMe'],-1)

    def test_stall_feedback_is_measured_and_jump_hold_is_not_claimed_as_takeoff(self):
        route=control.RouteProgress(control.route_plan({},[10,5]))
        observation={'position':[1,2],'velocity':[0,0],'onGround':True,'jumpHeld':True}
        recent=[{'position':[1,2],'action':'right_run'},{'position':[1,2],'action':'right_run'}]
        state=control.compact_state(observation,{},route,recent)
        self.assertTrue(state['movementFeedback']['repeatedHorizontalInputWithoutDisplacement'])
        self.assertTrue(state['movementFeedback']['onGroundWhileJumpHeld'])
        recent[-1]['position']=[0,2]
        self.assertFalse(control.compact_state(observation,{},route,recent)['movementFeedback']['repeatedHorizontalInputWithoutDisplacement'])

    def test_multipart_geometry_reaches_controller_without_using_legacy_size(self):
        mp={'pieces':[{'name':'Stairs','x':4,'y':3,'w':1,'h':1,'geometry':{'colliders':[
            {'shape':'BoxCollider2D','bounds':[1,0,2,1],'trigger':False},
            {'shape':'BoxCollider2D','bounds':[2,1,3,2],'trigger':False}]}}]}
        state=control.compact_state({'position':[1,2],'velocity':[0,0]},mp,control.RouteProgress(control.route_plan({},[10,5])))
        parts=state['nearbyPieces'][0]['collisionBoxes']
        self.assertEqual(parts[0]['relativeBounds'],[0,-2,1,-1])
        self.assertEqual(parts[1]['relativeBounds'],[1,-1,2,0])

    def test_replay_uses_native_times_instead_of_requested_intervals(self):
        steps=[{"t":0,"right":1},{"t":.2333,"jump":1}]
        rows=[{"kind":"decision","duration":.2},{"kind":"result","result":{"ok":True,"timeout":12,"control":{"steps":steps}}}]
        script=control.playback_script(rows,2)
        self.assertEqual(script['steps'][1]['t'],.2333)
        self.assertEqual(script['player'],2)
        with self.assertRaises(control.ControlError):control.playback_script(rows[:1],2)


class FakeGame:
    def __init__(self):self.calls=[];self.sequence=0;self.started=0
    def __call__(self,path,body=None):
        self.calls.append((path,body))
        if path=='/control/start':self.started+=1;self.sequence=1
        if path=='/control/input':
            assert body['sequence']==self.sequence
            self.sequence+=1
            return {"ok":True,"session":"test","sequence":self.sequence-1,"accepted":True,"waiting":True}
        if path.startswith('/control/cancel'):return {"ok":True}
        if self.sequence>2:return {"ok":True,"session":"test","finished":True,"result":{"ok":True,"attempt":1,"result":"goal"}}
        return {"ok":True,"session":"test","sequence":self.sequence,"waiting":True,"observation":{"position":[0,1],"velocity":[0,0],"onGround":True}}


class RunLoopTests(unittest.TestCase):
    def test_multiple_decisions_start_only_one_native_attempt(self):
        game=FakeGame();rows=[]
        selector=type('Selector',(),{'choose':lambda self,state,checkpoint:{"action":"right_jump"}})()
        result=control.run_attempt(game,selector,control.Settings(),1,{},control.route_plan({},[5,3]),record=rows.append)
        self.assertEqual(game.started,1)
        self.assertEqual(result['attempt'],1)
        self.assertEqual(sum(r['kind']=='decision' for r in rows),2)
        self.assertFalse(any('/cancel' in p for p,_ in game.calls))

    def test_model_failure_cancels_session_without_fallback_or_second_attempt(self):
        game=FakeGame()
        def choose(*args):raise control.ControlError('network','连接失败')
        selector=type('Selector',(),{'choose':choose})()
        with self.assertRaises(control.ControlError):control.run_attempt(game,selector,control.Settings(),1,{},control.route_plan({},[5,3]))
        self.assertEqual(game.started,1)
        self.assertTrue(any('/control/cancel' in p for p,_ in game.calls))
        self.assertFalse(any(p=='/control/input' for p,_ in game.calls))


class JevHttpTests(unittest.TestCase):
    def setUp(self):
        owner=self;self.requests=[];self.mode='normal'
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                owner.requests.append((self.path,self.headers.get('Authorization'),json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                if owner.mode=='blocked':time.sleep(1)
                code=401 if owner.mode=='auth' else 302 if owner.mode=='redirect' else 451 if owner.mode=='region' else 200
                self.send_response(code)
                if code==302:self.send_header('Location','http://127.0.0.1:1/no')
                self.send_header('Content-Type','application/json');self.end_headers()
                data={'error':'private-test-key'} if code==401 else answer(confidence=.1 if owner.mode=='uncertain' else 1)
                try:self.wfile.write(json.dumps(data).encode())
                except OSError:pass
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.settings=replace(control.Settings(),api_key='private-test-key',base_url='http://127.0.0.1:%d'%self.server.server_port)

    def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join()

    def test_actual_wire_contract_has_choices_and_keeps_key_out_of_state(self):
        result=control.JevSelector(self.settings).choose({'target':'right'})
        path,auth,body=self.requests[0]
        self.assertEqual(path,'/v1/systemone');self.assertEqual(auth,'Bearer private-test-key')
        self.assertEqual(set(body['questions']['next_action']['criteria']),set(control.ACTIONS))
        self.assertNotIn('private-test-key',json.dumps(body));self.assertEqual(result['action'],'right_jump')

    def test_auth_error_body_does_not_leak_and_redirect_is_not_followed(self):
        for mode,kind in [('auth','http_401'),('redirect','http_302'),('region','http_451')]:
            self.mode=mode
            with self.assertRaises(control.ControlError) as result:control.JevSelector(self.settings).choose({})
            self.assertEqual(result.exception.kind,kind);self.assertNotIn('private-test-key',str(result.exception))
            if mode=='region':self.assertIn('访问地区',str(result.exception))

    def test_low_confidence_is_not_executed(self):
        self.mode='uncertain'
        with self.assertRaises(control.ControlError) as result:control.JevSelector(self.settings).choose({})
        self.assertEqual(result.exception.kind,'uncertain')
        self.assertEqual(result.exception.detail['action'],'right_jump')
        self.assertGreaterEqual(result.exception.detail['latencyMs'],0)

    def test_cancel_works_while_waiting_for_first_response(self):
        self.mode='blocked';started=time.monotonic()
        class Cancelled(Exception):pass
        def checkpoint():
            if time.monotonic()-started>.1:raise Cancelled()
        with self.assertRaises(Cancelled):control.JevSelector(self.settings).choose({},checkpoint)
        self.assertLess(time.monotonic()-started,.9)


if __name__=='__main__':unittest.main()
