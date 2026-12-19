'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(__dirname+'/menu.html','utf8'),script=fs.readFileSync(__dirname+'/menu.js','utf8');
// O cardápio do cliente não pode ter links para o painel da loja.
assert.doesNotMatch(html,/href="\/"/);
assert.doesNotMatch(html,/painel|Área da loja/i);
const catalog={demo:true,business:'ZUPI Teste',open:true,delivery:500,version:'v1',sizes:[{name:'300 ml',price:1200,limit:3}],complements:['Banana'],extras:[{name:'Nutella',price:300}],promotions:[{id:0,name:'Promoção teste',description:'Oferta fictícia',product:'300 ml',price:800,recipe_fixed:true,complements:['Banana'],extras:['Nutella']}]};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const response=(status,body)=>({ok:status>=200&&status<300,status,json:async()=>body});
function storageFor(map){return {get length(){return map.size},key(i){return [...map.keys()][i]??null},getItem(k){return map.has(k)?map.get(k):null},setItem(k,v){map.set(k,String(v))},removeItem(k){map.delete(k)}}}
function browser({map=new Map(),id='pedido-ficticio',answers=[],menu=catalog,confirm=()=>true,beforeSet=()=>{}}={}){
  const nodes=new Map(),requests=[],events={};
  function node(key){if(!nodes.has(key))nodes.set(key,{innerHTML:'',textContent:'',hidden:false,className:'',listeners:{},addEventListener(type,fn){this.listeners[type]=fn}});return nodes.get(key)}
  const form=node('#form');Object.assign(form,{customer:{value:'Cliente fictício'},phone:{value:'11999999999'},address:{value:'Rua de teste'},payment:{value:'PIX'},notes:{value:''}});
  const promoButton={dataset:{promoSelect:'0'}};
  const document={querySelector:node,querySelectorAll(key){return key==='[data-promo-select]'?[promoButton]:[]}};
  const fetch=async(path,options)=>{requests.push({path,options});if(path==='/api/menu')return response(200,menu);if(!answers.length)throw Error('Sem resposta simulada');let a=answers.shift();if(typeof a==='function')return a();if(a instanceof Error)throw a;return a};
  const localStorage=storageFor(map),originalSet=localStorage.setItem;localStorage.setItem=(k,v)=>{beforeSet(k,v);originalSet(k,v)};const window={addEventListener(type,fn){events[type]=fn}};
  const context=vm.createContext({document,window,localStorage,fetch,Intl,console,confirm,crypto:{randomUUID:()=>id}});
  vm.runInContext(script,context);
  return {nodes,node,form,requests,promoButton,context,events,map,answers,submit(){form.onsubmit({preventDefault(){}})},retry(key){node('#retryWrap').listeners.click({target:{closest:s=>s==='[data-pending-key]'?({dataset:{pendingKey:key}}):null}})},discard(key){node('#retryWrap').listeners.click({target:{closest:s=>s==='[data-discard-key]'?({dataset:{discardKey:key}}):null}})}};
}
const orders=b=>b.requests.filter(r=>r.path==='/api/menu/orders');
const key=id=>'zupi_menu_pending_demo:'+id;
function payload(id){return JSON.stringify({request_id:id,catalog_version:'v1',order:{customer:'Pessoa',items:[{size:'300 ml',qty:1}]}})}
async function run(){
  // Funcionalidades e promoções com montagem fixa continuam iguais.
  let b=browser({answers:[response(200,{id:7,total:1300})]});await tick();
  assert.match(b.node('#content').innerHTML,/Monte seu pedido/);assert.match(b.node('#content').innerHTML,/Promoção teste/);
  assert.match(b.node('#items').innerHTML,/Complementos grátis/);assert.match(b.node('#total').innerHTML,/R\$\s*17,00/);
  vm.runInContext("items[0].extras.push('Nutella');update()",b.context);assert.match(b.node('#total').innerHTML,/R\$\s*20,00/);
  b.promoButton.onclick();assert.match(b.node('#total').innerHTML,/R\$\s*13,00/);assert.match(b.node('#items').innerHTML,/Montagem fixa da promoção/);
  b.submit();assert.strictEqual(b.map.get(key('pedido-ficticio')),orders(b)[0].options.body,'Persistido antes do envio');await tick();
  let sent=JSON.parse(orders(b)[0].options.body);assert.deepStrictEqual(sent.order.items[0].extras,['Nutella']);assert.deepStrictEqual(sent.order.items[0].complements,['Banana']);assert.strictEqual(sent.order.items[0].promotion_id,0);assert.match(b.node('#result').innerHTML,/Pedido recebido/);assert.strictEqual(b.map.size,0);
  console.log('OK: montagem fixa, valores, persistência antes do envio e sucesso');

  // Falha de rede conserva exatamente o corpo original, mesmo após editar a tela.
  b=browser({answers:[new Error('rede'),response(200,{id:8,total:1700})]});await tick();b.submit();await tick();
  let raw=b.map.get(key('pedido-ficticio'));assert(raw);assert.match(b.node('#retryWrap').innerHTML,/pedido-ficticio/);
  vm.runInContext("items[0].qty=3",b.context);b.submit();assert.strictEqual(orders(b).length,1);assert.match(b.node('#notice').textContent,/Reenvie primeiro/);
  b.retry(key('pedido-ficticio'));await tick();assert.strictEqual(orders(b)[1].options.body,raw);assert.strictEqual(b.map.size,0);
  console.log('OK: rede, bloqueio de novo pedido e reenvio com bytes originais');

  // JSON ilegível e respostas incompletas não confirmam nada, independentemente do status.
  for(const bad of [{ok:true,status:200,json:async()=>{throw Error('JSON inválido')}},response(200,{}),{ok:false,status:409,json:async()=>{throw Error('JSON inválido')}}]){
    b=browser({answers:[bad]});await tick();b.submit();await tick();assert(b.map.has(key('pedido-ficticio')));assert.match(b.node('#notice').textContent,/preservada/);
  }
  console.log('OK: JSON inválido e confirmação incompleta preservam pendência');

  // Conflito de id pode apontar pedido anterior diferente: jamais tratar como rejeição definitiva.
  b=browser({answers:[response(409,{error:'Identificador já usado com outro pedido.'})]});await tick();b.submit();await tick();assert(b.map.has(key('pedido-ficticio')));
  b=browser({answers:[response(409,{code:'PRICE_CHANGED',error:'Preços mudaram'}),response(200,{id:8,total:1700})]});await tick();b.submit();await tick();let priceRaw=b.map.get(key('pedido-ficticio'));assert(priceRaw);assert.match(b.node('#notice').textContent,/preservada/);b.retry(key('pedido-ficticio'));await tick();assert.strictEqual(orders(b)[1].options.body,priceRaw);assert(!b.map.has(key('pedido-ficticio')));
  for(const status of [400,401,403,500]){b=browser({answers:[response(status,{error:'Falha'})]});await tick();b.submit();await tick();assert(b.map.has(key('pedido-ficticio')))}
  console.log('OK: conflito 409, PRICE_CHANGED e todos os erros preservados; reenvio idêntico');

  // Legado é lido diretamente, nunca migrado ou sobrescrito; dados corrompidos bloqueiam envio.
  let legacy='zupi_menu_pending_demo',map=new Map([[legacy,payload('antigo')],[key('outro'),payload('outro')]]);
  b=browser({map,answers:[response(200,{id:9,total:1700})]});await tick();assert.match(b.node('#retryWrap').innerHTML,/antigo/);assert.match(b.node('#retryWrap').innerHTML,/outro/);b.retry(legacy);await tick();assert(!map.has(legacy));assert(map.has(key('outro')));assert.match(b.node('#retryWrap').innerHTML,/outro/);
  map=new Map([[legacy,'{inválido']]);b=browser({map});await tick();assert.match(b.node('#retryWrap').innerHTML,/Dados inválidos/);b.submit();assert.strictEqual(map.get(legacy),'{inválido');assert.strictEqual(orders(b).length,0);
  let finishLegacy;map=new Map([[legacy,payload('antigo')]]);b=browser({map,answers:[()=>new Promise(resolve=>{finishLegacy=resolve})]});await tick();b.retry(legacy);map.set(legacy,payload('substituido'));finishLegacy(response(200,{id:13,total:1700}));await tick();assert.strictEqual(map.get(legacy),payload('substituido'));
  console.log('OK: legado acessível, dados ilegíveis e substituição durante envio preservados');

  // Descarte exige confirmação com alerta; age apenas sobre o registro selecionado.
  let question='';map=new Map([[legacy,payload('antigo')],[key('outro'),payload('outro')]]);
  b=browser({map,confirm:message=>{question=message;return false}});await tick();assert.match(b.node('#retryWrap').innerHTML,/Descartar pendência local/);b.discard(legacy);
  assert(map.has(legacy));assert(map.has(key('outro')));assert.match(question,/histórico/);assert.match(question,/pode já ter sido registrado/);assert.match(question,/apenas a tentativa local/);assert.match(question,/NÃO cancela/);
  b=browser({map,confirm:()=>true});await tick();b.discard(legacy);assert(!map.has(legacy));assert(map.has(key('outro')));assert.match(b.node('#notice').textContent,/não cancela/);assert.strictEqual(orders(b).length,0);
  // Evita descartar uma chave que outra aba alterou durante a confirmação.
  map=new Map([[legacy,payload('antes')]]);b=browser({map,confirm:()=>{map.set(legacy,payload('depois'));return true}});await tick();b.discard(legacy);assert.strictEqual(map.get(legacy),payload('depois'));assert.match(b.node('#notice').textContent,/mudou/);
  // O botão também permite descartar dados ilegíveis depois da confirmação.
  map=new Map([[legacy,'{quebrado']]);b=browser({map,confirm:()=>true});await tick();b.discard(legacy);assert(!map.has(legacy));
  let finishSend,confirmCount=0;map=new Map([[legacy,payload('em-envio')]]);b=browser({map,confirm:()=>{confirmCount++;return true},answers:[()=>new Promise(resolve=>{finishSend=resolve})]});await tick();b.retry(legacy);b.discard(legacy);assert(map.has(legacy));assert.strictEqual(confirmCount,0);assert.match(b.node('#notice').textContent,/Aguarde/);finishSend(response(500,{error:'Falha após gravação'}));await tick();assert(map.has(legacy));
  console.log('OK: descarte cancelado e confirmado, aviso, isolamento e concorrência');

  // Duas abas podem passar na verificação simultaneamente; nenhuma sobrescreve a outra.
  map=new Map();let a,other;let resolveA,resolveB;
  const answerA=()=>new Promise(resolve=>{resolveA=resolve}),answerB=()=>new Promise(resolve=>{resolveB=resolve});
  other=browser({map,id:'aba-b',answers:[answerB]});await tick();
  a=browser({map,id:'aba-a',answers:[answerA],beforeSet:()=>{other.submit()}});await tick();a.submit();
  assert(map.has(key('aba-a'))&&map.has(key('aba-b')));assert.strictEqual(orders(a).length,1);assert.strictEqual(orders(other).length,1);
  a.events.storage({key:key('aba-b')});assert.match(a.node('#retryWrap').innerHTML,/aba-a/);assert.match(a.node('#retryWrap').innerHTML,/aba-b/);
  resolveA(response(200,{id:10,total:1700}));await tick();assert(!map.has(key('aba-a')));assert(map.has(key('aba-b')));assert.match(a.node('#retryWrap').innerHTML,/aba-b/);
  resolveB(response(409,{error:'Conflito'}));await tick();assert(map.has(key('aba-b')));
  other.answers.push(response(200,{id:11,total:1700}));let saved=map.get(key('aba-b'));other.retry(key('aba-b'));await tick();assert.strictEqual(orders(other)[1].options.body,saved);assert.strictEqual(map.size,0);
  // Uma pendência que aparece durante o diálogo de confirmação impede nova criação.
  map=new Map();other=browser({map,id:'aba-b',answers:[new Error('rede')]});await tick();a=browser({map,id:'aba-a',confirm:()=>{other.submit();return true}});await tick();a.submit();await tick();assert.strictEqual(orders(a).length,0);assert(map.has(key('aba-b')));assert.match(a.node('#notice').textContent,/Reenvie primeiro/);
  console.log('OK: duas abas, chaves distintas, sucesso isolado, reenvio e nova checagem após confirmação');
  // Cardápio fechado ainda mostra pendências e isola dados do ambiente oposto.
  map=new Map([[key('fechado'),payload('fechado')],['zupi_menu_pending_real:real',payload('real')]]);
  b=browser({map,menu:{...catalog,open:false,sizes:[]},answers:[response(200,{id:12,total:1700})]});await tick();assert.match(b.node('#content').innerHTML,/Cardápio fechado/);assert.match(b.node('#retryWrap').innerHTML,/fechado/);assert.doesNotMatch(b.node('#retryWrap').innerHTML,/>real/);b.retry(key('fechado'));await tick();assert(map.has('zupi_menu_pending_real:real'));
  console.log('OK: reenvio com cardápio fechado e isolamento demo/real');
}
run().catch(e=>{console.error(e);process.exitCode=1});
