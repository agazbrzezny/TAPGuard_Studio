"""Graphviz-only view of original TAPGuard action model (not solver)."""
from __future__ import annotations
import hashlib


def q(v):
    return '"'+str(v).replace('\\','\\\\').replace('"','\\"').replace('\n','\\n')+'"'


def graph_dot(cfg, trace=None, focus=None, extra_edge=None, extra_edges=None):
    acts=cfg.get('actions',[])
    if len(acts)>60: raise ValueError('Model too large for preview')
    steps=[row['action'] for row in (trace or [])]
    executed=set(steps[:focus] if focus is not None else steps)
    focus_name=steps[focus-1] if focus is not None and 1<=focus<=len(steps) else None
    last=steps[-1] if steps else None
    accents=['#537971','#687C76','#6B808C','#867A94','#8A7867']
    out=['digraph G {','graph [rankdir=LR,bgcolor="transparent",pad="0.40",nodesep="0.53",ranksep="0.80",splines=polyline,outputorder=edgesfirst];',
         'node [shape=box,style="rounded,filled",fontname="Helvetica",fontsize=12,penwidth=1.2,margin="0.28,0.22"];',
         'edge [color="#A5B7AE",arrowsize=.73,penwidth=1.3];']
    for a in acts:
        actor=str(a['actor']);name=str(a['name']);kind=str(a['kind']).replace('_',' ')
        accent=accents[int(hashlib.sha256(actor.encode()).hexdigest(),16)%len(accents)]
        bg,edge='#FFFFFF',accent
        if name in executed: bg,edge='#D7EEE4','#165C4A'
        if name==focus_name: bg,edge=('#FFE4E0','#AE2E2A') if name==last else ('#D2EAE2','#17675D')
        label=f'{name}\n{actor}  /  {kind}'
        out.append(f'{q(name)} [label={q(label)},fillcolor={q(bg)},color={q(edge)},fontcolor="#191D1B",penwidth={2.8 if name==focus_name else 1.3}];')
    existing=set()
    for a in acts:
        for p in a.get('requires',[]):
            edge=(str(p),str(a['name']))
            if edge not in existing:existing.add(edge);out.append(f'{q(edge[0])}->{q(edge[1])};')
    repairs=list(extra_edges or []) + ([extra_edge] if extra_edge else [])
    for pair in repairs:
        edge=tuple(pair)
        if edge not in existing:
            out.append(f'{q(edge[0])}->{q(edge[1])} [color="#17675D",style="dashed",penwidth=2.1];')
            existing.add(edge)
    out.append('}')
    return '\n'.join(out)
