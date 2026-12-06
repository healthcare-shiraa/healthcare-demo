const { chromium } = require('playwright'); const fs=require('fs');
const S='/tmp/claude-0/s/019944590224/scratchpad';
const PW=fs.readFileSync(S+'/video/pgdemo/PASSWORD.txt','utf8').trim(); const URL='http://127.0.0.1:8601/';
const SIZES=[[390,844,'phone'],[768,1024,'tablet'],[1024,768,'laptop'],[1440,900,'desktop']];
const USERS=['reg.lu','dr.lu','ph.lu','rn.lu'];
const measure=()=>{ const W=innerWidth; const se=document.scrollingElement;
  const main=document.querySelector('[data-testid="stMain"]')||document.body;
  const vis=e=>{const r=e.getBoundingClientRect(); const cs=getComputedStyle(e); return r.width>0&&r.height>0&&cs.visibility!=='hidden'&&cs.display!=='none';};
  const inScroller=e=>{for(let p=e.parentElement;p&&p!==main;p=p.parentElement){const o=getComputedStyle(p).overflowX; if((o==='auto'||o==='scroll')&&p.scrollWidth>p.clientWidth) return true;} return false;};
  const off=[]; for(const e of main.querySelectorAll('*')){ if(!vis(e)||e.children.length>0&&!e.innerText) continue; const r=e.getBoundingClientRect();
    if((r.right>W+1||r.left<-1)&&!inScroller(e)&&!e.closest('[data-testid="stSidebar"]')) off.push((e.getAttribute('data-testid')||e.tagName)+':'+Math.round(r.left)+'..'+Math.round(r.right)); }
  const clipped=[]; for(const b of main.querySelectorAll('button,[data-testid="stMarkdownContainer"] p,label')){ if(!vis(b)) continue; const cs=getComputedStyle(b);
    if(b.scrollWidth>b.clientWidth+2&&(cs.overflow==='hidden'||cs.overflowX==='hidden'||cs.textOverflow==='ellipsis')) clipped.push(b.tagName+':'+(b.innerText||'').slice(0,30)); }
  const small=[]; if(W<=768) for(const b of main.querySelectorAll('button,input:not([type=radio]):not([type=checkbox]),[role="combobox"],label:has(input[type=radio]),label:has(input[type=checkbox])')){ if(!vis(b)) continue; const r=b.getBoundingClientRect(); if(r.height<32&&r.width>0) small.push(b.tagName+':'+Math.round(r.width)+'x'+Math.round(r.height)+':'+(b.innerText||b.getAttribute('aria-label')||'').slice(0,20)); }
  const ov=[]; const btns=[...main.querySelectorAll('button')].filter(vis).map(b=>b.getBoundingClientRect());
  for(let i=0;i<btns.length;i++)for(let j=i+1;j<btns.length;j++){const a=btns[i],c=btns[j]; const x=Math.min(a.right,c.right)-Math.max(a.left,c.left), y=Math.min(a.bottom,c.bottom)-Math.max(a.top,c.top); if(x>2&&y>2) ov.push(i+'/'+j);}
  return {hscroll: se.scrollWidth>W+1, scrollWidth: se.scrollWidth, offscreen: off.slice(0,5), offCount: off.length, clipped: clipped.slice(0,5), small: small.slice(0,6), smallCount: small.length, overlapButtons: ov.length,
    exception: !!document.querySelector('[data-testid="stException"]')}; };
(async()=>{ const b=await chromium.launch(); const out=[];
 for(const [w,h,n] of SIZES){
  { const ctx=await b.newContext({viewport:{width:w,height:h}}); const p=await ctx.newPage(); await p.goto(URL,{waitUntil:'networkidle'}); await p.waitForTimeout(2500);
    out.push({role:'login',page:'تسجيل الدخول',size:n,w,...(await p.evaluate(measure))}); await p.screenshot({path:S+`/resp/shots2/login-${n}.png`}); await ctx.close(); }
  for(const u of USERS){ const ctx=await b.newContext({viewport:{width:w,height:h}}); const p=await ctx.newPage();
   await p.goto(URL,{waitUntil:'networkidle'}); await p.waitForTimeout(2500);
   const i=p.locator('input'); await i.nth(0).fill(u); await i.nth(1).fill(PW); await p.getByRole('button',{name:'دخول'}).click(); await p.waitForTimeout(4000);
   const nav=()=>p.locator('[role="radiogroup"]').first().locator('label');
   const labels=(await nav().allInnerTexts()).map(x=>x.trim());
   for(const [k,lab] of labels.entries()){ await nav().filter({hasText:lab}).first().click(); await p.waitForTimeout(3500);
     const m=await p.evaluate(measure); out.push({role:u,page:lab,size:n,w,...m});
     if(w<=768) await p.screenshot({path:S+`/resp/shots2/${u}-${k}-${n}.png`});
   }
   await ctx.close(); } }
 await b.close(); fs.writeFileSync(S+'/resp/results.json',JSON.stringify(out,null,1));
 const bad=out.filter(r=>r.hscroll||r.offCount||r.clipped.length||r.overlapButtons||r.exception);
 console.log('checks',out.length,'issues',bad.length); for(const r of bad) console.log(JSON.stringify(r));
 const sm=out.filter(r=>r.smallCount); console.log('small-target rows',sm.length); for(const r of sm.slice(0,12)) console.log(r.role,r.page,r.size,r.small.join(' | '));
})();
