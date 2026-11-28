/* Local React UMD bundles are pinned in vendor. */
'use strict';
const h = React.createElement;
const {useState, useEffect} = React;
const day = '2026-11-27';
const number = new Intl.NumberFormat('en-IN');
const clock = new Intl.DateTimeFormat('en-IN', {timeZone:'Asia/Kolkata', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false});
const fmtPrice = p => '₹' + number.format(Math.floor(p / 100)) + '.' + String(p % 100).padStart(2, '0');
const title = s => s.charAt(0) + s.slice(1).toLowerCase();
const id = () => crypto.randomUUID();
async function api(path, data, signal) {
  const options = data ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data),signal} : {signal};
  const response = await fetch('/api/v1/'+path, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || 'Source unavailable');
  return value;
}
function field(name, label, options, initial) {
  return h('label',{key:name},label,options
    ? h('select',{name,defaultValue:initial},options.map(v => h('option',{key:v},v)))
    : h('input',{name,defaultValue:initial,type:'number',min:name==='cumulative'?0:1,step:1,required:true}));
}
function Ticket({kind, order, send, close}) {
  const [error, setError] = useState(''), [busy,setBusy] = useState(false);
  async function submit(e) {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true); setError('');
    try {
      if (kind==='evidence') {
        const req = {version:1,event_id:id(),order_id:order.order_id,source:'fixture_gateway',
          sequence:order.broker_sequence+1,status:f.status,cumulative_qty:Number(f.cumulative),
          observed_at:day+'T04:30:00Z'};
        if(order.pending) {
          req.request_id=order.pending.request_id;
          if(order.pending.action==='amend') req.amend_applied=f.applied==='Yes';
        }
        await send('evidence',req);
      } else {
        const cmd = {version:1,request_id:id(),order_id:order?.order_id || 'ORD-'+id().slice(0,8),
          expected_version:order?.version || 0,action:kind};
        if(kind==='place') cmd.order={broker:f.broker,instrument:f.instrument,side:f.side,product:'DELIVERY',quantity:Number(f.quantity),price_paise:Number(f.price)};
        if(kind==='amend') cmd.amend={quantity:Number(f.quantity),price_paise:Number(f.price)};
        await send('commands',cmd);
      }
      close();
    } catch(err) {setError(err.message);} finally {setBusy(false);}
  }
  const controls = kind==='evidence' ? [
    field('status','Broker status',['OPEN','PARTIAL','COMPLETE','CANCELED','REJECTED']),
    field('cumulative','Executed units',null,order.confirmed_qty),
    order.pending?.action==='amend' && field('applied','Amendment confirmed',['No','Yes'])
  ] : [
    kind==='place' && field('broker','Paper broker',['upstox','zerodha']),
    kind==='place' && field('instrument','Instrument',['NSE:CASH:FIXCO','BSE:CASH:FIXCO']),
    kind==='place' && field('side','Side',['BUY','SELL']),
    field('quantity','Order units',null,order?.quantity || 20),
    field('price','Limit in paise',null,order?.price_paise || 12500)
  ];
  return h('form',{className:'form',onSubmit:submit},...controls,
    h('button',{className:'primary',disabled:busy},kind==='evidence'?'Record fixture evidence':kind==='amend'?'Request amendment':'Place paper order'),
    h('button',{type:'button',onClick:close},'Close'),error && h('span',{role:'alert',className:'fail'},error));
}
function App(){
  const [orders,setOrders]=useState([]),[work,setWork]=useState([]),[selected,select]=useState(''),
    [tab,setTab]=useState('orders'),[filter,setFilter]=useState('All states'),[ticket,setTicket]=useState(null),
    [history,setHistory]=useState([]),[error,setError]=useState(''),[refresh,setRefresh]=useState(0),[ready,setReady]=useState(false);
  const reload=()=>setRefresh(n=>n+1);
  useEffect(()=>{
    const controller=new AbortController();
    let timer;
    async function poll(){
      try {
        const [rows,outbox]=await Promise.all(['orders','outbox'].map(path=>api(path,null,controller.signal)));
        if(controller.signal.aborted)return;
        setOrders(rows);setWork(outbox);setReady(true);setError('');
      }catch(err){if(!controller.signal.aborted)setError(err.message);}
      if(!controller.signal.aborted)timer=setTimeout(poll,2000);
    }
    poll();return()=>{controller.abort();clearTimeout(timer);};
  },[refresh]);
  const needsReview=o=>Boolean(o.reconciliation_reason || work.some(w=>w.order_id===o.order_id && w.state!=='queued'));
  const review=orders.filter(needsReview);
  const visible=(tab==='review'?review:orders).filter(o=>filter==='All states'||o.status===filter);
  const current=visible.find(o=>o.order_id===selected)||visible[0];
  useEffect(()=>{
    const c=new AbortController();setHistory([]);
    if(current)api('orders/'+encodeURIComponent(current.order_id)+'/events',null,c.signal)
      .then(v=>{if(!c.signal.aborted)setHistory(v);}).catch(err=>{if(!c.signal.aborted)setError(err.message);});
    return()=>c.abort();
  },[current?.order_id,current?.version]);
  const send=async(path,payload)=>{const result=await api(path,payload);select(result.order_id);reload();};
  function switchTab(t){setTab(t);setFilter('All states');setTicket(null);}
  const ticketOrder=ticket?.order;
  const columns=['Order / broker','Status','Side','Executed / units','Limit'];
  const active=orders.filter(o=>['PENDING','OPEN','PARTIAL'].includes(o.status));
  const stats=[['Orders',orders.length],['Working orders',active.length],['Confirmed units',orders.reduce((a,o)=>a+o.confirmed_qty,0)],['To reconcile',review.length]];
  const cell=(label,value)=>h('div',{key:label},h('dt',null,label),h('dd',null,value));
  const pill=s=>h('span',{className:'pill '+s},title(s));
  return h(React.Fragment,null,
    h('header',null,h('span',{className:'mark','aria-hidden':true},'OM'),h('strong',null,'Brokerage OMS'),h('span',{className:'mode'},h('span',{className:'dot'},'●'),'Fixture mode')),
    h('main',null,h('div',{className:'heading'},h('div',null,h('h1',null,'Order desk'),h('p',{className:'sub'},'27 November 2026 · NSE and BSE cash equities')),
      h('button',{className:'primary',onClick:()=>setTicket({kind:'place'})},'New paper order')),
    error && h('p',{role:'alert',className:'fail'},error),
    h('section',{className:'stats','aria-label':'Order summary'},stats.map(([k,v])=>h('div',{className:'stat',key:k},h('small',null,k),h('b',null,ready?number.format(v):'…')))),
    h('nav',{className:'tabs','aria-label':'Order views'},[['orders','Order blotter'],['review','Reconciliation ('+review.length+')']].map(([k,v])=>h('button',{key:k,className:tab===k?'active':'',onClick:()=>switchTab(k)},v))),
    ticket && h(Ticket,{key:ticket.kind+(ticketOrder?.order_id||''),kind:ticket.kind,order:ticketOrder,send,close:()=>setTicket(null)}),
    h('div',{className:'grid'},h('section',{className:'panel'},h('div',{className:'panelhead'},h('h2',null,tab==='review'?'Reconciliation queue':'Paper orders'),
    h('select',{'aria-label':'Filter by status',value:filter,onChange:e=>setFilter(e.target.value)},['All states','PENDING','OPEN','PARTIAL','COMPLETE','CANCELED','REJECTED','UNKNOWN'].map(v=>h('option',{key:v},v)))),
    visible.length?h('div',{className:'scroll'},h('table',null,h('thead',null,h('tr',null,columns.map(v=>h('th',{key:v,scope:'col'},v)))),h('tbody',null,visible.map(o=>
      h('tr',{key:o.order_id,className:current?.order_id===o.order_id?'selected':''},h('td',null,h('button',{onClick:()=>{select(o.order_id);setTicket(null);}},o.order_id),h('small',null,o.broker)),
      h('td',null,pill(o.status)),h('td',null,o.side),h('td',null,(o.cumulative_qty??'—')+' / '+o.quantity),h('td',null,fmtPrice(o.price_paise))))))):
      h('p',{className:'empty'},!ready?'Loading orders…':tab==='review'?'No orders awaiting reconciliation.':'No orders match this view.')),
    h('aside',{className:'panel'},h('div',{className:'panelhead'},h('h2',null,current?.order_id||'Order detail'),current && pill(current.status)),
      current?h('div',{className:'pad'},needsReview(current)&&h('div',{className:'notice'},(current.reconciliation_reason||'Awaiting dispatch evidence').replaceAll('_',' ')),
        h('dl',{className:'details'},cell('Instrument',current.instrument),cell('Broker product',current.broker_product),
        cell('Confirmed units',current.confirmed_qty),cell('Order version',current.version)),
        h('div',{className:'actions'},!current.pending&&!needsReview(current)&&active.includes(current)&&h(React.Fragment,null,
          h('button',{onClick:()=>setTicket({kind:'amend',order:current})},'Amend'),
          h('button',{onClick:async()=>{try{await send('commands',{version:1,request_id:id(),order_id:current.order_id,action:'cancel',expected_version:current.version});}catch(err){setError(err.message);}}},'Request cancel')),
          (needsReview(current)||active.includes(current))&&h('button',{onClick:()=>setTicket({kind:'evidence',order:current})},'Record evidence')),
        h('h3',null,'Event journal'),h('ol',{className:'events'},history.map(e=>h('li',{key:e.sequence},h('span',null,e.sequence+' · '+(e.issue||e.command?.action||title(e.broker_event?.status||'acknowledged'))),h('time',null,clock.format(new Date(e.ingested_at))+' IST'))))):
        h('p',{className:'empty'},'Select an order to inspect its history.')))));
}
ReactDOM.createRoot(document.getElementById('root')).render(h(App));
