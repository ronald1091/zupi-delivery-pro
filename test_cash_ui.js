'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(__dirname+'/app.js','utf8').split('\n');
const pick=prefix=>{const line=source.find(x=>x.startsWith(prefix));assert(line,'Função não encontrada: '+prefix);return line};
let contents=new Map(),calls=0,alerts=[],status=401;
const localStorage={removeItem(k){contents.delete(k)},setItem(k,v){contents.set(k,v)},getItem(k){return contents.get(k)}};
const context=vm.createContext({localStorage,console,state:{demo:true},currentUser:{id:1},notify(s){alerts.push(s)},refresh:async()=>{},api:async()=>{calls++;if(status){let e=Error('Não autorizado');e.httpStatus=status;throw e}return {id:3} }});
vm.runInContext('let cashBusy=false;\n'+pick('function cashPrefix()')+'\n'+pick('async function cashSend('),context);
(async()=>{try{
 const entry={path:'/api/cash/movement',data:{request_id:'id-teste',initiator_id:1}};
 contents.set('zupi_cash_pending_demo_id-teste',JSON.stringify(entry));
 await context.cashSend(entry);assert(contents.has('zupi_cash_pending_demo_id-teste'),'Pendência apagada após falha de autenticação');
 context.currentUser={id:2};await context.cashSend(entry);assert.strictEqual(calls,1);assert(contents.size===1,'Outra conta alterou a pendência');
 context.currentUser={id:1};for(const code of [400,403,409,500]){status=code;await context.cashSend(entry);assert(contents.has('zupi_cash_pending_demo_id-teste'),'Pendência apagada após erro HTTP '+code)}
 status=0;await context.cashSend(entry);assert.strictEqual(contents.size,0);assert.strictEqual(calls,6);
 console.log('Teste do caixa: reenvio preservado e vinculado ao usuário OK');
}catch(e){console.error(e);process.exitCode=1}})();
