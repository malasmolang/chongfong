#!/usr/bin/env python3
"""Read-only IOS XE migration snapshots and mapped operational comparisons."""
import argparse
import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

COMMANDS = {
    'interfaces': 'show interfaces', 'vlans': 'show vlan',
    'ip_interfaces': 'show ip interface brief', 'trunks': 'show interfaces trunk',
    'etherchannel': 'show etherchannel summary', 'stp': 'show spanning-tree',
    'mac': 'show mac address-table', 'cdp': 'show cdp neighbors detail',
    'lldp': 'show lldp neighbors detail', 'routes': 'show ip route',
    'ospf': 'show ip ospf neighbor', 'version': 'show version',
}
REQUIRED = {'interfaces', 'vlans', 'ip_interfaces'}

def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + '\n')

def capture(args):
    from genie.testbed import load
    device = load(args.testbed).devices[args.device]
    out = Path(args.root) / args.site / args.phase
    out.mkdir(parents=True, exist_ok=False)
    result = {'device': args.device, 'phase': args.phase, 'site': args.site,
              'timestamp': datetime.now(timezone.utc).isoformat(), 'checks': {}}
    try:
        device.connect(log_stdout=False, init_config_commands=[], init_exec_commands=[])
        for key, command in COMMANDS.items():
            print(f'{args.phase}: {command}', flush=True)
            item = {'command': command}
            result['checks'][key] = item
            try:
                raw = device.execute(command, timeout=90)
                (out / (key + '.txt')).write_text(raw)
                if re.search(r'^\s*%\s*(Invalid input|Incomplete command|Ambiguous command|Authorization failed)', raw, re.M | re.I):
                    raise RuntimeError('CLI rejected command')
                item.update(status='ok', data=device.parse(command, output=raw))
                if not item['data']:
                    item['status'] = 'empty'
            except Exception as exc:
                item.update(status='error', error=f'{type(exc).__name__}: {exc}')
    except Exception as exc:
        result['connection_error'] = str(exc)
    finally:
        try:
            device.disconnect()
        except Exception:
            pass
        write_json(out / 'snapshot.json', result)
    return 2 if any(result['checks'].get(k, {}).get('status') != 'ok' for k in REQUIRED) else 0

PREFIXES = {'gi':'gigabitethernet','te':'tengigabitethernet','tw':'twogigabitethernet',
            'fi':'fivegigabitethernet','fo':'fortygigabitethernet','hu':'hundredgige',
            'po':'port-channel','vl':'vlan','lo':'loopback','fa':'fastethernet'}

def canon(name):
    name = str(name).strip().lower()
    m = re.fullmatch(r'([a-z-]+)(\d.*)', name)
    return PREFIXES.get(m[1], m[1]) + m[2] if m else name

def mapping(path):
    if not path:
        return {}
    result = {}
    with open(path, newline='', encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            a, b = canon(row['old_interface']), canon(row['new_interface'])
            if not a or not b or a in result or b in result.values():
                raise ValueError('Mapping must be nonempty and one-to-one')
            result[a] = b
    return result

def data_for(snap, key):
    item = snap['checks'].get(key, {})
    return item.get('data') if item.get('status') == 'ok' else None

def interfaces(data):
    return {canon(k): v for k, v in data.items() if isinstance(v, dict)}

def compare(args):
    base = Path(args.root) / args.site
    pre, post = [json.loads((base / phase / 'snapshot.json').read_text()) for phase in ('pre','post')]
    mp = mapping(args.mapping)
    rows = []
    def add(check, subject, before, after, status):
        rows.append(dict(check=check, subject=subject, before=before, after=after, status=status))
    for key in COMMANDS:
        a, b = data_for(pre,key), data_for(post,key)
        if a is None or b is None:
            add(key,'collection',pre['checks'].get(key,{}).get('status','missing'),post['checks'].get(key,{}).get('status','missing'),'UNKNOWN' if key in REQUIRED else 'REVIEW')
            continue
        if key in ('interfaces','ip_interfaces'):
            if key == 'ip_interfaces':
                a, b = a.get('interface'), b.get('interface')
                if not isinstance(a,dict) or not isinstance(b,dict):
                    add(key,'parser schema',None,None,'UNKNOWN'); continue
            a,b = interfaces(a),interfaces(b)
            if not a or not b:
                add(key,'parser schema',None,None,'UNKNOWN'); continue
            fields = ('oper_status','line_protocol','enabled','description') if key == 'interfaces' else ('ip_address','status','protocol')
            targets = {mp.get(i,i) for i in a}
            if len(targets) != len(a):
                add(key,'mapping collision',None,None,'UNKNOWN'); continue
            for i, old in sorted(a.items()):
                target = mp.get(i,i)
                if target not in b:
                    add(key,f'{i} -> {target}','present','missing','FAIL' if key=='ip_interfaces' or str(old.get('oper_status','')).lower()=='up' or i in mp else 'REVIEW'); continue
                new = b[target]
                for field in fields:
                    if field not in old and field not in new:
                        if field in ('oper_status','ip_address','status','protocol'):
                            add(key,f'{i} -> {target}: {field}',None,None,'UNKNOWN')
                        continue
                    x,y = old.get(field),new.get(field)
                    status = 'PASS' if x==y else 'FAIL'
                    if x is None or y is None: status='UNKNOWN'
                    elif field=='description': status='PASS' if x==y else 'REVIEW'
                    elif field in ('oper_status','line_protocol','status','protocol') and str(x).lower()!='up' and str(y).lower()=='up': status='REVIEW'
                    add(key,f'{i} -> {target}: {field}',x,y,status)
            for i in sorted(set(b)-targets): add(key,i,'absent','present','REVIEW')
        elif key=='vlans':
            a,b=a.get('vlans'),b.get('vlans')
            if not isinstance(a,dict) or not isinstance(b,dict) or not a or not b:
                add(key,'parser schema',None,None,'UNKNOWN'); continue
            for vlan in sorted(set(a)|set(b)):
                if vlan not in a or vlan not in b:
                    add(key,vlan,'present' if vlan in a else 'absent','present' if vlan in b else 'absent','FAIL' if vlan in a else 'REVIEW'); continue
                for field in ('name','state','status','interfaces'):
                    if field not in a[vlan] and field not in b[vlan]: continue
                    x,y=a[vlan].get(field),b[vlan].get(field)
                    if field=='interfaces' and isinstance(x,list) and isinstance(y,list):
                        x=sorted(mp.get(canon(i),canon(i)) for i in x); y=sorted(canon(i) for i in y)
                    add(key,f'{vlan}: {field}',x,y,'PASS' if x==y else 'FAIL')
        else:
            # Keep complete structured differences for human review; do not treat
            # dynamic timers, MAC aging or platform changes as automatic failures.
            changes=[]
            def walk(x,y,path=''):
                if isinstance(x,dict) and isinstance(y,dict):
                    for k in sorted(set(x)|set(y)):
                        p=f'{path}/{k}'
                        if k not in x: changes.append((p,None,y[k]))
                        elif k not in y: changes.append((p,x[k],None))
                        else: walk(x[k],y[k],p)
                elif x!=y: changes.append((path,x,y))
            walk(a,b)
            if not changes: add(key,'structured output','same','same','PASS')
            for path,x,y in changes: add(key,path,x,y,'REVIEW')
    write_json(base/'comparison.json',rows)
    with (base/'comparison.csv').open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=['check','subject','before','after','status']); w.writeheader()
        for row in rows:
            w.writerow({k:json.dumps(v,default=str) if isinstance(v,(dict,list)) else v for k,v in row.items()})
    counts={s:sum(r['status']==s for r in rows) for s in ('PASS','FAIL','UNKNOWN','REVIEW')}
    summary='\n'.join([f'Site: {args.site}',f'Pre: {pre["device"]}',f'Post: {post["device"]}',*(f'{k}: {v}' for k,v in counts.items())])+'\n'
    (base/'summary.txt').write_text(summary)
    print(summary)
    return 2 if counts['UNKNOWN'] else 1 if counts['FAIL'] else 3 if counts['REVIEW'] else 0

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',default='migration_results')
    sub=p.add_subparsers(dest='action',required=True)
    for phase in ('pre','post'):
        s=sub.add_parser(phase); s.set_defaults(phase=phase)
        s.add_argument('--testbed',required=True); s.add_argument('--device',required=True); s.add_argument('--site',required=True)
    s=sub.add_parser('compare'); s.add_argument('--site',required=True); s.add_argument('--mapping')
    args=p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_.-]+',args.site) or args.site in ('.','..'):
        p.error('Invalid site identifier')
    try: return compare(args) if args.action=='compare' else capture(args)
    except (OSError,ValueError,KeyError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr); return 2

if __name__=='__main__': sys.exit(main())
