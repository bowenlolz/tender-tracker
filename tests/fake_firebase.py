"""測試用的假 Firebase：Auth、Firestore（含 teams 權限規則模擬），全部在記憶體裡，不連外。"""
import json, itertools

CORS = {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET,PUT,POST,PATCH,DELETE,OPTIONS', 'Access-Control-Allow-Headers': '*'}

MOD = {
'firebase-app.js': "export function initializeApp(c){return {c}}",
'firebase-auth.js': r"""let cb=null,cur=null;const LS='mockfbuser';
export function getAuth(){return {get currentUser(){return cur}}}
export function onAuthStateChanged(a,f){cb=f;const u=localStorage.getItem(LS);cur=u?JSON.parse(u):null;setTimeout(()=>f(cur),30);return()=>{}}
async function call(p,b){const r=await fetch('http://mock.fb/'+p,{method:'POST',body:JSON.stringify(b)});const j=await r.json();if(j.error){const e=new Error(j.error);e.code=j.error;throw e}return j}
export async function signInWithEmailAndPassword(a,email,pw){const j=await call('signin',{email,pw});cur={uid:j.uid,email};localStorage.setItem(LS,JSON.stringify(cur));cb(cur);return{user:cur}}
export async function signOut(){cur=null;localStorage.removeItem(LS);cb(null)}
export async function sendPasswordResetEmail(){}
export async function sendSignInLinkToEmail(a,email,o){await call('sendlink',{email,url:o.url})}
export function isSignInWithEmailLink(a,href){return /oobCode=/.test(href)&&/mode=signIn/.test(href)}
export async function signInWithEmailLink(a,email,href){const code=new URL(href).searchParams.get('oobCode');const j=await call('linksignin',{email,code});cur={uid:j.uid,email};localStorage.setItem(LS,JSON.stringify(cur));cb(cur);return{user:cur}}
export const EmailAuthProvider={credential(){}};export async function reauthenticateWithCredential(){};export async function updatePassword(){}""",
'firebase-firestore.js': r"""export function getFirestore(){return {}}
const who=()=>{const u=JSON.parse(localStorage.getItem('mockfbuser')||'null');return u?{'x-uid':u.uid,'x-email':u.email}:{}};
async function req(m,p,b){const r=await fetch('http://mock.fb/'+p,{method:m,headers:who(),body:b===undefined?undefined:JSON.stringify(b)});const j=await r.json();if(j&&j.error){const e=new Error(j.error);e.code=j.error;throw e}return j}
export function doc(db,c,id){return{path:c+'/'+id,id}}
export function collection(db,c){return{coll:c}}
export function where(f,op,v){return{f,op,v}}
export function query(c,w){return{coll:c.coll,w}}
export function serverTimestamp(){return Date.now()}
const wrap=(j,id)=>({id,exists:()=>!!(j&&j.d),data:()=>j&&j.d,metadata:{hasPendingWrites:false},_v:j&&j.v});
export async function getDoc(r){return wrap(await req('GET','doc/'+r.path),r.id)}
export async function setDoc(r,d,o){await req('PUT','doc/'+r.path,{d,merge:!!(o&&o.merge)})}
export async function updateDoc(r,d){await req('PATCH','doc/'+r.path,{d})}
export async function deleteDoc(r){await req('DELETE','doc/'+r.path)}
export async function addDoc(c,d){const j=await req('POST','add/'+c.coll,{d});return{id:j.id,path:c.coll+'/'+j.id}}
export async function getDocs(q){const j=await req('POST','query/'+q.coll,q.w);return{docs:j.map(x=>({id:x.id,data:()=>x.d}))}}
export async function runTransaction(db,fn){for(let i=0;i<8;i++){const reads={},writes=[];const tx={async get(r){const s=wrap(await req('GET','doc/'+r.path),r.id);reads[r.path]=s._v||0;return s},update(r,d){writes.push({path:r.path,d})}};const out=await fn(tx);try{await req('POST','txn',{reads,writes});return out}catch(e){if(e.code!=='aborted')throw e}}const e=new Error('aborted');e.code='aborted';throw e}
export function onSnapshot(r,f,err){let last=null,stop=false;(async function poll(){if(stop)return;try{const j=await req('GET','doc/'+r.path);const t=JSON.stringify(j);if(t!==last){last=t;f(wrap(j,r.id))}}catch(e){if(err)err(e);stop=true;return}setTimeout(poll,250)})();return()=>{stop=true}}"""}


class FakeFirebase:
    def __init__(self, users):
        self.users = users  # email -> (pw, uid)
        self.db = {}        # path -> {'v': n, 'd': dict}
        self.ids = itertools.count(1)
        self.denied = []
        self.links = {}; self.sent = []; self.signup = True

    async def setup(self, ctx):
        await ctx.route('https://www.gstatic.com/firebasejs/**', lambda r: r.fulfill(status=200, content_type='text/javascript', headers=CORS, body=MOD[r.request.url.rsplit('/', 1)[1]]))
        await ctx.route('http://mock.fb/**', self.handle)

    # ---- 權限規則（與 README 的 Firestore 規則相同邏輯） ----
    def allowed(self, op, path, auth, old, new):
        coll, _, _id = path.partition('/')
        if coll == 'shares' and op == 'read':
            return True  # 唯讀分享：知道代號就能讀（真正規則：get 允許、list 不允許）
        if not auth:
            return False
        email = auth['email'].lower()
        if coll == 'users':
            return _id == auth['uid'] and (new is None or 'data' not in new or (isinstance(new['data'], str) and len(new['data']) < 500000))
        if coll == 'teams':
            role = lambda d: (d or {}).get('roles', {}).get(email, '')
            if op == 'read':
                return email in (old or {}).get('memberEmails', [])
            if op == 'create':
                return new.get('owner') == auth['uid'] and role(new) == 'owner' and email in new.get('memberEmails', []) and isinstance(new.get('data'), str)
            if op == 'update':
                if not isinstance(new.get('data'), str):
                    return False
                if role(old) == 'owner':
                    return role(new) == 'owner' and new.get('owner') == old.get('owner')
                if role(old) == 'editor':
                    changed = {k for k in set(old) | set(new) if old.get(k) != new.get(k)}
                    return changed <= {'data', 'updated', 'updatedBy'}
                return False
            if op == 'delete':
                return role(old) == 'owner'
        if coll == 'shares':
            def team_role(t):
                d = (self.db.get('teams/' + t) or {}).get('d') or {}
                return d.get('roles', {}).get(email, '')
            if op == 'create':
                return new.get('uid') == auth['uid'] and isinstance(new.get('data'), str) and (not new.get('team') or team_role(new['team']) in ('owner', 'editor'))
            if op == 'update':
                return isinstance(new.get('data'), str) and new.get('uid') == old.get('uid') and new.get('team', '') == old.get('team', '') and \
                    (old.get('uid') == auth['uid'] or (old.get('team') and team_role(old['team']) in ('owner', 'editor')))
            if op == 'delete':
                return old.get('uid') == auth['uid'] or (old.get('team') and team_role(old['team']) == 'owner')
        return False

    async def reply(self, route, obj, status=200):
        await route.fulfill(status=status, headers=CORS, content_type='application/json', body=json.dumps(obj))

    def deny(self, op, path):
        self.denied.append((op, path))
        return {'error': 'permission-denied'}

    async def handle(self, route):
        rq = route.request
        if rq.method == 'OPTIONS':
            return await route.fulfill(status=204, headers=CORS)
        p = rq.url.split('http://mock.fb/', 1)[1]
        h = rq.headers
        auth = {'uid': h['x-uid'], 'email': h['x-email']} if h.get('x-uid') else None
        body = json.loads(rq.post_data) if rq.post_data else None
        if p == 'sendlink':
            code = 'c%d' % next(self.ids); self.links[code] = body['email'].lower(); self.sent.append((body['email'].lower(), body['url'] + '?apiKey=k&oobCode=' + code + '&mode=signIn&lang=zh'))
            return await self.reply(route, {})
        if p == 'linksignin':
            em = self.links.pop(body['code'], None)
            if not em: return await self.reply(route, {'error': 'auth/invalid-action-code'})
            if em != body['email'].lower(): return await self.reply(route, {'error': 'auth/invalid-email'})
            if em not in self.users:
                if not self.signup: return await self.reply(route, {'error': 'auth/admin-restricted-operation'})
                self.users[em] = (None, 'u' + em.split('@')[0])
            return await self.reply(route, {'uid': self.users[em][1]})
        if p == 'signin':
            u = self.users.get(body['email'].lower())
            return await self.reply(route, {'uid': u[1]} if u and u[0] == body['pw'] else {'error': 'auth/invalid-credential'})
        if p.startswith('doc/'):
            path = p[4:]; cur = self.db.get(path)
            if rq.method == 'GET':
                if cur and not self.allowed('read', path, auth, cur['d'], None):
                    return await self.reply(route, self.deny('read', path))
                if not cur and path.startswith('teams/'):
                    return await self.reply(route, None)
                return await self.reply(route, cur)
            if rq.method == 'DELETE':
                if not cur or not self.allowed('delete', path, auth, cur['d'], None):
                    return await self.reply(route, self.deny('delete', path))
                del self.db[path]; return await self.reply(route, {})
            new = dict(cur['d']) if (cur and (rq.method == 'PATCH' or body.get('merge'))) else {}
            new.update(body['d'])
            op = 'update' if cur else 'create'
            if rq.method == 'PATCH' and not cur:
                return await self.reply(route, {'error': 'not-found'})
            if not self.allowed(op, path, auth, cur and cur['d'], new):
                return await self.reply(route, self.deny(op, path))
            self.db[path] = {'v': (cur['v'] if cur else 0) + 1, 'd': new}
            return await self.reply(route, {})
        if p.startswith('add/'):
            coll = p[4:]; _id = 't%d' % next(self.ids); path = coll + '/' + _id
            if not self.allowed('create', path, auth, None, body['d']):
                return await self.reply(route, self.deny('create', path))
            self.db[path] = {'v': 1, 'd': body['d']}
            return await self.reply(route, {'id': _id})
        if p.startswith('query/'):
            coll = p[6:]; w = body
            out = []
            for path, x in self.db.items():
                if path.startswith(coll + '/') and w['op'] == 'array-contains' and w['v'] in x['d'].get(w['f'], []):
                    if not self.allowed('read', path, auth, x['d'], None):
                        return await self.reply(route, self.deny('list', coll))
                    out.append({'id': path.split('/', 1)[1], 'd': x['d']})
            return await self.reply(route, out)
        if p == 'txn':
            for path, v in body['reads'].items():
                if (self.db.get(path) or {}).get('v', 0) != v:
                    return await self.reply(route, {'error': 'aborted'})
            for w in body['writes']:
                cur = self.db.get(w['path'])
                if not cur:
                    return await self.reply(route, {'error': 'not-found'})
                new = dict(cur['d']); new.update(w['d'])
                if not self.allowed('update', w['path'], auth, cur['d'], new):
                    return await self.reply(route, self.deny('update', w['path']))
                self.db[w['path']] = {'v': cur['v'] + 1, 'd': new}
            return await self.reply(route, {})
        return await self.reply(route, {'error': 'unknown'})
