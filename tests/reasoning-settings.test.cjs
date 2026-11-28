const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('tournament/dashboard.html','utf8');
const widget=source.slice(source.indexOf('function thinkingFields('),source.indexOf('function buildSettings('));
const controls={};
class Select {
 constructor(value,options){this.options=options.map(([value,label])=>({value,textContent:label}));this.listeners={};this.value=value}
 get value(){return this.current||''}
 set value(value){this.current=this.options.some(o=>o.value===value)?value:''}
 replaceChildren(...options){this.options=options;this.current=options[0]?.value||''}
 addEventListener(event,listener){this.listeners[event]=listener}
 change(value){this.value=value;this.listeners.change?.()}
}
const context={URL,select:(p,l,v,name,options)=>(controls[name]=new Select(v,options)),el:()=>({style:{}}),set:(node,text)=>node.textContent=text};
vm.createContext(context);vm.runInContext(widget,context);
context.thinkingFields({append(){}},{thinking:{type:'disabled'},reasoning_effort:'low'},'0.',{value:'openai',addEventListener(){}},{value:'deepseek-flash',addEventListener(){}},{value:'https://api.deepseek.com',addEventListener(){}});
assert.equal(controls['0.reasoning_effort'].value,'low');
assert.equal(controls['0.reasoning_effort'].disabled,true);
assert.deepEqual(controls['0.reasoning_effort'].options.map(x=>x.value),['','low','high','max']);
controls['0.thinkingMode'].change('enabled');
assert.equal(controls['0.reasoning_effort'].disabled,false);
controls['0.reasoning_effort'].value='';
controls['0.thinkingMode'].change('default');
assert.equal(controls['0.reasoning_effort'].value,'','Clearing to default must not restore the old low value');
context.field=(parent,label,value,name)=>(controls[name]={value});
context.timeLimitFields({append(){}},{thinkTimeoutSec:180,roundBudgetSec:480,thinkTimeoutEnabled:false,roundBudgetEnabled:false});
assert.equal(controls.think.disabled,true);
assert.equal(controls.budget.disabled,true);
assert.equal(controls.think.value,180);
controls.thinkTimeoutEnabled.change('true');
assert.equal(controls.think.disabled,false);
assert.equal(controls.think.max,7200);
assert.equal(controls.budget.disabled,true);
const body=source.slice(source.indexOf('function settingsBody('),source.indexOf('async function saveSettings('));
const values={rounds:'3',attempts:'3',win:'15',level:'FARM','0.name':'测试','0.provider':'openai','0.model':'deepseek-flash','0.baseUrl':'https://api.deepseek.com','0.apiKey':'••••mask','0.character':'SNAKE','0.color':'#4ade80','0.persona':'','0.thinkingMode':'enabled','0.reasoning_effort':'high'};
Object.assign(values,{budget:'480',think:'50',roundBudgetEnabled:'true',thinkTimeoutEnabled:'true',bombStreak:'1',bombCount:'2',decisionTimeout:'20',decisionDefault:'skip_round',retryMax:'3',banterEnabled:'false',visualReviewEnabled:'true'});
context.$=()=>({elements:{namedItem:name=>({value:values[name]})}});
context.config={contestants:[{id:'test',thinking:{type:'disabled'}}]};
vm.runInContext(body,context);
let payload=context.settingsBody();
assert.equal(payload.match.banterEnabled,false);
assert.equal(payload.match.thinkTimeoutEnabled,true);
assert.equal(payload.match.roundBudgetEnabled,true);
values.thinkTimeoutEnabled='false';values.roundBudgetEnabled='false';values.think='900';
assert.equal(context.settingsBody().match.thinkTimeoutEnabled,false);
assert.equal(context.settingsBody().match.roundBudgetEnabled,false);
assert.equal(context.settingsBody().match.thinkTimeoutSec,900);
values.banterEnabled='true';
assert.equal(context.settingsBody().match.banterEnabled,true);
values.rounds='12';values.win='40';
assert.equal(context.settingsBody().match.rounds,12);
assert.equal(context.settingsBody().match.winScore,40);
assert.equal(payload.contestants[0].thinking.type,'enabled');
assert.equal(payload.contestants[0].reasoning_effort,'high');
values['0.thinkingMode']='default';values['0.reasoning_effort']='';
payload=context.settingsBody();
assert.equal(payload.contestants[0].thinking,null);
assert.equal(payload.contestants[0].reasoning_effort,'');
console.log('Browser reasoning controls: disabled state, supported levels, save payload and clearing defaults passed.');
