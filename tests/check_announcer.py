import ast, os, sys, time, datetime, threading, json, random, types, copy

def load(path):
    tree=ast.parse(open(path).read())
    nodes=[]
    start=None
    for i,n in enumerate(tree.body):
        if isinstance(n,ast.FunctionDef) and n.name in ("pname","_is_valid_goal","_goal_last_touch","live_update_state","live_event","_trigger_demo_sound","_trigger_end_callout"):
            nodes.append(n)
        elif isinstance(n,ast.FunctionDef) and n.name.startswith("_ann_"):
            nodes.append(n)
        elif isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ("ANN","ANNOUNCER_LABELS","ANNOUNCER_EVENTS","_ANNOUNCER_LAST_ID") for t in n.targets):
            nodes.append(n)
    nodes.sort(key=lambda n:n.lineno)
    g=dict(time=time,json=json,random=random,now=datetime.datetime.now,TEAM={0:"Blue",1:"Orange"},
           LIVE_LOCK=threading.Lock(),LIVE_AIR_LOCK=threading.Lock(),
           LIVE={"teams":{0:{"score":0},1:{"score":0}},"players":[]},
           SOUND_EVENT=None,END_CALLOUT=None,_MY_DEMO_COUNT=0,_MY_DEMO_TIMES=[],
           log=lambda *a: (_ for _ in ()).throw(AssertionError(a)),
           push=lambda **kw:None,set_event=lambda *a:None,set_toast=lambda *a,**kw:None,
           is_me=lambda n:n in ("DemoPlayer","[CLAN] DemoPlayer"),
           _get_air_trend_and_latest=lambda:(None,None),_live_air_snapshot=lambda *a:{},
           rl_tts=types.SimpleNamespace(build_end_callout=lambda **kw:{"id":int(time.time()*1000),"speech_text":"debrief"}))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),path,"exec"),g)
    return g

def run(path):
 g=load(path)
 g["LIVE"]["arena"]=None
 E=g["live_event"]
 def state(a,b,clock=120,ot=False,team=1,guid="m"):
  g["live_update_state"]({"MatchGuid":guid,"Game":{"Teams":[{"TeamNum":0,"Score":b if team==1 else a},{"TeamNum":1,"Score":a if team==1 else b}],"TimeSeconds":clock,"bOvertime":ot},
    "Players":[{"Name":"DemoPlayer","TeamNum":team},{"Name":"Opponent","TeamNum":1-team}]})
 def start(team=1):
  E("MatchCreated",{"MatchGuid":"m"});state(0,0,300,team=team)
 def end(w=1):
  E("MatchEnded",{"MatchGuid":"m","WinnerTeamNum":w})
  return (g["END_CALLOUT"] or {}).get("announcer",{}).get("clip")
 def clips():return [e["clip"] for e in g["ANNOUNCER_EVENTS"]]
 def clear():g["ANNOUNCER_EVENTS"].clear()
 for team in (0,1):
  for mine,opp,won,want in [
   (1,0,True,"flawless_victory"),(5,0,True,"flawless_victory"),
   (5,1,True,"babality"),(6,1,True,"babality"),(4,1,True,None),
   (1,5,False,None),(0,1,False,None),(2,2,False,None)]:
   start(team);state(mine,opp,team=team)
   got=end(team if won else 1-team)
   assert got==want,(team,mine,opp,won,got,want)
   before=g["END_CALLOUT"];end(team)
   assert g["END_CALLOUT"] is before

 # Final goal before the next state update.
 start();E("GoalScored",{"MatchGuid":"m","Scorer":{"Name":"DemoPlayer","TeamNum":1},"GoalSpeed":50})
 E("GoalScored",{"MatchGuid":"m","Scorer":{"Name":"DemoPlayer","TeamNum":1},"GoalSpeed":50})
 state(2,0)
 assert g["ANN"]["score"]=={0:0,1:2}
 E("GoalScored",{"MatchGuid":"m","Scorer":{"Name":"DemoPlayer","TeamNum":1},"GoalSpeed":50})
 assert end()=="flawless_victory"

 r=g["random"].random
 try:
  for value,want in [(0,"babality"),(.199,"babality"),(.2,"annihilated"),(.349,"annihilated"),(.35,"fatality"),(.99,"fatality")]:
   start();clear();g["random"].random=lambda v=value:v
   g["_trigger_demo_sound"]("DemoPlayer","Opponent")
   assert clips()==[want],(value,clips())
  clear();g["_trigger_demo_sound"]("Opponent","DemoPlayer");assert clips()==["humiliation"]
  clear();g["_trigger_demo_sound"]("Opponent","Other");assert clips()==[]

  start();clear()
  g["random"].random=lambda:.099
  E("GoalScored",{"Scorer":{"Name":"DemoPlayer","TeamNum":1},"GoalSpeed":50})
  assert clips()==["toasty"]
  clear();g["random"].random=lambda:.10
  E("GoalScored",{"Scorer":{"Name":"DemoPlayer","TeamNum":1},"GoalSpeed":50});assert clips()==[]
  g["random"].random=lambda:0
  E("GoalScored",{"Scorer":{"Name":"Opponent","TeamNum":0},"GoalSpeed":50});assert clips()==[]
  E("GoalScored",{"Scorer":{"Name":"DemoPlayer","TeamNum":1},"BallLastTouch":{"Player":{"Name":"DemoPlayer","TeamNum":0}},"GoalSpeed":50})
  assert clips()==[]

  start();clear()
  state(1,0,31);state(0,0,30);state(1,2,29);state(2,1,20,ot=True)
  assert clips()==[],clips()
  E("ClockUpdatedSeconds",{"MatchGuid":"m","TimeSeconds":30,"bOvertime":False})
  state(2,1,10);state(2,1,20)
  assert clips()==["finish_him"],clips()
  end();state(2,1,10)
  assert clips()==["finish_him"]
  E("MatchDestroyed",{"MatchGuid":"m"})
  start();clear();state(1,0,0);assert clips()==["finish_him"]
 finally:g["random"].random=r
 print("backend tests passed:",path)

if __name__=="__main__":
 for p in sys.argv[1:]:run(p)
