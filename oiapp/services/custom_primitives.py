"""Persisted query composition: AST substitution only, never Python execution."""
import ast
from contextvars import ContextVar
from contextlib import closing
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import sqlite3

_raw = ContextVar('custom_primitive_raw_parse', default=False)
IDENT = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,63}\Z')
MAX_NODES = 6000


@lru_cache(maxsize=1)
def builtin_names():
    """Include evaluator aliases as well as public catalog names."""
    tree = ast.parse((Path(__file__).parents[1]/'scanners/scanner_builder.py').read_text(encoding='utf-8'))
    names = {'scan', 'expand', '__customtimeframe'}
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == 'name' and isinstance(v, ast.Constant) and isinstance(v.value, str):
                    names.add(v.value.lower())
        if isinstance(node, ast.Compare) and any(isinstance(n, ast.Name) and n.id == 'fname' for n in ast.walk(node.left)):
            names.update(n.value.lower() for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str) and IDENT.fullmatch(n.value))
    names.update(('ema5','ema9','ema13','ema20','ema50','ema200','rsi3','rsi14','macd','macd_signal','macd_hist','rsi_diff_90','ema_rsi14_13','ema_rsi14_90','relative_strength'))
    return frozenset(names)


def connect(path, write=False):
    if write:
        c = sqlite3.connect(path, timeout=5)
        c.execute('''CREATE TABLE IF NOT EXISTS scanner_custom_primitives (
            name TEXT PRIMARY KEY COLLATE NOCASE, description TEXT NOT NULL,
            parameters TEXT NOT NULL, body TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')))''')
        return c
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=2)


def definitions(path):
    # Parsing existing queries must not create or rebuild a database.
    if not Path(path).exists():
        return {}
    with closing(connect(path)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scanner_custom_primitives'").fetchone():
            return {}
        c.row_factory = sqlite3.Row
        return {r['name'].lower():dict(r) for r in c.execute('SELECT * FROM scanner_custom_primitives ORDER BY name COLLATE NOCASE')}


def parameters(text, reserved=()):
    if not isinstance(text, str) or len(text)>2000:
        raise ValueError('Use a parameter declaration up to 2,000 characters')
    try:
        module = ast.parse('def primitive('+text+'):\n pass')
        fn = module.body[0]
        if len(module.body)!=1 or not isinstance(fn, ast.FunctionDef) or fn.decorator_list or fn.returns or len(fn.body)!=1 or not isinstance(fn.body[0], ast.Pass):
            raise ValueError()
        args = fn.args
        if args.vararg or args.kwarg or args.kwonlyargs or args.posonlyargs or len(args.args)>16:
            raise ValueError()
        defaults = [None]*(len(args.args)-len(args.defaults))+list(args.defaults)
        result=[];seen=set();tf_count=0
        for arg, default in zip(args.args, defaults):
            name=arg.arg;key=name.lower()
            if not IDENT.fullmatch(name) or arg.annotation or key in seen or key in reserved or key in ('true','false','and','or','not','let'):
                raise ValueError('Invalid, duplicate or reserved parameter: '+name)
            seen.add(key)
            row=dict(name=name,required=default is None)
            if default is not None:
                value = default.id.lower() == "true" if isinstance(default,ast.Name) and default.id.lower() in ("true","false") else ast.literal_eval(default)
                if not isinstance(value,(str,int,float,bool)) or isinstance(value,str) and len(value)>200 or isinstance(value,(int,float)) and (not math.isfinite(value) or abs(value)>10000):
                    raise ValueError('Defaults must be finite numbers, booleans or short quoted strings')
                row['default']=value
            if key in ('tf','timeframe'):
                tf_count+=1
                if tf_count>1:raise ValueError('Use only one timeframe parameter: tf or timeframe')
            result.append(row)
        return result
    except (SyntaxError,TypeError) as exc:
        raise ValueError('Parameters example: side="bear", tf="selected", bars=3, pivot=10') from exc


def raw_parse(text, ns):
    token=_raw.set(True)
    try:return ns['_parse_query'](text)
    finally:_raw.reset(token)


def expand(root, ns, registry=None):
    if _raw.get():return root
    registry=definitions(ns['DB_PATH']) if registry is None else registry
    N,S,I,F,U,B,C,X=(ns[k] for k in ('NumberNode','StringNode','IdentifierNode','FuncCallNode','UnaryNode','BinaryNode','CompareNode','IndexNode'))
    budget=[0]
    def literal(value):return S(value) if isinstance(value,str) else N(float(value))
    def validate_value(param,value):
        key=param['name'].lower()
        if key in ('tf','timeframe'):
            if not isinstance(value,S) or value.value!='selected' and ns['_normalize_tf'](value.value) not in ns['TIMEFRAMES']:
                raise ValueError(param['name']+' must be "selected" or a supported quoted timeframe')
            return S(value.value if value.value=='selected' else ns['_normalize_tf'](value.value))
        if not param['required']:
            default=param['default']
            if isinstance(default,str):
                if not isinstance(value,S) or len(value.value)>200:raise ValueError(param['name']+' requires a quoted string')
            else:
                if isinstance(value,U) and value.op=='-' and isinstance(value.expr,N):value=N(-value.expr.value)
                if not isinstance(value,N) or not math.isfinite(value.value) or abs(value.value)>10000:raise ValueError(param['name']+' requires a finite numeric literal within ±10000')
                if isinstance(default,bool) and value.value not in (0,1):raise ValueError(param['name']+' requires true or false')
                if type(default) is int and not value.value.is_integer():raise ValueError(param['name']+' requires an integer')
        return value
    def bind(row, args):
        spec=parameters(row['parameters'],ns.get('_LET_RESERVED_NAMES',()))
        values={};pos=0;named=False
        for arg in args:
            if isinstance(arg,C) and arg.op=='=' and isinstance(arg.left,I) and arg.left.tf is None:
                named=True;key=arg.left.name.lower();value=arg.right
            else:
                if named:raise ValueError('Positional arguments must precede named arguments')
                if pos>=len(spec):raise ValueError('Too many arguments for '+row['name'])
                key=spec[pos]['name'].lower();value=arg;pos+=1
            if key not in {p['name'].lower() for p in spec}:raise ValueError('Unknown parameter '+key+' for '+row['name'])
            if key in values:raise ValueError('Duplicate parameter '+key)
            values[key]=value
        for p in spec:
            key=p['name'].lower()
            if key not in values:
                if p['required']:raise ValueError('Missing required parameter '+p['name']+' for '+row['name'])
                values[key]=literal(p['default'])
            values[key]=validate_value(p,values[key])
        return values
    def walk(node, bindings, stack):
        budget[0]+=1
        if budget[0]>MAX_NODES or len(stack)>12:raise ValueError('Custom primitive expansion exceeds size/depth limit')
        if isinstance(node,I):
            if node.name.lower() in bindings:
                if node.tf:raise ValueError('Use the primitive tf parameter to scope its body, not parameter[timeframe]')
                return bindings[node.name.lower()]
            return node
        if isinstance(node,F):
            key=node.name.lower()
            if key=='__customtimeframe':raise ValueError('Internal timeframe nodes cannot be called directly')
            if key in registry:
                if key in stack:raise ValueError('Circular custom primitive reference: '+' -> '.join((*stack,key)))
                row=registry[key]
                # Substitute caller parameters before binding the nested call.
                args=[C(a.op,a.left,walk(a.right,bindings,stack)) if isinstance(a,C) and a.op=="=" and isinstance(a.left,I) else walk(a,bindings,stack) for a in node.args]
                values=bind(row,args)
                body=raw_parse(row['body'],ns)
                expanded=walk(body,values,(*stack,key))
                tf=values.get('tf',values.get('timeframe',S('selected')))
                return F('__customtimeframe',[tf,expanded,S(row['name']+'@'+str(row['revision']))])
            if stack and key in ('scan','expand'):raise ValueError('Compose primitives directly; scan() references are not allowed inside custom primitives')
            if key not in builtin_names():raise ValueError('Unknown primitive: '+node.name)
            # Named keys belong to the callee, never the caller binding.
            return F(node.name,[walk(a,bindings,stack) for a in node.args])
        if isinstance(node,U):return U(node.op,walk(node.expr,bindings,stack))
        if isinstance(node,(B,C)):return type(node)(node.op,walk(node.left,bindings,stack),walk(node.right,bindings,stack))
        if isinstance(node,X):return X(walk(node.expr,bindings,stack),node.bars)
        return node
    result=walk(root,{},())
    # Count repeated edges too: shared parameter subtrees must not conceal an
    # exponentially large expression from downstream walkers/serializers.
    pending=[(result,0)];count=0
    while pending:
        node,depth=pending.pop();count+=1
        if count>MAX_NODES or depth>100:raise ValueError('Expanded primitive expression exceeds size/depth limit')
        children=node.args if isinstance(node,F) else [node.left,node.right] if isinstance(node,(B,C)) else [node.expr] if isinstance(node,(U,X)) else []
        pending.extend((child,depth+1) for child in children)
    return result


def catalog(path):
    return [dict(name=r['name'],signature=r['name']+'('+r['parameters']+')',description=r['description'],
                 category='My primitives',return_type='value',custom=True,revision=r['revision']) for r in definitions(path).values()]


def validate(payload,ns,registry,old=None):
    if not isinstance(payload,dict):raise ValueError('Expected a primitive definition object')
    name=str(payload.get('name') or '').strip()
    if not IDENT.fullmatch(name) or name.lower() in builtin_names() or name.lower() in ns.get('_LET_RESERVED_NAMES',()):
        raise ValueError('Choose a unique primitive name using letters, digits and underscores; built-ins cannot be replaced')
    if old and name.lower()!=old['name'].lower():raise ValueError('Create a new primitive to rename an existing one')
    spec=parameters(payload.get('parameters',''),ns.get('_LET_RESERVED_NAMES',()))
    body=str(payload.get('body') or '').strip();description=str(payload.get('description') or '').strip()
    if not body or len(body)>12000 or len(description)>1000:raise ValueError('Body required (max 12,000 characters); description max 1,000')
    row=dict(name=name,parameters=payload.get('parameters',''),body=body,description=description,revision=(old or {}).get('revision',0)+1)
    proposed=dict(registry,**{name.lower():row})
    # Supply every parameter to preserve positions when required/defaults mix.
    args=[ns['StringNode'](p['default']) if isinstance(p.get('default'),str) else ns['NumberNode'](float(p.get('default',1))) for p in spec]
    for idx,p in enumerate(spec):
        if p['required'] and p['name'].lower() in ('tf','timeframe'):args[idx]=ns['StringNode']('selected')
    expand(ns['FuncCallNode'](name,args),ns,proposed)
    # An edit cannot break or introduce an indirect cycle through dependants.
    for other in proposed.values():
        if other['name'].lower()==name.lower():continue
        ps=parameters(other['parameters'],ns.get('_LET_RESERVED_NAMES',()))
        sample=[ns['StringNode'](p['default']) if isinstance(p.get('default'),str) else ns['StringNode']('selected') if p['required'] and p['name'].lower() in ('tf','timeframe') else ns['NumberNode'](float(p.get('default',1))) for p in ps]
        expand(ns['FuncCallNode'](other['name'],sample),ns,proposed)
    return row


def save(path,payload,ns):
    if not isinstance(payload,dict):raise ValueError('Expected a primitive definition object')
    with closing(connect(path,True)) as c:
        with c:
            c.execute('BEGIN IMMEDIATE')
            registry=definitions(path);key=str(payload.get('name') or '').lower();old=registry.get(key)
            if old and payload.get('revision')!=old['revision']:raise ValueError('Primitive changed; reload it before saving')
            if not old and payload.get('revision'):raise ValueError('Primitive no longer exists; reload the list')
            if not old and len(registry)>=200:raise ValueError('Maximum 200 custom primitives')
            row=validate(payload,ns,registry,old)
            c.execute('INSERT INTO scanner_custom_primitives(name,description,parameters,body,revision) VALUES(?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET description=excluded.description,parameters=excluded.parameters,body=excluded.body,revision=excluded.revision,updated_at=datetime(\'now\')',tuple(row[k] for k in ('name','description','parameters','body','revision')))
    return row


def delete(path,name,revision):
    with closing(connect(path,True)) as c:
        with c:
            c.execute('BEGIN IMMEDIATE');registry=definitions(path);old=registry.get(name.lower())
            if not old:raise ValueError('Primitive not found')
            if revision!=old['revision']:raise ValueError('Primitive changed; reload it before deleting')
            pattern=re.compile(r'\b'+re.escape(name)+r'\s*\(',re.I)
            dependants=[r['name'] for r in registry.values() if r['name'].lower()!=name.lower() and pattern.search(r['body'])]
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='scanner_definitions'").fetchone():
                dependants += ['scanner '+n for n,q in c.execute('SELECT name,query_text FROM scanner_definitions') if pattern.search(q)]
            if dependants:raise ValueError('Used by '+', '.join(dependants[:10])+'. Update those definitions first')
            c.execute('DELETE FROM scanner_custom_primitives WHERE name=?',(name,))
