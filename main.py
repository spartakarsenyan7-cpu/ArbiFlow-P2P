import time
import threading
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
import json
from pathlib import Path
import os
import requests
import telebot
from telebot import types

D = Decimal
URL = 'https://api2.bybit.com/fiat/otc/item/online'
CURRENCIES = ['AMD', 'USD', 'RUB', 'EUR', 'GEL']
ALL = '🌐 Բոլորը'
BANKS = {'Ameriabank':'213', 'IDBank':'373', 'Arca':'182', 'Inecobank':'103', 'Bank Transfer':'14', 'Կանխիկ':'90'}
NAMES = {v:k for k,v in BANKS.items()}
HOME='🔙 Հետ'; SEARCH='🔍 Գների որոնում'; ARB='📊 Արբիտրաժ'
CALC='💰 Շահույթի հաշվարկ'; ALERT='🔔 Ծանուցումներ'; SETTINGS='⚙️ Կարգավորումներ'
REFRESH='🔄 Թարմացնել'; OTHER='✏️ Այլ գումար'; ON='🔔 Միացնել'; OFF='🔕 Անջատել'; STATUS='📋 Կարգավիճակ'
FEE='💸 Փոխել վճարները'; THRESHOLD='🎯 Շահույթի շեմ'; INTERVAL='⏱ Ստուգման հաճախականություն'
DEFAULT={'buy_fee':D('0'),'sell_fee':D('0'),'fixed':D('0'),'threshold':D('1'),'interval':300,'configured':False}
cache={}; cache_lock=threading.Lock()

def num(v):
    n=D(str(v));
    if not n.is_finite(): raise ValueError('nonfinite')
    return n

def readnum(t,lo,hi):
    if len(t)>25: raise ValueError()
    n=num(t.replace(' ','').replace(',','.'))
    if not lo<=n<=hi: raise ValueError()
    return n

def market(currency, side):
    key=(currency,side)
    with cache_lock:
        now=time.monotonic()
        if key in cache and now-cache[key][0]<45: return cache[key][1]
        rows=[]; seen=set()
        for page in range(1,4):
            r=requests.post(URL,json={'tokenId':'USDT','currencyId':currency,'side':side,'page':str(page),'size':'20'},timeout=20)
            r.raise_for_status(); data=r.json()
            if str(data.get('ret_code'))!='0': raise ValueError('Bybit response')
            batch=(data.get('result') or {}).get('items') or []
            for item in batch:
                try:
                    p,lo,hi,q=[num(item[k]) for k in ('price','minAmount','maxAmount','lastQuantity')]
                    if p<=0 or q<=0 or lo<0 or hi<lo: continue
                    ident=str(item.get('id') or '')
                    if ident and ident in seen: continue
                    if ident: seen.add(ident)
                    rows.append((p,lo,hi,q,str(item.get('nickName','-'))[:80],{str(x) for x in (item.get('payments') or [])}))
                except (KeyError,ValueError,ArithmeticError,TypeError): continue
            if len(batch)<20: break
        rows.sort(key=lambda x:x[0],reverse=side=='0')
        cache[key]=(time.monotonic(),rows)
        return rows

def filtered(rows,bank):
    return [r for r in rows if bank==ALL or BANKS[bank] in r[5]]

def fits(row,amount):
    return row[1]<=amount<=row[2] and row[3]*row[0]>=amount

def methods(row,currency):
    if currency=='AMD': return ', '.join(NAMES.get(c,'Կոդ '+c) for c in sorted(row[5])) or 'անհայտ'
    return ', '.join('Կոդ '+c for c in sorted(row[5])) or 'անհայտ'

def calculate(budget,buy,sell,fees):
    # Buy/sell percentage fees are fiat-denominated; fixed fee is in selected fiat.
    bf=fees['buy_fee']/100; sf=fees['sell_fee']/100; fixed=fees['fixed']
    if budget<=fixed or buy<=0 or sell<=0: return None
    q=((budget-fixed)/(buy*(1+bf))).quantize(D('0.000001'),rounding=ROUND_DOWN)
    if q<=0: return None
    cost=q*buy; proceeds=q*sell
    charges=cost*bf+proceeds*sf+fixed
    net=proceeds-cost-charges
    return (net,q,cost,proceeds,charges,net/budget*100)

def pairs(buys,sells,budget,fees,currency,bank):
    result=[]
    for b in filtered(buys,bank):
        for s in filtered(sells,bank):
            v=calculate(budget,b[0],s[0],fees)
            if not v: continue
            net,q,cost,proceeds,charges,pct=v
            if not fits(b,cost) or not fits(s,proceeds) or q>b[3] or q>s[3]: continue
            # For all-bank AMD comparison, show only methods mapped in our menu.
            if currency=='AMD' and bank==ALL and not (b[5]&NAMES.keys() and s[5]&NAMES.keys()): continue
            result.append((net,b,s,q,cost,proceeds,charges,pct))
    return sorted(result,key=lambda x:x[0],reverse=True)

def keyboard(options):
    k=types.ReplyKeyboardMarkup(resize_keyboard=True)
    for i in range(0,len(options),2): k.row(*options[i:i+2])
    if HOME not in options: k.row(HOME)
    return k

def fee_note(f,currency):
    return (f"Վճարներ՝ գնում {f['buy_fee']}%, վաճառք {f['sell_fee']}%, ֆիքսված {f['fixed']} {currency}։" + ('\n⚠️ Վճարները դեռ չես հաստատել. օգտագործվում է 0։' if not f['configured'] else ''))

def pair_text(x,currency,bank):
    net,b,s,q,cost,proceeds,charges,pct=x
    bm=bank if bank!=ALL else methods(b,currency)
    sm=bank if bank!=ALL else methods(s,currency)
    return (f'🟢 Գնում՝ {b[4]} • {b[0]}\n🏦 {bm}\n🔴 Վաճառք՝ {s[4]} • {s[0]}\n🏦 {sm}\nUSDT՝ {q:.6f}\nԳնման արժեք՝ {cost:,.2f}\nՎաճառքի արժեք՝ {proceeds:,.2f}\nՎճարներ՝ {charges:,.2f}\nԱրդյունք՝ {net:+,.2f} {currency} ({pct:+.2f}%)')

def run_bot():
    token=os.getenv('BOT_TOKEN','').strip()
    if not token: raise SystemExit('Set BOT_TOKEN in Railway Variables')
    bot=telebot.TeleBot(token,threaded=False)
    states={}; settings={}; subscriptions={}; lock=threading.RLock(); stop=threading.Event()
    owner=os.getenv('BOT_OWNER_CHAT_ID','').strip()
    volume=os.getenv('RAILWAY_VOLUME_MOUNT_PATH')
    state_path=Path(volume)/'arbiflow.json' if volume else None
    def restore_fees(f):
        return {**DEFAULT, **{k: D(str(f[k])) for k in ('buy_fee','sell_fee','fixed','threshold')}, 'interval':int(f['interval']), 'configured':bool(f['configured'])}
    if state_path and state_path.exists():
        saved=json.loads(state_path.read_text())
        for row in saved.get('settings',[]):
            settings[(int(row['chat']),row['currency'])]=restore_fees(row['fees'])
        for row in saved.get('subscriptions',[]):
            chat=int(row['chat'])
            if owner and str(chat)==owner:
                subscriptions[chat]={'id':time.monotonic_ns(),'currency':row['currency'],'amount':D(row['amount']),'bank':row['bank'],'fees':restore_fees(row['fees']),'next':time.monotonic(),'matched':False,'last':0}
    def persist():
        if not state_path: return
        with lock:
            data={'settings':[{'chat':chat,'currency':c,'fees':f} for (chat,c),f in settings.items()], 'subscriptions':[{'chat':chat,'currency':v['currency'],'amount':str(v['amount']),'bank':v['bank'],'fees':v['fees']} for chat,v in subscriptions.items()]}
            state_path.parent.mkdir(parents=True,exist_ok=True)
            temp=state_path.with_suffix('.tmp')
            temp.write_text(json.dumps(data,default=str,ensure_ascii=False))
            temp.replace(state_path)
    if not state_path: print('No Railway volume: settings are session-only',flush=True)
    def fees(chat,currency):
        return settings.setdefault((chat,currency),DEFAULT.copy())
    def send(chat,text,opts=None):
        bot.send_message(chat,text,reply_markup=keyboard(opts) if opts is not None else None)
    def home(chat):
        states[chat]={}; send(chat,'🚀 ArbiFlow P2P V6.0\nԸնտրիր բաժինը',[SEARCH,ARB,CALC,ALERT,SETTINGS])
    def start_flow(chat,mode):
        states[chat]={'mode':mode,'step':'currency'}; send(chat,'💱 Ընտրիր արժույթը',CURRENCIES)
    def amount_menu(chat,s):
        s['step']='amount'; vals=['10000','50000','100000','200000','500000','1000000'] if s['currency']=='AMD' else ['100','200','500','1000','2000','5000']
        send(chat,'💰 Ընտրիր գումարը ('+s['currency']+')',vals+[OTHER])
    def results(chat,s):
        c=s['currency']; a=s['amount']; bank=s['bank']; f=fees(chat,c).copy()
        send(chat,'⏳ Ստուգում եմ Bybit-ի առաջարկները...')
        try:
            b=market(c,'1'); sell=market(c,'0')
            head=f'📊 BYBIT P2P • {datetime.now(timezone.utc):%H:%M} UTC\nUSDT/{c} • {bank}\nԳումար՝ {a:,.2f} {c}\nՄինչև 60 առաջարկ յուրաքանչյուր կողմից։'
            if c=='AMD': head+='\n⚠️ Բանկերի կոդերը փորձնական են։'
            if s['mode']==SEARCH:
                for title,rows in [('🟢 ԳՆՈՒՄ',b),('🔴 ՎԱՃԱՌՔ',sell)]:
                    eligible=[r for r in filtered(rows,bank) if fits(r,a)][:5]
                    lines=[head,title]
                    for p,lo,hi,q,n,codes in eligible:
                        lines.append(f'{n}\nԳին՝ {p} {c}\nUSDT՝ {a/p:.4f}\nՍահմանաչափ՝ {lo} – {hi}\nՎճարում՝ {methods((p,lo,hi,q,n,codes),c)}')
                    if not eligible: lines.append('Ստուգված էջերում առաջարկ չկա։')
                    send(chat,'\n\n'.join(lines),[REFRESH,SEARCH,ARB])
            else:
                x=pairs(b,sell,a,f,c,bank)
                lines=[head,fee_note(f,c)]
                if not x: lines.append('Համապատասխան զույգ չի գտնվել։')
                else:
                    lines.append('🟢 Տեսական դրական տարբերություն' if x[0][0]>0 else '🔴 Դրական տարբերություն չի գտնվել։')
                    lines.extend(pair_text(row,c,bank) for row in x[:3])
                lines.append('⚠️ Գները և գործարքի հասանելիությունը կարող են փոխվել։ Ստուգիր Bybit-ում։')
                send(chat,'\n\n'.join(lines),[REFRESH,SEARCH,ARB,SETTINGS])
        except Exception as e:
            print('Market:',type(e).__name__); send(chat,'⚠️ Տվյալների ստացման սխալ։',[REFRESH,SEARCH,ARB])
    def config_menu(chat,c):
        s=states[chat]; s['step']='config'; f=fees(chat,c)
        send(chat,fee_note(f,c)+f"\nԾանուցման շեմ՝ {f['threshold']}%\nՀաճախականություն՝ {f['interval']//60} րոպե",[FEE,THRESHOLD,INTERVAL])
    def monitor():
        while not stop.wait(5):
            with lock:
                due=[(k,v.copy()) for k,v in subscriptions.items() if time.monotonic()>=v['next']]
                for k,v in due: subscriptions[k]['next']=time.monotonic()+v['fees']['interval']
            for chat,v in due:
                try:
                    c=v['currency']; a=v['amount']; f=v['fees']; bank=v['bank']
                    x=pairs(market(c,'1'),market(c,'0'),a,f,c,bank)
                    match=bool(x and x[0][0]>0 and x[0][-1]>=f['threshold'])
                    with lock:
                        cur=subscriptions.get(chat)
                        if not cur or cur['id']!=v['id']: continue
                        notify=match and (not cur['matched'] or time.monotonic()-cur['last']>=1800)
                        cur['matched']=match
                        if notify: cur['last']=time.monotonic()
                    if notify:
                        send(chat,f'🔔 Տեսական հնարավորություն • USDT/{c}\nԲյուջե՝ {a}\n'+pair_text(x[0],c,bank)+'\n'+fee_note(f,c)+'\n⚠️ Ստուգիր Bybit-ում։ Բանկերի կոդերը փորձնական են։')
                except Exception as e: print('Monitor:',type(e).__name__)
    @bot.message_handler(content_types=['text'])
    def handle(m):
        chat=m.chat.id
        if m.chat.type!='private': return
        if m.text.strip()=='/id':
            bot.send_message(chat, str(chat)); return
        if not owner or str(chat)!=owner: return
        t=m.text.strip(); s=states.setdefault(chat,{})
        if t in ('/start',HOME): home(chat); return
        if t in (SEARCH,ARB,CALC,SETTINGS): start_flow(chat,t); return
        if t==ALERT:
            states[chat]={'step':'alert_menu'}; send(chat,'🔔 Ծանուցումներ (սերվերի աշխատանքի ընթացքում)',[ON,OFF,STATUS]); return
        if t==ON and s.get('step')=='alert_menu': start_flow(chat,ALERT); return
        if t==OFF:
            with lock:
                subscriptions.pop(chat,None); persist()
            send(chat,'🔕 Ծանուցումն անջատված է։',[ALERT]); return
        if t==STATUS:
            with lock: v=subscriptions.get(chat)
            send(chat, f"Միացված է՝ {v['currency']} • {v['amount']} • {v['bank']}\nՇեմ՝ {v['fees']['threshold']}%" if v else 'Ծանուցումն անջատված է։',[ALERT]); return
        if t==REFRESH and s.get('mode') in (SEARCH,ARB) and 'amount' in s: results(chat,s); return
        step=s.get('step')
        if step=='currency' and t in CURRENCIES:
            s['currency']=t
            if s['mode']==SETTINGS: config_menu(chat,t); return
            if s['mode']!=CALC and t=='AMD': s['step']='bank'; send(chat,'🏦 Ընտրիր բանկը կամ բոլորը',[ALL]+list(BANKS)); return
            s['bank']=ALL; amount_menu(chat,s); return
        if step=='bank' and t in [ALL]+list(BANKS): s['bank']=t; amount_menu(chat,s); return
        if step=='config':
            if t==FEE: s['step']='buy_fee'; send(chat,'Գնման վճարը տոկոսով (օրինակ 0.2)'); return
            if t==THRESHOLD: s['step']='threshold'; send(chat,'Նվազագույն շահույթի տոկոսը (օրինակ 1)'); return
            if t==INTERVAL: s['step']='interval'; send(chat,'Ընտրիր րոպեները',['5','10','15','30']); return
        if step in ('buy_fee','sell_fee','fixed','threshold','interval','amount','buy_price','sell_price'):
            if step=='amount' and t==OTHER: send(chat,'Գրիր գումարը թվերով։'); return
            try:
                hi=D('99') if step in ('buy_fee','sell_fee','threshold') else D('1000000000000')
                lo=D('0') if step in ('buy_fee','sell_fee','fixed') else D('0.000001')
                n=readnum(t,lo,hi)
                if step=='interval' and n not in (5,10,15,30): raise ValueError()
            except (ValueError,ArithmeticError): send(chat,'Գրիր ճիշտ թիվ (առանց հազարների բաժանիչի)։'); return
            c=s['currency']; f=fees(chat,c)
            if step=='buy_fee': s['new_buy_fee']=n; s['step']='sell_fee'; send(chat,'Վաճառքի վճարը տոկոսով'); return
            if step=='sell_fee': s['new_sell_fee']=n; s['step']='fixed'; send(chat,'Ընդհանուր ֆիքսված վճարը '+c+'-ով'); return
            if step=='fixed': f.update(buy_fee=s['new_buy_fee'],sell_fee=s['new_sell_fee'],fixed=n,configured=True); persist(); config_menu(chat,c); return
            if step=='threshold': f['threshold']=n; persist(); config_menu(chat,c); return
            if step=='interval': f['interval']=int(n)*60; persist(); config_menu(chat,c); return
            if step=='amount':
                s['amount']=n
                if s['mode']==CALC: s['step']='buy_price'; send(chat,'Գրիր 1 USDT-ի գնման գինը'); return
                if s['mode']==ALERT:
                    if not f['configured']:
                        send(chat,'Նախ Կարգավորումներում հաստատիր վճարները, նույնիսկ եթե 0 են։',[SETTINGS,ALERT]); return
                    with lock:
                        if chat not in subscriptions and len(subscriptions)>=5: send(chat,'Ակտիվ ծանուցումների սահմանաչափը լրացել է։'); return
                        subscriptions[chat]={'id':time.monotonic_ns(),'currency':c,'amount':n,'bank':s['bank'],'fees':f.copy(),'next':time.monotonic(),'matched':False,'last':0}
                        persist()
                    send(chat,'✅ Ծանուցումը միացված է։ Վճարները և շեմը ամրագրվել են ծանուցման համար։ Կարգավորումները փոխելուց հետո նորից միացրու։',[ALERT,OFF]); return
                results(chat,s); return
            if step=='buy_price': s['buy_price']=n; s['step']='sell_price'; send(chat,'Գրիր 1 USDT-ի վաճառքի գինը'); return
            if step=='sell_price':
                v=calculate(s['amount'],s['buy_price'],n,f)
                if not v: send(chat,'Գումարը չի բավարարում հաշվարկի համար։',[CALC]); return
                net,q,cost,proceeds,charges,pct=v
                send(chat,f'💰 Հաշվիչ\nUSDT՝ {q:.6f}\nԳնման արժեք՝ {cost:,.2f}\nՎաճառքի արժեք՝ {proceeds:,.2f}\nՎճարներ՝ {charges:,.2f}\nՏեսական արդյունք՝ {net:+,.2f} {c} ({pct:+.2f}%)\n'+fee_note(f,c),[CALC,SETTINGS]); return
        send(chat,'Ընտրիր մենյուի կոճակը։')
    bot.get_me()
    worker=threading.Thread(target=monitor,daemon=True); worker.start()
    print('🚀 ArbiFlow P2P V6.0 ONLINE',flush=True)
    try: bot.infinity_polling(skip_pending=True,timeout=20,long_polling_timeout=20)
    finally: stop.set(); worker.join(timeout=2)

if __name__=='__main__': run_bot()
