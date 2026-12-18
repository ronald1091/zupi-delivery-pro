'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const lines=fs.readFileSync(__dirname+'/app.js','utf8').split('\n');
const pick=prefix=>{let line=lines.find(x=>x.startsWith(prefix));assert(line,'Função não encontrada: '+prefix);return line};
const db=new Map();
const methods={getItem(k){return db.has(k)?db.get(k):null},setItem(k,v){db.set(k,String(v))},removeItem(k){db.delete(k)}};
const localStorage=new Proxy(methods,{ownKeys(){return [...db.keys()]},getOwnPropertyDescriptor(target,key){return db.has(key)?{configurable:true,enumerable:true,value:db.get(key)}:undefined}});
let status=401,code='',alerts=[],confirmAnswer=false,calls=[];
const context=vm.createContext({localStorage,state:{demo:true},currentUser:{id:1,role:'Administrador'},console,notify(s){alerts.push(s)},refresh:async()=>{},render(){},details(){},number(x){return String(x.id)},confirm(){return confirmAnswer},esc:x=>String(x),api:async(path,body)=>{calls.push({path,body:JSON.stringify(body)});if(status){let e=Error('Falha simulada');e.httpStatus=status;e.code=code;throw e}return {id:7}}});
vm.runInContext('let inFlight=false,items=[],page="new";\n'+['function pendingBase(','function pendingList(','function pendingRead(','function pendingAllowed(','function pendingBegin(','function pendingDiscard(','async function sendPending(','async function sendFinance('].map(pick).join('\n'),context);
function stored(kind,id,owner=1){const key='zupi_'+(kind==='finance'?'finance_pending_':'pending_')+'demo_'+id;const payload={request_id:id,initiator_id:owner,...(kind==='finance'?{entry:{description:'fictício'}}:{order:{customer:'fictício'}})};localStorage.setItem(key,JSON.stringify({owner,payload}));return {key,payload}}
(async()=>{try{
 const a=stored('order','a'),b=stored('order','b');const original=localStorage.getItem(a.key);
 for(const n of [400,401,403,409,500]){status=n;code=n===409?'PRICE_CHANGED':'';await context.sendPending(a.key);assert.strictEqual(localStorage.getItem(a.key),original,'perdido após HTTP '+n);assert(localStorage.getItem(b.key),'outra pendência alterada')}
 context.currentUser={id:2,role:'Administrador'};let count=calls.length;await context.sendPending(a.key);assert.strictEqual(calls.length,count,'outro usuário reenviou');context.currentUser={id:1,role:'Administrador'};
 status=0;await context.sendPending(a.key);assert.strictEqual(localStorage.getItem(a.key),null);assert(localStorage.getItem(b.key));assert(calls.every(c=>c.body===JSON.stringify(a.payload)));
 const f=stored('finance','f');status=403;await context.sendFinance(f.key);assert(localStorage.getItem(f.key));status=0;await context.sendFinance(f.key);assert.strictEqual(localStorage.getItem(f.key),null);
 confirmAnswer=false;context.pendingDiscard('order',b.key);assert(localStorage.getItem(b.key));confirmAnswer=true;context.pendingDiscard('order',b.key);assert.strictEqual(localStorage.getItem(b.key),null);
 localStorage.setItem('zupi_pending_demo',JSON.stringify({request_id:'legado',order:{customer:'fictício'}}));context.currentUser={id:2,role:'Atendente'};count=calls.length;await context.sendPending('zupi_pending_demo');assert.strictEqual(calls.length,count);context.currentUser={id:1,role:'Administrador'};await context.sendPending('zupi_pending_demo');assert.strictEqual(localStorage.getItem('zupi_pending_demo'),null);
 localStorage.setItem('zupi_pending_demo_bad','{');context.currentUser={id:2,role:'Atendente'};context.pendingDiscard('order','zupi_pending_demo_bad');assert(localStorage.getItem('zupi_pending_demo_bad'));context.currentUser={id:1,role:'Administrador'};confirmAnswer=false;context.pendingDiscard('order','zupi_pending_demo_bad');assert(localStorage.getItem('zupi_pending_demo_bad'));confirmAnswer=true;context.pendingDiscard('order','zupi_pending_demo_bad');assert.strictEqual(localStorage.getItem('zupi_pending_demo_bad'),null);
 console.log('Pendências manual e financeira: falhas preservadas, usuário iniciador, reenvio e descarte confirmado OK');
}catch(e){console.error(e);process.exitCode=1}})();
